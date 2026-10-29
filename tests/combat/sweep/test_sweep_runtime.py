"""通用扫荡在会话边界和决策循环中的接线回归。"""
import threading
import time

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


def test_adaptive_is_evaluated_only_on_main_lap_boundary(tmp_path):
    loop, core = scene(tmp_path)
    try:
        loop.cfg['sweep']['tower_trigger'] = 'adaptive'
        loop._enable_sweep_adaptive(False)
        decisions = []
        loop._sweep_adaptive.decide = lambda *args: decisions.append(args) or {'trigger': False}
        t = time.perf_counter()
        loop.sweep.index = 0
        frame(core, t, x=500.)
        loop.tick(t)
        assert decisions == []
        loop.sweep.index = len(loop.sweep.main)-1
        loop.sweep._main_progress = len(loop.sweep.main)-1
        loop.sweep.advance()
        loop._sweep_arrived(t+10., 'test')
        assert len(decisions) == 1
        loop._sweep_arrived(t+10.1, 'test')
        assert len(decisions) == 1
    finally:
        loop.stop_session()


def test_sweep_costs_save_on_stop_without_dynamic_travel(tmp_path):
    from types import SimpleNamespace
    loop, core = scene(tmp_path)
    saved = []
    loop.costs = SimpleNamespace(save=lambda: saved.append(True))
    loop.stop_session()
    assert saved == [True]


def test_preparing_start_is_cancelled_by_stop(tmp_path):
    loop, core = scene(tmp_path)
    loop.stop_session()
    original = loop._prepare_sweep
    def cancelled_prepare():
        prepared = original()
        loop.stop_session()
        return prepared
    loop._prepare_sweep = cancelled_prepare
    import pytest
    from src.bridge.actions import ExecutorBusy
    with pytest.raises(ExecutorBusy, match='准备期间'):
        loop.start_session(True, strategy='sweep')
    assert not loop.running and not loop._owns_control


def test_ready_rebuild_is_installed_only_at_lap_boundary(tmp_path):
    from src.combat.sweep.route import build_sweep_route
    from types import SimpleNamespace
    loop, core = scene(tmp_path)
    try:
        old = loop.sweep
        from src.combat.sweep.route import build_sweep_plan
        new = build_sweep_route(loop.spawns, core.motion.graph, loop.cfg,
                               plan=build_sweep_plan(loop.spawns, core.motion.graph, loop.cfg))
        new.tower_spawn_ids = set()
        loop._sweep_rebuilt = new
        loop._sweep_learning = SimpleNamespace(should_rebuild=lambda *a, **kw: False,
                                               calibrating=lambda laps: False)
        loop.sweep.advance()
        loop._sweep_arrived(time.perf_counter(), 'test')
        assert loop.sweep is old
        loop.sweep.index = len(old.main)-1
        loop.sweep._main_progress = len(old.main)-1
        loop.sweep.advance()
        loop._sweep_arrived(time.perf_counter(), 'test')
        assert loop.sweep is new and new.laps == 1
        assert any(e['kind'] == 'sweep_route_rebuilt' for e in loop.events)
    finally:
        loop.stop_session()


def test_skipping_last_tower_point_keeps_return_in_tower_segment(tmp_path):
    from src.combat.sweep.route import SweepPoint
    loop, core = scene(tmp_path)
    try:
        loop._enable_sweep_adaptive(False)
        loop.sweep.tower = [SweepPoint(2, 500)]
        loop.sweep.phase = 'tower'
        loop._sweep_adaptive.begin_tower(10., 1)
        loop._sweep_attributed_kills = 3
        loop._sweep_skip_tower(20., 'test')
        assert loop._sweep_adaptive.active is not None
        loop._sweep_attributed_kills = 4
        loop.sweep.advance()
        loop._sweep_arrived(30., 'test')
        assert loop._sweep_adaptive.active is None
        assert loop._sweep_adaptive.pending[0]['tower_kills'] == 3
        assert loop._sweep_adaptive.pending[0]['tower_seconds'] == 20.
    finally:
        loop.stop_session()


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
        frame(core, t); loop.tick(t)
        core.driver.active.add('right')
        frame(core, t+1., [mob(1, x=50)])
        loop.tick(t+1.)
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
        loop.sweep.index = len(loop.sweep.main)-1
        point = loop.sweep.current
        loop.sweep.advance()
        loop._sweep_arrived(t, 'test')
        core.driver.facing = 'right'
        frame(core, t+1., [mob(1, x=point.x-50, pid=point.platform_id)],
              pid=point.platform_id, x=point.x)
        loop.tick(t+1.)
        assert 'custom' in core.driver.downs
        assert core.driver.downs.index('left') < core.driver.downs.index('custom')
    finally:
        loop.stop_session()


