"""通用扫荡在会话边界和决策循环中的接线回归。"""
import threading
import time
from types import SimpleNamespace

import pytest

from src.bridge.actions import ExecutorBusy
from src.combat.loop import CombatLoop
from tests.combat.test_combat_sweep import scene, frame


def test_route_preparation_does_not_hold_session_lock(tmp_path, monkeypatch):
    from tests.combat.test_combat_integration import TestCore
    from tests.combat.test_combat_sweep import sweep_cfg
    core = TestCore(tmp_path)
    sweep_cfg(core.cfg)
    loop = CombatLoop(core, core.map_doc)
    acquired = []

    def prepare():
        def check():
            ok = loop._lock.acquire(timeout=.05)
            acquired.append(ok)
            if ok:
                loop._lock.release()
        worker = threading.Thread(target=check)
        worker.start()
        worker.join()
        raise RuntimeError('preparation probe')

    monkeypatch.setattr(loop, '_prepare_sweep', prepare, raising=False)
    try:
        loop.start_session(True, strategy='sweep')
    except RuntimeError as exc:
        assert str(exc) == 'preparation probe'
    finally:
        loop.stop_session()
    assert acquired == [True]


def test_preparing_start_is_cancelled_by_stop(tmp_path):
    loop, core = scene(tmp_path)
    loop.stop_session()
    original = loop._prepare_sweep

    def cancelled_prepare():
        prepared = original()
        loop.stop_session()
        return prepared

    loop._prepare_sweep = cancelled_prepare
    with pytest.raises(ExecutorBusy, match='准备期间'):
        loop.start_session(True, strategy='sweep')
    assert not loop.running and not loop._owns_control


def test_directional_skill_does_not_attack_rear_while_walking(tmp_path):
    from tests.combat.sweep.test_sweep_skills import config
    from tests.combat.test_combat import mob
    loop, core = scene(tmp_path)
    try:
        settings = config()
        loop.cfg['skills']['front'] = settings['skills']['front']
        loop.cfg['combat']['skill'] = 'front'
        loop._select_sweep_skill()
        t = time.perf_counter()
        frame(core, t)
        loop.tick(t)
        core.driver.active.add('right')
        frame(core, t + 1., [mob(1, x=50)])
        loop.tick(t + 1.)
        assert 'custom' not in core.driver.downs and 'attack' not in core.driver.downs
    finally:
        loop.stop_session()


def test_endpoint_turn_attacks_rear_before_departure(tmp_path):
    from tests.combat.sweep.test_sweep_skills import config
    from tests.combat.test_combat import mob
    loop, core = scene(tmp_path)
    try:
        settings = config()
        loop.cfg['skills']['front'] = settings['skills']['front']
        loop.cfg['combat']['skill'] = 'front'
        loop._select_sweep_skill()
        t = time.perf_counter()
        loop.sweep.index = len(loop.sweep.main) - 1
        point = loop.sweep.current
        loop.sweep.advance()
        loop._sweep_arrived(t, 'test')
        core.driver.facing = 'right'
        frame(core, t + 1., [mob(1, x=point.x - 50, pid=point.platform_id)],
              pid=point.platform_id, x=point.x)
        loop.tick(t + 1.)
        assert 'custom' in core.driver.downs
        assert core.driver.downs.index('left') < core.driver.downs.index('custom')
    finally:
        loop.stop_session()


def test_restart_without_strategy_defaults_to_sweep_and_keeps_selected_skill(tmp_path):
    from tests.combat.sweep.test_sweep_skills import config
    loop, core = scene(tmp_path)
    settings = config()
    loop.cfg['skills']['front'] = settings['skills']['front']
    loop.cfg['skills']['front']['runtime_supported'] = False
    loop.cfg['combat']['skill'] = 'front'
    loop._select_sweep_skill()
    loop.stop_session()
    try:
        loop.start_session(True)
        assert loop.strategy == 'sweep' and loop.caster.skill_name == 'front'
    finally:
        loop.stop_session()


def test_stale_perception_no_longer_stops_session(tmp_path):
    """感知断流改由统一脱困的 frame_stale 线索接手（06B §9.4），不再直接停会话。"""
    loop, core = scene(tmp_path)
    try:
        t = time.perf_counter()
        frame(core, t)
        loop.tick(t)
        core.snapshot['stale'] = True
        for k in range(1, 8):
            loop.tick(t + k)
        assert loop.running and loop.status()['stop_reason'] == ''
    finally:
        loop.stop_session()


def test_starting_from_ring_tail_does_not_count_incomplete_calibration_lap(tmp_path):
    loop, core = scene(tmp_path)
    try:
        route = loop.sweep
        tail = route.main[-1]
        route.start({'platform': tail.platform_id, 'x': tail.x})
        route.advance()
        assert route.laps == 0
        for _ in route.main:
            route.advance()
        assert route.laps == 1
    finally:
        loop.stop_session()


def test_sweep_action_result_keeps_start_and_goal(tmp_path):
    loop, _ = scene(tmp_path)
    try:
        loop.worker = SimpleNamespace(is_alive=lambda: False)
        loop._result = {'ok': True, 'timing': {'walk_start': 10., 'walk_end': 12.}}
        loop._owner, loop._action_kind = 'sweep', 'navigate'
        loop._sweep_start_pose = {'platform': 1, 'x': 100.}
        loop._action_platform, loop._action_x = 2, 500.
        loop._sweep_kind = 'navigate'
        loop._poll_worker(time.perf_counter())
        event = next(e for e in loop.events if e['kind'] == 'action_result')
        assert event['start_pose'] == {'platform': 1, 'x': 100.}
        assert event['goal_pose'] == {'platform': 2, 'x': 500.}
        assert event['action'] == 'navigate'
    finally:
        loop.stop_session()


def test_new_session_resets_previous_tick_maximum(tmp_path):
    loop, _ = scene(tmp_path)
    loop.stop_session()
    loop.max_tick_ms, loop.last_tick_ms = 2400., 300.
    loop.max_tick_phases_ms = {'prepare': 2400.}
    try:
        loop.start_session(True, strategy='sweep')
        assert loop.max_tick_ms == loop.last_tick_ms == 0.
        assert not loop.max_tick_phases_ms
    finally:
        loop.stop_session()
