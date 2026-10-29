"""用内存驱动验证桥接门控、急停和异步控制；不启动实机。"""
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import pytest

from src.bridge.server import BridgeServer
from src.common.config import load_config
from tests.combat.test_combat import Driver, graph, mob, perception


class TestCore:
    __test__ = False
    def __init__(self, tmp_path):
        self.cfg = load_config(); self.runtime = tmp_path
        self.cfg['patrol'].pop('mode', None)  # 旧夹具用布尔开关选择旧模式，断言不随默认dynamic改变。
        self.cfg['patrol']['full_spawn_route'] = False  # 既有平台中心模式回归；全出生区试验另有集成回放。
        self.allowed = True; self.foreground = True
        self.executor = SimpleNamespace(_busy=threading.Lock(), cancel=threading.Event())
        self.driver = Driver(); self.map_error = ''
        self.motion = SimpleNamespace(graph=graph(), walk_to_x=lambda *a, **k: True)
        self.navigator = SimpleNamespace(navigate=lambda *a: SimpleNamespace(ok=True, reason=''))
        self.snapshot = perception([mob()], ts=time.perf_counter())
        self.map_doc = dict(life=[dict(type='m', x=200, cy=100, fh=1)])
        self.events = []
    def _gate(self): return self.allowed and self.foreground
    def perception_status(self): return self.snapshot
    def emit(self, e): self.events.append(e)


def loop(tmp_path):
    from src.combat.loop import CombatLoop
    core = TestCore(tmp_path)
    l = CombatLoop(core, core.map_doc)
    return l, core


def sweep_cfg(cfg):
    cfg['sweep'] = dict(prewalk_min_px=200., prewalk_stop_px=60., max_stop_s=2.,
                        max_nav_failures=3, nav_timeout_k=2., nav_timeout_margin_s=5.,
                        nav_timeout_min_s=8., unstick_after_s=1.5, unstick_px=4., unstick_cooldown_s=2.,
                        unstick_jump_ms=80.)
    return cfg


def sweep_loop(tmp_path):
    """全地图巡逻（strategy=sweep）会话的通用夹具；保留真实动作线程，供门控/急停等通用机制测试。"""
    from src.combat.loop import CombatLoop
    core = TestCore(tmp_path)
    sweep_cfg(core.cfg)
    core.map_doc = {'life': [dict(type='m', x=x, cy=100, fh=1, rx0=0, rx1=1000) for x in (100, 900)] +
                            [dict(type='m', x=x, cy=200, fh=2, rx0=0, rx1=1000) for x in (100, 900)]}
    minimap = SimpleNamespace(ok=True, ambiguous=False, offset_from_hold=False, confidence=1.)
    core.motion.get_pose = lambda: SimpleNamespace(ok=True, t=time.perf_counter(), x=100., raw_x=100., raw_y=100.,
                                                   feet_y=100., platform_id=1, rope_id=None, minimap=minimap)
    return CombatLoop(core, core.map_doc), core


def start_sweep(l):
    return l.start_session(True, strategy='sweep')


def test_loop_start_requires_user_approval(tmp_path):
    l, c = sweep_loop(tmp_path)
    with pytest.raises(ValueError, match='approved'):
        l.start_session(False)
    c.allowed = False
    with pytest.raises(RuntimeError): start_sweep(l)
    assert not l.status()['running']


def test_loop_reserves_shared_control_lock(tmp_path):
    l, c = sweep_loop(tmp_path); start_sweep(l)
    assert not c.executor._busy.acquire(False)
    l.stop_session('test')
    assert c.executor._busy.acquire(False)
    c.executor._busy.release()


def test_loop_stale_perception_reports_clue_instead_of_stopping(tmp_path):
    """旧 5 秒断流停止已删除；断流交给统一脱困的 frame_stale 线索（06B §9.4）。"""
    l, c = sweep_loop(tmp_path); start_sweep(l)
    seen = []
    original = l.recovery.observe
    l.recovery.observe = lambda inputs: (seen.append(inputs), original(inputs))[1]
    t = time.perf_counter(); c.snapshot = perception(ts=t)
    l.tick(t)
    assert seen[-1].frame_fresh is True
    c.snapshot['stale'] = True
    l.tick(t+4.999); assert l.status()['running']
    l.tick(t+5.)
    assert l.status()['running'] and not l.status()['stop_reason']
    assert seen[-1].frame_fresh is False
    l.stop_session()


