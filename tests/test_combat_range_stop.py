"""范围内先停同平台行走，纵向稳定后才施法；不抢占跨平台导航。"""
import threading
from types import SimpleNamespace
import pytest

from src.combat.loop import CombatLoop
from tests.test_combat import mob, perception
from tests.test_combat_integration import TestCore


def approaching(tmp_path, monkeypatch):
    core = TestCore(tmp_path)
    current = [SimpleNamespace(ok=True, t=10., x=100., feet_y=100., raw_y=80.,
                               platform_id=1, rope_id=None)]
    core.motion.get_pose = lambda: current[0]
    monkeypatch.setattr('src.combat.loop.time.perf_counter', lambda: current[0].t)
    loop = CombatLoop(core, core.map_doc, hp_reader=lambda: (1344, 1344))
    loop.start_session(True)
    loop.fsm.update(perception([mob(x=500, in_range=False)], ts=9.4), 9.4)
    action = loop.fsm.get_action()
    entered = threading.Event()
    def walking(*a, **k):
        entered.set()
        loop._action_cancel.wait(1.)
        return False
    core.motion.walk_to_x = walking
    loop._submit(action, 'combat', 9.4)
    assert entered.wait(1.)
    core.snapshot = perception([mob()], ts=10.)
    return loop, core, current


def test_in_range_walk_stops_before_ground_confirmation_without_failed_approach(tmp_path, monkeypatch):
    loop, core, current = approaching(tmp_path, monkeypatch)
    try:
        loop.tick(10.)
        assert loop._action_cancel.is_set()
        assert core.driver.downs == []  # 未确认落地时只停移动，绝不发攻击键。
        loop.worker.join(1.)
        loop._poll_worker(10.1)
        assert loop.fsm.in_flight is None
        assert loop.fsm.state.value == 'approach' and loop.fsm.stats.failed_approaches == 0
        current[0].t = 10.2; core.snapshot['timestamp'] = 10.2
        loop.tick(10.2)
        assert core.driver.downs == []
        current[0].t = 10.4; core.snapshot['timestamp'] = 10.4
        loop.tick(10.4)
        assert loop.worker is not None
        loop.worker.join(1.)
        assert core.driver.downs == ['attack']
    finally:
        loop.stop_session()
        if loop.worker: loop.worker.join(1.)


@pytest.mark.parametrize('scenario', ('stale', 'rope', 'rope_top', 'other_platform', 'edge', 'jump'))
def test_range_stop_rejects_unsafe_m3_pose_and_vertical_input(tmp_path, monkeypatch, scenario):
    loop, core, current = approaching(tmp_path, monkeypatch)
    try:
        if scenario == 'stale': current[0].t = 9.
        elif scenario == 'rope': current[0].rope_id = 1
        elif scenario == 'rope_top': core.motion.graph.ropes.append(SimpleNamespace(x=100., y1=100.))
        elif scenario == 'other_platform': current[0].platform_id = 2
        elif scenario == 'edge': current[0].x = 1.
        else: core.driver.active.add('jump')
        loop.tick(10.)
        assert not loop._action_cancel.is_set() and core.driver.downs == []
    finally:
        loop.stop_session(); loop.worker.join(1.)


@pytest.mark.parametrize('scenario', ('navigate', 'cooldown', 'dead', 'stale_perception'))
def test_range_stop_never_interrupts_navigation_or_cooldown(tmp_path, monkeypatch, scenario):
    loop, core, current = approaching(tmp_path, monkeypatch)
    try:
        if scenario == 'navigate': loop._action_kind = 'navigate'
        elif scenario == 'cooldown':
            core.cfg['combat']['attack_mode'] = 'tap'
            loop.caster.last_cast_time = 9.9
        elif scenario == 'dead': core.snapshot['mobs'][0]['action'] = 'die1'
        else: core.snapshot['stale'] = True
        loop.tick(10.)
        assert loop._cancel_reason != 'range_wait_ground' and core.driver.downs == []
    finally:
        loop.stop_session(); loop.worker.join(1.)
