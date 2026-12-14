"""下行连续走出仅用于明确的下降边；模拟按键不会发往游戏。"""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from src.common.config import load_config
from src.combat.sweep.route import SweepPoint, SweepRoute
from src.topology.model import Edge, Foothold, Platform, TopologyGraph


def descent_route(direction='right', action='walk_off', target_y=200., enabled=True):
    source = Platform(1, [Foothold(1, 0, 0, 0, 100, 1000, 100, 0, 0)])
    lo, hi = (950, 1500) if direction == 'right' else (-500, 50)
    target = Platform(2, [Foothold(2, 0, 0, lo, target_y, hi, target_y, 0, 0)])
    takeoff = (999, 1000) if direction == 'right' else (0, 1)
    landing = (1040, 1050) if direction == 'right' else (-50, -40)
    edge = Edge(1, 1, 2, action, direction, takeoff, landing, .5)
    graph = TopologyGraph('test', {1: source, 2: target}, [], [], [edge])
    cfg = load_config()
    cfg['sweep']['continuous_descents'] = enabled
    goal = SweepPoint(2, sum(landing)/2)
    route = SweepRoute([goal], graph, cfg, 0, 1)
    return route, edge


@pytest.mark.parametrize('direction', ['left', 'right'])
def test_downward_walk_off_bypasses_stopping_prewalk(direction):
    route, edge = descent_route(direction)
    action, kind = route.next_action({'platform': 1, 'x': 500.})
    assert kind == 'navigate' and action.kind == 'navigate'
    assert action.platform_id == edge.target and action.edge_id == edge.id


@pytest.mark.parametrize('target_y', [100., 50.])
def test_level_or_upward_jump_keeps_runup_prewalk(target_y):
    route, edge = descent_route(action='jump', target_y=target_y)
    action, kind = route.next_action({'platform': 1, 'x': 500.})
    assert kind == 'prewalk' and action.kind == 'walk'
    assert action.x == 939.


def test_disabling_continuous_descents_keeps_legacy_prewalk():
    route, edge = descent_route(enabled=False)
    route.cfg['sweep']['flow_route'] = False
    action, kind = route.next_action({'platform': 1, 'x': 500.})
    assert kind == 'prewalk' and action.x == 939.


def test_disabled_descent_with_flow_route_stages_at_m3_walk_off_point():
    route, edge = descent_route(enabled=False)
    action, kind = route.next_action({'platform': 1, 'x': 500.})
    # M3 _walk_off 先走到端点前15px；预置到该点后M3无需再刹车点按。
    assert kind == 'prewalk' and action.x == 985.


def test_descent_uses_local_surface_height_on_slopes():
    route, edge = descent_route()
    route.graph.platforms[1].segments = [Foothold(1, 0, 0, 0, 300, 1000, 100, 0, 0)]
    assert route.graph.platforms[1].y == route.graph.platforms[2].y
    action, kind = route.next_action({'platform': 1, 'x': 500.})
    assert kind == 'navigate' and action.edge_id == edge.id


def test_down_jump_keeps_existing_trigger_and_rope_protection():
    route, edge = descent_route(action='down_jump')
    action, kind = route.next_action({'platform': 1, 'x': 500.})
    assert kind == 'prewalk' and action.kind == 'walk'


@pytest.mark.parametrize('target_y', [100., 50.])
def test_walk_off_label_alone_cannot_enable_level_or_upward_descent(target_y):
    route, edge = descent_route(target_y=target_y)
    action, kind = route.next_action({'platform': 1, 'x': 500.})
    assert kind == 'prewalk' and action.edge_id is None


def test_mixed_route_returns_control_before_later_continuous_descent():
    route, edge = descent_route()
    graph = route.graph
    graph.platforms[3] = Platform(3, [Foothold(3, 0, 0, 1100, 300, 1600, 300, 0, 0)])
    graph.edges = [replace(edge, action='jump'),
                   Edge(2, 2, 3, 'walk_off', 'right', (1499, 1500), (1540, 1550), .5)]
    route.main = [SweepPoint(3, 1550.)]
    action, kind = route.next_action({'platform': 1, 'x': 999.})
    assert kind == 'navigate' and action.platform_id == 2 and action.edge_id is None
    action, kind = route.next_action({'platform': 2, 'x': 1045.})
    assert kind == 'navigate' and action.platform_id == 3 and action.edge_id == 2


def simulated_descent(direction='right'):
    from tests.motion.test_motion import setup
    graph, world, motion, cancel = setup(200, 440)
    source = world.platform.id
    edge = next(e for e in graph.edges if e.source == source and e.action == 'walk_off'
                and e.direction == direction)
    events = []
    motion.driver.add_listener(lambda key, down, ts:
        events.append((key, down, world.t, world.platform.id if world.platform else None)))
    return world, motion, cancel, edge, events