def test_loop_does_not_count_repeated_death_frames(tmp_path):
    l, c = sweep_loop(tmp_path); start_sweep(l)
    t = time.perf_counter(); c.snapshot = perception([mob(action='die1')], ts=t)
    l.tick(t); l.tick(t+.2)
    assert l.status()['stats']['total_kills'] == 1
    l.stop_session()


def test_loop_focus_loss_pauses_then_resumes_same_session(tmp_path):
    l, c = sweep_loop(tmp_path); start_sweep(l); c.foreground = False
    t = time.perf_counter()
    l.tick(t)
    status = l.status()
    assert status['running'] and status['state'] == 'paused' and status['paused'] == 'focus_lost'
    assert c.driver.downs == []
    c.foreground = True; c.snapshot = perception([mob()], ts=t+10); l.tick(t+10)
    status = l.status()
    assert status['running'] and status['state'] == 'running' and status['paused'] is None
    l.stop_session()


def test_focus_countdown_status_tracks_elapsed_time(tmp_path, monkeypatch):
    l, c = sweep_loop(tmp_path)
    start_sweep(l)
    c.foreground = False
    l.tick()
    started = l._paused_at
    for elapsed, expected in [(0, 30), (1, 29), (12.5, 17.5), (35, 0)]:
        monkeypatch.setattr('src.combat.loop.time.perf_counter', lambda: started + elapsed)
        assert l.status()['focus_remaining_s'] == expected
    c.foreground = True
    l.resume()
    assert l.status()['focus_remaining_s'] is None
    l.stop_session()


def test_loop_focus_loss_stops_after_resume_window(tmp_path):
    l, c = sweep_loop(tmp_path); start_sweep(l); c.foreground = False
    t = time.perf_counter()
    l.tick(t); l.tick(t+29)
    assert l.status()['running']
    l.tick(t+31)
    assert not l.status()['running'] and l.status()['stop_reason'] == 'external_stop_or_focus_lost'
    c.foreground = True; l.tick(t+32)
    assert not l.status()['running'] and c.driver.downs == []


def test_loop_disallowed_control_still_stops_immediately(tmp_path):
    l, c = sweep_loop(tmp_path); start_sweep(l); c.allowed = False
    l.tick(time.perf_counter())
    assert not l.status()['running'] and l.status()['stop_reason'] == 'external_stop_or_focus_lost'


@pytest.mark.parametrize('outcome', ['success', 'failure', 'exception', 'disallowed'])
def test_focus_auto_return_at_timeout(tmp_path, outcome):
    l, c = sweep_loop(tmp_path)
    c.cfg['combat']['focus_auto_return'] = True
    calls = []
    def activate():
        calls.append(True)
        if outcome == 'exception':
            raise OSError('activation failed')
        c.foreground = outcome == 'success'
    c.focus_game_window = activate
    start_sweep(l)
    c.foreground = False
    l.tick()
    paused_at = l._paused_at
    l.tick(paused_at + 29)
    assert not calls and l.paused == 'focus_lost'
    if outcome == 'disallowed':
        c.allowed = False
    l.tick(paused_at + 30)
    assert len(calls) == (0 if outcome == 'disallowed' else 1)
    assert l.running == (outcome == 'success')
    assert l.paused is None
    l.stop_session()


def test_loop_watchdog_allows_intentional_empty_wait(tmp_path):
    l, c = sweep_loop(tmp_path); start_sweep(l)
    t = time.perf_counter()
    for dt in range(0, 61):
        c.snapshot = perception(ts=t+dt)
        l.tick(t+dt)
        time.sleep(.001)
    assert l.status()['running']
    l.stop_session()


def test_external_cancel_cannot_be_cleared_by_sweep_loop(tmp_path):
    l, c = sweep_loop(tmp_path); start_sweep(l)
    c.executor.cancel.set(); l.tick(time.perf_counter())
    assert not l.status()['running'] and c.executor.cancel.is_set()


def test_attack_in_wait_spawn_resumes_patrol_and_cooldown(tmp_path):
    from src.combat.patrol.dynamic import PatrolState
    l, c = loop(tmp_path); l.start_session(True)
    l.patrol.state = PatrolState.WAIT_SPAWN
    l.tick(time.perf_counter())
    assert l.patrol.state == PatrolState.COMBAT
    if l.worker: l.worker.join(1)
    t = time.perf_counter(); c.snapshot = perception(ts=t)
    l.tick(t)
    c.snapshot = perception(ts=t+1); l.tick(t+1)
    assert l.fsm.state.value != 'cooldown'
    l.stop_session()