def test_known_hazard_jumps_after_short_stall(tmp_path):
    from src.combat.sweep.hazards import HazardStore
    loop, core = scene(tmp_path)
    try:
        loop.sweep_hazards = HazardStore('test', tmp_path/'hazards')
        loop.sweep_hazards.record(1, 120., 'sweep_unstick_jump', 1.)
        t = time.perf_counter()
        frame(core, t); loop.tick(t)
        core.driver.active.add('right')
        loop._sweep_still = (t, 100.)
        loop._sweep_unstick(t+.31)
        assert 'jump' in core.driver.downs
    finally:
        loop.stop_session()


def test_restart_without_strategy_defaults_to_sweep_and_keeps_selected_skill(tmp_path):
    from tests.combat.sweep.test_sweep_skills import config
    loop, core = scene(tmp_path)
    settings = config()
    loop.cfg['skills']['front'] = settings['skills']['front']
    # Legacy WZ metadata must not require live calibration to start.
    loop.cfg['skills']['front']['runtime_supported'] = False
    loop.cfg['combat']['skill'] = 'front'
    loop._select_sweep_skill()
    loop.stop_session()
    try:
        loop.start_session(True)
        assert loop.strategy == 'sweep' and loop.caster.skill_name == 'front'
    finally:
        loop.stop_session()


def test_stale_perception_no_longer_stops_and_occlusion_still_records_hazard(tmp_path):
    """旧的断流停止入口已删除；感知断流改由统一脱困的 frame_stale 线索接手（06B §9.4）。

    扫荡风险点（人物识别不可用）仍然只记录、不停止，并带当前时间写入风险库。
    """
    from src.combat.sweep.hazards import HazardStore
    loop, core = scene(tmp_path)
    try:
        loop.sweep_hazards = HazardStore('test', tmp_path/'hazards')
        t = time.perf_counter()
        frame(core, t); loop.tick(t)
        core.snapshot['stale'] = True
        for k in range(1, 8):
            loop.tick(t+k)
        assert loop.running and loop.status()['stop_reason'] == ''
        assert loop.sweep_hazards.clusters
        assert loop.sweep_hazards.clusters[0]['time'] > 0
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


def test_adaptive_setup_uses_precomputed_coverage_inside_session_lock(tmp_path, monkeypatch):
    loop, core = scene(tmp_path)
    try:
        def forbidden(*args, **kwargs):
            raise AssertionError('锁内不能重新采样全图覆盖')
        monkeypatch.setattr('src.combat.sweep.route._static_spawn_ids', forbidden)
        loop._enable_sweep_adaptive(False)
    finally:
        loop.stop_session()


def test_single_point_ring_has_timed_boundaries_for_adaptive_tower(tmp_path):
    from src.combat.sweep.route import SweepPoint
    loop, core = scene(tmp_path)
    try:
        loop.sweep.main = [SweepPoint(1, 100)]
        loop.sweep.tower = [SweepPoint(2, 500)]
        loop.sweep.tower_spawn_ids = {2, 3}
        loop._enable_sweep_adaptive(False)
        loop.cfg['sweep']['tower_trigger'] = 'adaptive'
        loop.cfg['sweep']['holding_lap_s'] = 10.
        t = time.perf_counter()
        loop._sweep_adaptive.observe_crowd(5, t+1.)
        frame(core, t); loop.tick(t)
        assert loop.sweep.laps == 0
        frame(core, t+9); loop.tick(t+9)
        assert loop.sweep.laps == 0
        frame(core, t+10.1); loop.tick(t+10.1)
        assert loop.sweep.laps == 1 and loop.sweep.phase == 'tower'
    finally:
        loop.stop_session()