@pytest.mark.parametrize('direction', ['left', 'right'])
def test_continuous_descent_holds_direction_until_leaving_source(direction):
    from src.combat.sweep.motion import execute_descent
    world, motion, cancel, edge, events = simulated_descent(direction)
    result = execute_descent(motion, edge)
    assert result.ok and result.landed == edge.target
    assert not motion.driver.active
    releases = [e for e in events if e[0] == direction and not e[1]]
    assert releases and all(e[3] != edge.source for e in releases)
    assert not any(e[0] == 'jump' and e[1] for e in events)


def test_continuous_descent_cancel_releases_keys():
    from src.combat.sweep.motion import execute_descent
    world, motion, cancel, edge, events = simulated_descent()
    original_sleep = motion.sleep
    def cancelling_sleep(dt):
        original_sleep(dt)
        if world.t >= .1:
            cancel.set()
    motion.sleep = cancelling_sleep
    result = execute_descent(motion, edge)
    assert not result.ok and result.reason == '急停'
    assert not motion.driver.active


def test_continuous_descent_blocked_input_never_presses_direction():
    from src.combat.sweep.motion import execute_descent
    world, motion, cancel, edge, events = simulated_descent()
    motion.driver.gate = lambda: False
    result = execute_descent(motion, edge)
    assert not result.ok and not motion.driver.active
    assert not any(e[1] for e in events)


def test_continuous_descent_obstruction_has_bounded_timeout():
    from src.combat.sweep.motion import execute_descent
    world, motion, cancel, edge, events = simulated_descent()
    world.step = lambda dt: None
    result = execute_descent(motion, edge)
    assert not result.ok and world.t < 5.
    assert not motion.driver.active


def test_continuous_descent_rejects_changed_source_before_pressing():
    from src.combat.sweep.motion import execute_descent
    world, motion, cancel, edge, events = simulated_descent()
    edge = replace(edge, source=edge.target)
    result = execute_descent(motion, edge)
    assert not result.ok and not any(e[1] for e in events)


def test_continuous_descent_reports_unexpected_landing_instead_of_success():
    from src.combat.sweep.motion import execute_descent
    world, motion, cancel, edge, events = simulated_descent()
    motion.graph.platforms[100] = Platform(100, [Foothold(100, 0, 0, 0, 600, 1000, 600, 0, 0)])
    result = execute_descent(motion, replace(edge, target=100))
    assert not result.ok and result.landed == edge.target
    assert not motion.driver.active


def test_source_recovery_jump_does_not_begin_fall_phase_before_edge():
    from src.combat.sweep.motion import execute_descent
    world, motion, cancel, edge, events = simulated_descent()
    source = motion.graph.platforms[edge.source]
    source.segments = [replace(source.segments[0], x2=900)]
    edge = replace(edge, takeoff=(899, 900), landing=(930, 950))
    original_sleep = motion.sleep
    jumped = False
    def recovering_sleep(dt):
        nonlocal jumped
        original_sleep(dt)
        if not jumped and world.t >= .1:
            jumped = True
            motion.driver.key_down('jump')
        elif jumped and world.t >= .2 and 'jump' in motion.driver.active:
            motion.driver.key_up('jump')
    motion.sleep = recovering_sleep
    result = execute_descent(motion, edge)
    assert result.ok and result.landed == edge.target
    assert all(e[3] != edge.source for e in events if e[0] == 'right' and not e[1])


def test_sweep_worker_executes_selected_descent_and_records_motion_step(tmp_path):
    from src.combat.loop import CombatLoop
    from src.combat.models import CombatAction
    from tests.combat.test_combat_integration import TestCore
    world, motion, cancel, edge, events = simulated_descent()
    core = TestCore(tmp_path)
    core.motion, core.driver = motion, motion.driver
    core.navigator = SimpleNamespace(navigate=lambda *a: pytest.fail('下降边不应再走停稳导航'))
    combat = CombatLoop(core, core.map_doc)
    motion.sleep = world.sleep
    combat._submit(CombatAction('navigate', edge.target, sum(edge.landing)/2,
                                edge_id=edge.id), 'sweep', 0.)
    combat.worker.join(2.)
    assert not combat.worker.is_alive()
    assert combat._result['ok']
    assert combat._result['motion_steps'][0]['edge'] == edge.id
    assert combat._result['motion_steps'][0]['action'] == 'walk_off'