def test_stale_frame_cannot_start_an_attack_even_with_stale_flag_false(tmp_path):
    l, c = sweep_loop(tmp_path); start_sweep(l)
    c.snapshot = perception([mob()], ts=time.perf_counter()-1)
    l.tick(time.perf_counter())
    assert c.driver.downs == [] and l.worker is None
    l.stop_session()


def test_loop_live_mobs_are_observed_by_patrol_during_attack(tmp_path):
    l, c = loop(tmp_path); l.start_session(True)
    l.tick(time.perf_counter())
    assert l.patrol._lap_had_mobs
    l.stop_session()


def test_combat_thread_can_start_after_session_initialization(tmp_path):
    l, c = sweep_loop(tmp_path); c.snapshot = perception(ts=time.perf_counter())
    start_sweep(l)
    try:
        l.start()
        assert l.is_alive()
    finally:
        l.shutdown()


def test_stopped_session_keeps_its_final_kill_rate(tmp_path, monkeypatch):
    l, c = sweep_loop(tmp_path); start_sweep(l)
    l.fsm.stats.total_kills = 15
    start = l._session_started
    monkeypatch.setattr('src.combat.loop.time.perf_counter', lambda: start+60)
    l.stop_session()
    assert l.status()['stats']['avg_kills_per_minute'] == 15
    monkeypatch.setattr('src.combat.loop.time.perf_counter', lambda: start+120)
    assert l.status()['stats']['avg_kills_per_minute'] == 15


def test_navigation_cancellation_drains_worker_before_restart(tmp_path):
    from src.combat.models import CombatAction
    l, c = sweep_loop(tmp_path)
    entered, leave = threading.Event(), threading.Event()
    def blocking(*args):
        entered.set(); leave.wait(2)
        return SimpleNamespace(ok=False, reason='cancelled')
    c.navigator.navigate = blocking
    start_sweep(l)
    l._submit(CombatAction('navigate', 2, 500), 'sweep', time.perf_counter()); assert entered.wait(1)
    l.stop_session()
    with pytest.raises(RuntimeError): start_sweep(l)
    assert c.executor.cancel.is_set()
    leave.set(); l.worker.join(2); l.tick(time.perf_counter())
    assert c.executor._busy.acquire(False); c.executor._busy.release()


def test_patrol_keeps_climbing_when_mobs_are_in_range_on_rope(tmp_path):
    from src.combat.models import CombatAction
    l, c = loop(tmp_path)
    entered, leave = threading.Event(), threading.Event()
    def climbing(*args):
        entered.set(); leave.wait(2)
        return SimpleNamespace(ok=True, reason='')
    c.navigator.navigate = climbing
    l.start_session(True)
    c.snapshot['pose'].update(platform=None, rope=6)
    l._submit(CombatAction('navigate', 1, 100), 'patrol', time.perf_counter())
    try:
        assert entered.wait(1)
        l.tick(time.perf_counter())
        assert not l._action_cancel.is_set() and c.driver.downs == []
    finally:
        l.stop_session(); leave.set(); l.worker.join(2); l.tick(time.perf_counter())


def test_transient_combat_perception_loss_does_not_abort_valid_m3_navigation(tmp_path):
    from src.combat.models import CombatAction
    l, c = sweep_loop(tmp_path)
    entered, leave = threading.Event(), threading.Event()
    def moving(*args):
        entered.set(); leave.wait(2)
        return SimpleNamespace(ok=True, reason='')
    c.navigator.navigate = moving
    start_sweep(l); t = l._progress
    l._submit(CombatAction('navigate', 1, 100), 'sweep', t)
    try:
        assert entered.wait(1)
        c.snapshot['stale'] = True
        l.tick(t+.3)
        assert l.running and not l._action_cancel.is_set()
        assert not c.driver.downs
        l.tick(t+5.)
        # 断流不再停止会话：已由 M3 定位监控的动作继续执行
        assert l.running and not l._action_cancel.is_set()
    finally:
        l.stop_session(); leave.set(); l.worker.join(2); l.tick(time.perf_counter())