def test_single_point_tower_return_ends_segment_on_actual_pose(tmp_path):
    from src.combat.sweep.route import SweepPoint
    loop, core = scene(tmp_path)
    try:
        loop.sweep.main = [SweepPoint(1, 100)]
        loop.sweep.tower_spawn_ids = {2}
        loop._enable_sweep_adaptive(False)
        t = time.perf_counter()
        loop._sweep_adaptive.begin_tower(t, 1)
        loop._sweep_tower_returning = True
        loop._sweep_attributed_kills = 4
        frame(core, t+20)
        loop.tick(t+20)
        assert loop._sweep_adaptive.active is None
        assert not loop._sweep_tower_returning
        assert loop._sweep_adaptive.pending[0]['tower_seconds'] == 20.
        assert loop._sweep_adaptive.pending[0]['tower_kills'] == 3
        assert loop.sweep.laps == 0
    finally:
        loop.stop_session()


def test_sweep_action_result_keeps_start_and_goal_for_cost_replay(tmp_path):
    from types import SimpleNamespace
    loop, _ = scene(tmp_path)
    try:
        loop.worker = SimpleNamespace(is_alive=lambda: False)
        loop._result = {'ok': True, 'timing': {'walk_start':10., 'walk_end':12.}}
        loop._owner, loop._action_kind = 'sweep', 'navigate'
        loop._sweep_start_pose = {'platform':1, 'x':100.}
        loop._action_platform, loop._action_x = 2, 500.
        loop._sweep_kind = 'navigate'
        loop._poll_worker(time.perf_counter())
        event = next(e for e in loop.events if e['kind'] == 'action_result')
        assert event['start_pose'] == {'platform':1, 'x':100.}
        assert event['goal_pose'] == {'platform':2, 'x':500.}
        assert event['action'] == 'navigate'
    finally:
        loop.stop_session()


def test_new_session_resets_previous_tick_maximum(tmp_path):
    loop, _ = scene(tmp_path)
    loop.stop_session()
    loop.max_tick_ms, loop.last_tick_ms = 2400., 300.
    loop.max_tick_phases_ms = {'prepare':2400.}
    try:
        loop.start_session(True, strategy='sweep')
        assert loop.max_tick_ms == loop.last_tick_ms == 0.
        assert not loop.max_tick_phases_ms
    finally:
        loop.stop_session()


def test_crowd_does_not_count_other_species_in_overlapping_zones(tmp_path, monkeypatch):
    from src.combat.sites import SpawnPoint
    from src.combat.view import ViewRect
    from tests.combat.test_combat import mob
    loop, core = scene(tmp_path)
    try:
        loop.spawns = [SpawnPoint(0, 1, 100., 100., (0.,1000.), '0100101'),
                       SpawnPoint(1, 1, 100., 100., (0.,1000.), '0100102')]
        loop.sweep.tower_spawn_ids = {1}
        loop._enable_sweep_adaptive(False)
        monkeypatch.setattr('src.combat.control.sweep.view_rect', lambda *args: ViewRect(0,1000,0,300))
        t = time.perf_counter()
        frame(core, t, [mob(1)])
        loop._sweep_observe(core.snapshot, t)
        assert loop._sweep_adaptive.crowd == 0
        frame(core, t+1, [dict(mob(2),mob_id='0100102')])
        loop._sweep_observe(core.snapshot, t+1)
        assert loop._sweep_adaptive.crowd == 1
    finally:
        loop.stop_session()
