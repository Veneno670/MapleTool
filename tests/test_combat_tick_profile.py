"""用可控时钟区分决策线程的计算、锁等待与事件输出耗时。"""
import json
import threading

import pytest

from src.combat.loop import CombatLoop
from tests.test_combat import mob
from tests.test_combat_sweep import scene, frame


@pytest.fixture
def profiled_loop(tmp_path, monkeypatch):
    clock = [10., 0.]
    monkeypatch.setattr('src.combat.loop.time.perf_counter', lambda: clock[0])
    monkeypatch.setattr('src.combat.loop.time.thread_time', lambda: clock[1])
    loop, core = scene(tmp_path)
    loop.cfg['combat']['profile_tick_details'] = True
    loop.cfg['combat']['heartbeat_s'] = 0  # 只核对被测事件，心跳另测
    loop._grounded = CombatLoop._grounded.__get__(loop)
    monkeypatch.setattr(loop, '_sweep_tick', lambda *args: None)
    frame(core, clock[0], [mob(12, action='die1')])
    path = loop._log_path
    try:
        yield loop, core, clock
    finally:
        loop._log_path = path
        loop.stop_session()


@pytest.mark.parametrize('target', [
    'ground_pose', 'ground_update', 'kill_observation', 'event_emit',
    'event_log_open', 'event_log_write', 'event_log_close',
])
def test_slow_ground_or_event_call_is_identified(profiled_loop, monkeypatch, target):
    loop, core, clock = profiled_loop
    lines = []

    def delay(name):
        if name == target:
            clock[0] += .34
            clock[1] += .005

    if target == 'kill_observation':
        class SlowAction:
            def __str__(self):
                delay('kill_observation')
                return 'die1'
        core.snapshot['mobs'][0]['action'] = SlowAction()

    class Stream:
        def __enter__(self): return self
        def __exit__(self, *args): self.close()
        def write(self, text):
            delay('event_log_write')
            lines.append(text)
        def close(self): delay('event_log_close')

    class Path:
        def open(self, *args, **kwargs):
            delay('event_log_open')
            return Stream()

    loop._log_path = Path()
    original_pose, original_update, original_emit = loop._get_pose, loop.ground.update, core.emit
    def get_pose():
        delay('ground_pose')
        return original_pose()
    def update(*args):
        delay('ground_update')
        return original_update(*args)
    def emit(event):
        if event.get('kind') == 'estimated_kill': delay('event_emit')
        original_emit(event)
    monkeypatch.setattr(loop, '_get_pose', get_pose)
    monkeypatch.setattr(loop.ground, 'update', update)
    monkeypatch.setattr(core, 'emit', emit)
    loop.tick(10.)
    status = loop.status()
    assert status['tick_profile_enabled'] is True
    assert status['max_tick_ms'] == pytest.approx(340.)
    profile = status['max_tick_profile']
    assert profile['thread_cpu_ms'] == 5.
    # 落地状态每拍只在导航视图里更新一次（06B §9.9），所以定位/落地耗时记在感知阶段
    phase = 'perception_and_health.' if target.startswith('ground_') else 'ground_and_kills.'
    assert profile['sections'][phase+target] == {
        'wall_ms': 340., 'cpu_ms': 5., 'calls': 1}
    overrun = next(e for e in core.events if e.get('kind') == 'tick_overrun')
    assert overrun['profile'] == profile
    assert [json.loads(line)['kind'] for line in lines] == ['estimated_kill', 'tick_overrun']
    assert status['stats']['total_kills'] == 1


def test_profile_can_be_disabled_without_changing_death_count(profiled_loop):
    loop, core, clock = profiled_loop
    loop.cfg['combat']['profile_tick_details'] = False
    loop.tick(clock[0])
    assert loop.status()['tick_profile_enabled'] is False
    assert loop.status()['last_tick_profile'] == {}
    assert loop.status()['stats']['total_kills'] == 1


def test_peak_profile_survives_fast_tick_and_resets_on_new_session(profiled_loop, monkeypatch):
    loop, core, clock = profiled_loop
    def slow_ground(*args):
        clock[0] += .34
        clock[1] += .33
        return True
    monkeypatch.setattr(loop.ground, 'update', slow_ground)
    loop.tick(clock[0])
    peak = loop.status()['max_tick_profile']
    assert peak['thread_cpu_ms'] == 330.
    monkeypatch.setattr(loop.ground, 'update', lambda *args: True)
    frame(core, clock[0])
    loop.tick(clock[0])
    assert loop.status()['last_tick_profile']['thread_cpu_ms'] == 0.
    assert loop.status()['max_tick_profile'] == peak
    loop.stop_session()
    loop.start_session(True, strategy='sweep')
    assert loop.status()['max_tick_profile'] == {}
    assert loop.status()['last_tick_profile'] == {}


def test_worker_ground_read_does_not_pollute_decision_profile(profiled_loop, monkeypatch):
    loop, core, clock = profiled_loop
    def dispatch(*args):
        worker = threading.Thread(target=loop._grounded)
        worker.start()
        worker.join(1.)
        assert not worker.is_alive()
    monkeypatch.setattr(loop, '_sweep_tick', dispatch)
    loop.tick(clock[0])
    sections = loop.status()['last_tick_profile']['sections']
    assert sections['perception_and_health.ground_pose']['calls'] == 1
    assert 'sweep_dispatch_and_events.ground_pose' not in sections