def test_patrol_route_does_not_chase_outside_mob_on_different_platform(tmp_path):
    l, c = loop(tmp_path); l.start_session(True)
    t = time.perf_counter()
    c.snapshot = perception([mob(x=500, pid=2, in_range=False)], ts=t)
    l.tick(t)
    assert l.worker is None and l.fsm.state.value == 'idle'
    c.snapshot['timestamp'] = t+5.
    l.tick(t+5.)
    assert l.patrol.state.value == 'move_next'
    l.stop_session()


def test_m3_injected_wait_is_interruptible_for_attack_priority(tmp_path):
    from src.combat.loop import CombatLoop
    from src.motion.controller import MotionAborted
    c = TestCore(tmp_path); c.motion.sleep = time.sleep
    l = CombatLoop(c, c.map_doc)
    entered, exited = threading.Event(), threading.Event()
    def waiting():
        entered.set()
        try:
            c.motion.sleep(1.)
        except MotionAborted:
            exited.set()
    worker = threading.Thread(target=waiting); worker.start()
    try:
        assert entered.wait(1)
        l._action_cancel.set()
        assert exited.wait(.2)
    finally:
        worker.join(2)


@pytest.mark.parametrize('position', ['safe', 'unconfirmed', 'rope_top'])
def test_rope_reposition_walk_yields_as_soon_as_current_position_is_safe(tmp_path, position):
    from src.combat.fsm import CombatState
    from src.combat.models import CombatAction
    l, c = loop(tmp_path)
    entered, leave = threading.Event(), threading.Event()
    def walking(*args, **kwargs):
        entered.set(); leave.wait(2)
        return True
    c.motion.walk_to_x = walking
    l.start_session(True)
    l.fsm.update(c.snapshot, time.perf_counter())
    l.fsm.get_action()  # 改为模拟已经离开绳顶、但M3尚在等待最终站位。
    l.fsm.in_flight = CombatAction('walk', 1, 130)
    assert l.fsm.state == CombatState.ATTACK
    if position == 'unconfirmed':
        c.snapshot['pose']['grounded'] = False
    elif position == 'rope_top':
        c.motion.graph.ropes.append(SimpleNamespace(x=100, y1=100))
    l._submit(l.fsm.in_flight, 'combat', time.perf_counter())
    try:
        assert entered.wait(1)
        l.tick(time.perf_counter())
        assert l._action_cancel.is_set() == (position == 'safe')
        if position == 'safe':
            assert l._cancel_reason == 'priority_attack'
    finally:
        l.stop_session(); leave.set(); l.worker.join(2); l.tick(time.perf_counter())


@pytest.fixture
def combat_server(tmp_path):
    calls = []
    core = SimpleNamespace(allowed=False, emit=lambda e: None,
                           combat_status=lambda: {'running': False},
                           start_combat=lambda approved: calls.append(approved) or {'ok': True},
                           stop_combat=lambda: {'ok': True})
    s = BridgeServer(core, '127.0.0.1', 0, tmp_path/'bridge.json'); s.start()
    yield s, core, calls
    s.stop()


def request(server, path, body=None, token=True):
    headers = {'X-Token': server.token} if token else {}
    return urlopen(Request(f'http://127.0.0.1:{server.port}{path}',
                           data=None if body is None else json.dumps(body).encode(), headers=headers))


def test_bridge_combat_status_read_only_and_authenticated(combat_server):
    s, _, _ = combat_server
    with request(s, '/combat/status') as r: assert json.load(r) == {'running': False}
    with pytest.raises(HTTPError) as e: request(s, '/combat/status', token=False)
    assert e.value.code == 401


def test_bridge_combat_start_requires_allow_and_explicit_approval(combat_server):
    s, core, calls = combat_server
    with pytest.raises(HTTPError) as e: request(s, '/combat/start', {'approved': True})
    assert e.value.code == 403 and calls == []
    core.allowed = True
    for body in ({}, {'approved': 'true'}, {'approved': 1}):
        with pytest.raises(HTTPError) as e: request(s, '/combat/start', body)
        assert e.value.code == 403
    with request(s, '/combat/start', {'approved': True}) as r: assert json.load(r)['ok']
    assert calls == [True]


def test_bridge_combat_stop_is_available_when_disabled(combat_server):
    s, _, _ = combat_server
    with request(s, '/combat/stop', {}) as r: assert json.load(r)['ok']