def prepare_active_descent(tmp_path):
    import time
    from tests.combat.test_combat_sweep import scene, frame
    combat, core = scene(tmp_path)
    now = time.perf_counter()
    frame(core, now)
    combat.tick(now)
    combat._action_kind = combat._sweep_kind = 'navigate'
    combat._action_edge_id = core.motion.graph.edges[0].id
    combat._sweep_start_pose = {'platform': 1, 'x': 100.}
    return combat, core, now


def test_descent_approach_casts_at_once_then_stops(tmp_path):
    """11-08 按手动习惯：下降边的接近段遇怪，立刻按住技能并停步（不再边走边打、继续下降）。"""
    from tests.combat.test_combat import mob
    from tests.combat.test_combat_sweep import frame
    combat, core, now = prepare_active_descent(tmp_path)
    try:
        core.driver.active.add('right')
        frame(core, now+1., [mob()], grounded=True)
        combat.tick(now+1.)
        # 11-09 默认先松方向键、下一拍再出手（cast_while_walking 关）
        assert combat._cancel_reason == 'sweep_stop_cast' and 'attack' not in core.driver.downs
        combat.cfg['combat']['cast_while_walking'] = True                     # 走着出手模式：当拍按住技能并停步
        combat._action_cancel.clear(); combat._cancel_reason = ''
        frame(core, now+1.1, [mob()], grounded=True)
        combat.tick(now+1.1)
        assert combat.status()['sweep']['walking_casts'] == 1
        assert combat._cancel_reason == 'sweep_attack' and 'attack' in core.driver.active
    finally:
        combat.stop_session()


def test_descent_falling_phase_does_not_cast(tmp_path):
    from tests.combat.test_combat import mob
    from tests.combat.test_combat_sweep import frame
    combat, core, now = prepare_active_descent(tmp_path)
    try:
        frame(core, now+1., [mob()], pid=2, grounded=False)
        combat.tick(now+1.)
        assert 'attack' not in core.driver.downs
        assert not combat._action_cancel.is_set()
    finally:
        combat.stop_session()


def test_slope_stop_during_descent_is_not_navigation_failure(tmp_path):
    from tests.combat.test_combat import mob
    from tests.combat.test_combat_sweep import frame, finish
    combat, core, now = prepare_active_descent(tmp_path)
    try:
        frame(core, now+1., [mob()], grounded=False)
        combat.tick(now+1.)
        assert combat._cancel_reason == 'sweep_stop_cast'
        finish(combat, False, '急停')
        frame(core, now+1.2, [mob()], grounded=False)
        combat.tick(now+1.2)
        assert combat._sweep_failures == 0 and combat.running
    finally:
        combat.stop_session()


@pytest.mark.parametrize('grounded', [True, False])
def test_descent_source_step_recovery_requires_grounding(tmp_path, grounded):
    from tests.combat.test_combat_sweep import frame
    combat, core, now = prepare_active_descent(tmp_path)
    try:
        core.driver.active.add('right')
        combat._sweep_still = (now, 100.)
        frame(core, now+2., grounded=grounded)
        combat._sweep_unstick(now+2.)
        assert ('jump' in core.driver.downs) == grounded
    finally:
        combat.stop_session()


def test_descent_chain_uses_release_soft_for_internal_cancel_and_release_all_for_emergency():
    import threading
    from src.combat.loop import MotionCancellation
    from src.combat.sweep.motion import execute_descent_chain
    world, motion, cancel, edge, _ = simulated_descent('right')
    external = threading.Event()
    internal = threading.Event()
    motion.cancel = MotionCancellation(external, internal)
    calls = []
    orig_soft = motion.driver.release_soft
    orig_all = motion.driver.release_all
    motion.driver.release_soft = lambda: (calls.append('soft'), orig_soft())
    motion.driver.release_all = lambda: (calls.append('all'), orig_all())

    orig_sleep = motion.sleep
    def abort_internal(dt):
        orig_sleep(dt)
        if world.t >= 0.05:
            internal.set()
    motion.sleep = abort_internal
    res = execute_descent_chain(motion, [edge])
    assert not res[0].ok and calls == ['soft']

    calls.clear()
    internal.clear()
    world2, motion2, _, edge2, _ = simulated_descent('right')
    external2 = threading.Event()
    internal2 = threading.Event()
    motion2.cancel = MotionCancellation(external2, internal2)
    motion2.driver.release_soft = lambda: calls.append('soft')
    motion2.driver.release_all = lambda: (calls.append('all'), motion2.driver.active.clear())
    orig_sleep2 = motion2.sleep
    def abort_external(dt):
        orig_sleep2(dt)
        if world2.t >= 0.05:
            external2.set()
    motion2.sleep = abort_external
    res2 = execute_descent_chain(motion2, [edge2])
    assert not res2[0].ok and calls == ['all']
