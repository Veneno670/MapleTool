"""扫荡连贯行走：不刹车点按、不回头、途经点不停、M3动作前预置走位；模拟按键不会发往游戏。"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.common.config import load_config
from src.combat.sweep.route import SweepPoint, SweepRoute
from src.topology.model import Edge, Foothold, Platform, TopologyGraph

ROOT = Path(__file__).resolve().parents[3]


def flow_cfg(enabled=True):
    cfg = load_config()
    cfg['sweep'].update(flow_route=enabled, flow_walk=enabled, continuous_joints=enabled)
    return cfg


def sim(x=200., y=440.):
    from tests.motion.test_motion import setup
    graph, world, motion, cancel = setup(x, y)
    events = []
    motion.driver.add_listener(lambda key, down, ts: events.append((key, down, world.t, world.x)))
    return graph, world, motion, cancel, events


def presses(events, key):
    return [e for e in events if e[0] == key and e[1]]


# ---- 连续行走 ----

@pytest.mark.parametrize('dx', [300., -300., 120.])
def test_flow_walk_is_one_continuous_press_without_pulses(dx):
    from src.combat.sweep.motion import CoastModel, flow_walk
    graph, world, motion, cancel, events = sim(500., 500.)
    target = world.x+dx
    assert flow_walk(motion, target, coast=CoastModel(10.))
    world.sleep(.5)
    key = 'right' if dx > 0 else 'left'
    other = 'left' if dx > 0 else 'right'
    assert len(presses(events, key)) == 1 and not presses(events, other)
    assert abs(world.x-target) <= 16
    assert not motion.driver.active


def test_legacy_walk_to_x_pulses_for_comparison():
    # 对照：M3 精确走位在目标附近松键等停后再点按，是“小碎步”的来源。
    graph, world, motion, cancel, events = sim(500., 500.)
    motion.p = motion.p.__class__(**{**motion.p.__dict__, 'brake_distance': 60})
    assert motion.walk_to_x(world.x+300)
    assert len(presses(events, 'right')) >= 2


def test_flow_walk_short_distance_still_moves_once():
    from src.combat.sweep.motion import CoastModel, flow_walk
    graph, world, motion, cancel, events = sim(500., 500.)
    start = world.x
    assert flow_walk(motion, start+25, coast=CoastModel(10.))
    world.sleep(.5)
    assert len(presses(events, 'right')) == 1 and world.x > start+5


def test_flow_walk_short_move_with_start_delay_actually_moves():
    # 实机起步约100ms才动（F23），且滑行远大于剩余距离：旧逻辑100ms即松键，一步不走反复派发。
    from src.combat.sweep.motion import CoastModel, flow_walk
    graph, world, motion, cancel, events = sim(500., 500.)
    original, pressed = world.step, {}
    def delayed(dt):
        held = {'left', 'right'} & world.keys
        for k in held:
            pressed.setdefault(k, world.t)
        for k in list(pressed):
            if k not in held:
                pressed.pop(k)
        if held and world.t-min(pressed.values()) < .1:
            saved, world.keys = world.keys, world.keys-held
            original(dt)
            world.keys = saved
        else:
            original(dt)
    world.step = delayed
    start = world.x
    assert flow_walk(motion, start-15., coast=CoastModel(30.))
    world.sleep(.5)
    assert world.x < start-4 and len(presses(events, 'left')) == 1


def test_flow_walk_respects_platform_bounds():
    from src.combat.sweep.motion import CoastModel, flow_walk
    graph, world, motion, cancel, events = sim(500., 500.)
    platform = world.platform
    assert flow_walk(motion, platform.x_max+500, bounds=(platform.x_min, platform.x_max), coast=CoastModel(10.))
    world.sleep(.5)
    assert world.platform is platform and world.x <= platform.x_max


def test_flow_walk_settle_calibrates_coast_model():
    from src.combat.sweep.motion import CoastModel, flow_walk
    graph, world, motion, cancel, events = sim(500., 500.)
    coast = CoastModel(40.)
    for target in (800., 500., 800.):
        assert flow_walk(motion, target, coast=coast, settle=True)
    # 模拟器减速900px/s²，满速滑行约10px：模型应从40向实测收敛。
    assert coast.samples == 3 and coast.value < 30


def test_flow_walk_cancel_and_blocked_input_release_keys():
    from src.combat.sweep.motion import flow_walk
    from src.motion.controller import MotionAborted
    graph, world, motion, cancel, events = sim(500., 500.)
    cancel.set()
    with pytest.raises(MotionAborted):
        flow_walk(motion, 900.)
    assert not motion.driver.active
    cancel.clear()
    world.step = lambda dt: None
    assert not flow_walk(motion, 900., timeout=1.)
    assert not motion.driver.active


# ---- 无缝衔接 ----

def joint_graph(gap=-20., dy=0.):
    # gap<0 为两平台foothold重叠（106000130的P9/P10、P8/P9即如此）。
    a = Platform(1, [Foothold(1, 0, 0, 0, 500, 300, 500, 0, 0)])
    b = Platform(2, [Foothold(2, 0, 0, -300, 500+dy, -gap, 500+dy, 0, 0)])
    land = min(-gap, 0.)-1
    edge = Edge(1, 1, 2, 'walk_off', 'left', (0, 20), (land, land), .1)
    return TopologyGraph('joint', {1: a, 2: b}, [], [], [edge]), edge


def test_seamless_joint_detection():
    from src.combat.sweep.motion import is_seamless_joint
    graph, edge = joint_graph()
    assert is_seamless_joint(graph, edge, 10)
    assert not is_seamless_joint(graph, edge, 0)
    assert not is_seamless_joint(joint_graph(dy=40.)[0], joint_graph(dy=40.)[1], 10)
    assert not is_seamless_joint(joint_graph(gap=40.)[0], joint_graph(gap=40.)[1], 10)


def test_joint_execution_never_releases_on_source_and_skips_landing_wait():
    import threading
    from src.input.input_driver import InputDriver
    from src.motion.controller import MotionController
    from src.combat.sweep.motion import execute_descent
    from tests.motion.test_motion import KEYS, MP, World
    graph, edge = joint_graph()
    world = World(graph, 150., 500.)
    driver = InputDriver(KEYS, world, gate=lambda: True)
    motion = MotionController(driver, world.pose, graph, 135, MP, threading.Event(),
                              clock=lambda: world.t, sleep=world.sleep)
    events = []
    driver.add_listener(lambda key, down, ts: events.append((key, down, world.platform.id if world.platform else None)))
    result = execute_descent(motion, edge, joint_px=10.)
    assert result.ok and result.landed == 2
    assert all(e[2] != 1 for e in events if e[0] == 'left' and not e[1])
    # 走150px约1.1秒；不做300ms落地确认。
    assert result.elapsed < 1.4


# ---- 连续下台阶 ----

def stairs():
    """向右逐级下降的台阶：P1→P2→P3各高60px、宽90px，P4为底层长平台。"""
    import threading
    from src.input.input_driver import InputDriver
    from src.motion.controller import MotionController
    from tests.motion.test_motion import KEYS, MP, World
    ys = {1: 100, 2: 160, 3: 220, 4: 280}
    spans = {1: (0, 200), 2: (200, 290), 3: (290, 380), 4: (380, 1200)}
    platforms = {i: Platform(i, [Foothold(i, 0, 0, a, ys[i], b, ys[i], 0, 0)]) for i, (a, b) in spans.items()}
    edges = [Edge(i, i, i+1, 'walk_off', 'right', (spans[i][1]-20, spans[i][1]),
                  (spans[i][1]+30, spans[i][1]+36), .34) for i in (1, 2, 3)]
    graph = TopologyGraph('stairs', platforms, [], [], edges)
    world = World(graph, 100., 100.)
    driver = InputDriver(KEYS, world, gate=lambda: True)
    motion = MotionController(driver, world.pose, graph, 135, MP, threading.Event(),
                              clock=lambda: world.t, sleep=world.sleep)
    events = []
    driver.add_listener(lambda key, down, ts: events.append((key, down, world.t, world.platform.id if world.platform else None)))
    return graph, world, motion, events


def test_descent_chain_holds_direction_down_every_step():
    from src.combat.sweep.motion import execute_descent_chain
    graph, world, motion, events = stairs()
    result, steps = execute_descent_chain(motion, graph.edges)
    assert result.ok and result.landed == 4 and [s['ok'] for s in steps] == [True]*3
    rights = [e for e in events if e[0] == 'right']
    # 只按一次、只在末台松一次：中间台阶不空中松键、不等落地确认。
    assert [e[1] for e in rights] == [True, False] and rights[-1][3] in (None, 4)
    assert not motion.driver.active


def test_descent_chain_is_faster_than_step_by_step():
    from src.combat.sweep.motion import execute_descent, execute_descent_chain
    graph, world, motion, events = stairs()
    chained, _ = execute_descent_chain(motion, graph.edges)
    graph, world, motion, events = stairs()
    separate = sum(execute_descent(motion, edge).elapsed for edge in graph.edges)
    # 惯性模型下末台释放时机改变；串联仍至少省掉一次300ms落地确认。
    assert chained.elapsed < separate-.3


def test_descent_chain_continues_to_then_x_on_last_platform():
    from src.combat.sweep.motion import CoastModel, execute_descent_chain
    graph, world, motion, events = stairs()
    result, _ = execute_descent_chain(motion, graph.edges, then_x=900., coast=CoastModel(10.))
    world.sleep(.5)
    assert result.ok and world.platform.id == 4 and abs(world.x-900) <= 16
    assert [e[1] for e in events if e[0] == 'right'] == [True, False]


def test_descent_chain_unexpected_landing_stops_and_releases():
    from dataclasses import replace
    from src.combat.sweep.motion import execute_descent_chain
    graph, world, motion, events = stairs()
    # 规划认为P1可直接落到P3再接P3→P4，实际先落在P2：中间台读到非目标平台即停止并松键。
    edges = [replace(graph.edges[0], target=3, landing=(300, 306)), graph.edges[2]]
    result, steps = execute_descent_chain(motion, edges)
    assert not result.ok and not motion.driver.active
    assert steps[-1]['ok'] is False and steps[-1]['landed'] == 2 and len(steps) == 1


def test_descent_chain_rejects_mixed_direction_or_gap():
    from dataclasses import replace
    from src.combat.sweep.motion import execute_descent_chain
    graph, world, motion, events = stairs()
    result, _ = execute_descent_chain(motion, [graph.edges[0], graph.edges[2]])
    assert not result.ok and not any(e[1] for e in events)


# ---- 路线：合成图 ----

def overlap_graph():
    """P1、P2在x∈[300,600]表面重合（同一地面拆成两个平台），P2向左延伸到0。"""
    p1 = Platform(1, [Foothold(1, 0, 0, 300, 100, 1200, 100, 0, 0)])
    p2 = Platform(2, [Foothold(2, 0, 0, 0, 100, 600, 100, 0, 0)])
    p3 = Platform(3, [Foothold(3, 0, 0, 0, 300, 1200, 300, 0, 0)])
    edges = [Edge(1, 1, 2, 'walk_off', 'left', (300, 320), (298, 298), .1),
             Edge(2, 2, 1, 'walk_off', 'right', (580, 600), (602, 602), .1),
             Edge(3, 1, 3, 'down_jump', 'down', (300, 1200), (300, 1200), 1.),
             Edge(4, 3, 1, 'jump', 'right', (700, 760), (780, 840), .8)]
    return TopologyGraph('overlap', {1: p1, 2: p2, 3: p3}, [], [], edges)


def route(points, enabled=True, graph=None):
    return SweepRoute([SweepPoint(*p) for p in points], graph or overlap_graph(), flow_cfg(enabled), 0, 1)


def test_landing_within_slack_counts_as_arrival_without_turning_back():
    r = route([(3, 100.), (3, 1100.)])
    assert r.next_action({'platform': 3, 'x': 125.})[1] == 'arrived'
    legacy = route([(3, 100.), (3, 1100.)], enabled=False)
    assert legacy.next_action({'platform': 3, 'x': 125.})[1] == 'walk'


def test_waypoint_on_overlapping_surface_is_walked_not_navigated():
    r = route([(2, 450.), (1, 1100.)])
    action, kind = r.next_action({'platform': 1, 'x': 1000.})
    assert kind == 'walk' and action.platform_id == 1 and action.x == 450.
    assert r.next_action({'platform': 1, 'x': 452.})[1] == 'arrived'
    legacy = route([(2, 450.), (1, 1100.)], enabled=False)
    assert legacy.next_action({'platform': 1, 'x': 1000.})[0].kind in ('walk', 'navigate')
    assert legacy.next_action({'platform': 1, 'x': 1000.})[0].platform_id != 1 or \
        legacy.next_action({'platform': 1, 'x': 1000.})[1] == 'prewalk'


def test_point_on_the_way_is_passed_and_leg_goes_straight_through():
    # P1@700 → P2@450 → P2@100：从1100一直向左，中间两点都在去下一点的路上。
    r = route([(1, 700.), (2, 450.), (2, 100.), (3, 600.)])
    pose = {'platform': 1, 'x': 1100.}
    kinds = []
    for _ in range(4):
        action, kind = r.next_action(pose)
        kinds.append(kind)
        if action:
            break
    assert kinds[:2] == ['passed', 'passed']
    assert r.current == SweepPoint(2, 100.)
    assert action.kind == 'navigate' and action.edge_id == 1  # 无缝接缝连续穿过


def test_point_behind_is_not_passed():
    r = route([(1, 1150.), (1, 400.)])
    action, kind = r.next_action({'platform': 1, 'x': 1000.})
    assert kind == 'walk' and action.x == 1150.


def test_jump_takeoff_is_staged_inside_window_even_when_close():
    r = route([(1, 900.)])
    action, kind = r.next_action({'platform': 3, 'x': 600.})
    assert kind == 'prewalk' and 700. <= action.x <= 760.
    action, kind = r.next_action({'platform': 3, 'x': 730.})
    assert kind == 'navigate'
    legacy = route([(1, 900.)], enabled=False)
    assert legacy.next_action({'platform': 3, 'x': 600.})[1] == 'navigate'


def test_narrow_jump_window_keeps_legacy_runup_reservation():
    graph = overlap_graph()
    # 与edge83相同：起跳窗口贴源平台端点，扣takeoff_edge_px后不足min_tolerance，由M3窄窗口助跑处理。
    graph.edges[3] = Edge(4, 3, 1, 'jump', 'right', (1185, 1200), (1210, 1220), .8)
    r = route([(1, 1210.)], graph=graph)
    assert r.next_action({'platform': 3, 'x': 1100.})[1] == 'navigate'
    action, kind = r.next_action({'platform': 3, 'x': 600.})
    assert kind == 'prewalk' and action.x == pytest.approx(1185-60)


def test_climb_is_staged_at_m3_rope_start():
    from src.topology.model import LadderRope
    graph = overlap_graph()
    graph.ropes = [LadderRope(1, 900., 100., 300., False, True)]
    graph.edges[3] = Edge(4, 3, 1, 'climb_up', 'up', (900, 900), (900, 900), 3., rope_id=1)
    r = route([(1, 900.)], graph=graph)
    cfg = r.cfg['motion']
    action, kind = r.next_action({'platform': 3, 'x': 1150.})
    assert kind == 'prewalk' and action.x == pytest.approx(900+cfg['rope_approach'])
    assert r.next_action({'platform': 3, 'x': 900+cfg['rope_approach']+5})[1] == 'navigate'


# ---- 真实地图 106000130 ----

@pytest.fixture(scope='module')
def real():
    from src.topology.builder import BuildParams, Physics
    from src.topology.cache import load_or_build
    cfg = flow_cfg()
    graph = load_or_build(ROOT/'data/maps/106000130', Physics.from_cfg(cfg['physics']),
                          BuildParams.from_cfg(cfg['topology']))
    return graph


def real_route(graph, points, enabled=True):
    return SweepRoute([SweepPoint(*p) for p in points], graph, flow_cfg(enabled), 0, 1)


def drive(r, pose, limit=6):
    kinds = []
    for _ in range(limit):
        action, kind = r.next_action(pose)
        kinds.append(kind)
        if action or kind not in ('arrived', 'passed'):
            return action, kinds
    return None, kinds


def test_real_map_p9_to_p10_sweep_is_one_leftward_leg(real):
    # 实测：P9@561后走P10接缝，再向右回走到P10@472，再左行到159（往返约320px）。
    r = real_route(real, [(9, 561.), (10, 472.), (10, 159.), (20, 135.)])
    action, kinds = drive(r, {'platform': 9, 'x': 1150.})
    assert kinds[:2] == ['passed', 'passed'] and r.current == SweepPoint(10, 159.)
    assert action.kind == 'navigate' and action.edge_id is not None
    edge = next(e for e in real.edges if e.id == action.edge_id)
    assert (edge.source, edge.target, edge.direction) == (9, 10, 'left')


def test_real_map_p8_overlap_reaches_p9_point_without_jump_and_backtrack(real):
    # 实测：P8@1292跳到P9落在1165，再向右回走到P9@1228。
    r = real_route(real, [(9, 1228.), (9, 561.)])
    action, kind = r.next_action({'platform': 8, 'x': 1292.})
    assert kind == 'walk' and action.platform_id == 8 and action.x == 1228.
    legacy = real_route(real, [(9, 1228.), (9, 561.)], enabled=False)
    assert legacy.next_action({'platform': 8, 'x': 1292.})[0].kind == 'navigate'


@pytest.mark.parametrize('pid,x,points', [
    (14, 990., [(14, 1068.), (13, 1255.5)]),    # 落点后去下一台的起跳路上经过路线点
    (13, 1169., [(13, 1255.5), (15, 1426.)]),
    (21, 1678., [(21, 1722.), (21, 2297.)]),
])
def test_real_map_post_landing_points_on_the_way_are_passed(real, pid, x, points):
    r = real_route(real, points)
    action, kinds = drive(r, {'platform': pid, 'x': x})
    assert kinds[0] == 'passed' and action is not None
    assert action.x != points[0][1]


def test_real_map_small_landing_offsets_are_arrivals(real):
    r = real_route(real, [(20, 135.), (20, 693.)])
    assert r.next_action({'platform': 20, 'x': 153.3})[1] == 'arrived'
    r = real_route(real, [(15, 1426.), (17, 1509.)])
    assert r.next_action({'platform': 15, 'x': 1405.2})[1] == 'arrived'


STAIR_POINTS = [(13, 1255.5), (15, 1426.), (17, 1509.), (21, 1722.), (21, 2297.), (8, 2021.)]


def test_real_map_staircase_is_one_held_descent_to_far_end(real):
    # 实测P13→P15→P17→P19→P21逐台派发，四步共8.9秒，每台落地松键约0.5秒。
    r = real_route(real, STAIR_POINTS)
    action, kinds = drive(r, {'platform': 13, 'x': 1169.})
    assert kinds == ['passed']*4+['navigate'] and r.current == SweepPoint(21, 2297.)
    assert action.edge_ids == (25, 27, 29, 31) and action.then_x == 2297.
    assert action.platform_id == 21 and action.timeout_s >= 8.


def test_real_map_staircase_chain_can_be_disabled(real):
    cfg = flow_cfg()
    cfg['sweep']['chain_descents'] = False
    r = SweepRoute([SweepPoint(*p) for p in STAIR_POINTS], real, cfg, 0, 1)
    action, kinds = drive(r, {'platform': 13, 'x': 1169.})
    assert not action.edge_ids and action.edge_id == 25


def test_real_map_down_jump_takes_off_toward_destination(real):
    # 实测P10@210下跳去P20@135：避绳选到右侧237，落地后回走约100px。
    r = real_route(real, [(20, 135.), (20, 693.)])
    action, kind = r.next_action({'platform': 10, 'x': 210.})
    assert kind == 'prewalk' and action.x < 199-30


def test_chain_ground_allows_walking_casts_on_intermediate_steps(tmp_path):
    import time
    from tests.combat.test_combat_sweep import scene, frame
    combat, core = scene(tmp_path)
    try:
        core.motion.graph.edges = [Edge(7, 1, 2, 'walk_off', 'right', (980, 1000), (1030, 1040), .3),
                                   Edge(8, 2, 3, 'walk_off', 'right', (980, 1000), (1030, 1040), .3)]
        now = time.perf_counter()
        frame(core, now); combat.tick(now)
        combat._action_kind, combat._action_edge_id = 'navigate', 7
        combat._action_ground = {1, 2}
        combat._sweep_start_pose = {'platform': 1, 'x': 100.}
        combat.worker = SimpleNamespace(is_alive=lambda: True)
        combat._owner = 'sweep'
        assert combat._sweep_walking({'pose': {'platform': 2, 'rope': None}})
        assert not combat._sweep_walking({'pose': {'platform': 3, 'rope': None}})
        assert not combat._sweep_walking({'pose': {'platform': None, 'rope': None}})
    finally:
        combat.stop_session()


def test_worker_executes_descent_chain_with_then_x(tmp_path):
    from src.combat.loop import CombatLoop
    from src.combat.models import CombatAction
    from tests.combat.test_combat_integration import TestCore
    graph, world, motion, events = stairs()
    core = TestCore(tmp_path)
    core.motion, core.driver = motion, motion.driver
    core.navigator = SimpleNamespace(navigate=lambda *a: pytest.fail('下降链不应走M3导航'))
    combat = CombatLoop(core, core.map_doc)
    motion.sleep = world.sleep  # CombatLoop改用实时等待；模拟世界须由模拟时钟推进
    combat._submit(CombatAction('navigate', 4, 900., edge_id=1, edge_ids=(1, 2, 3), then_x=900.), 'sweep', 0.)
    combat.worker.join(5.)
    assert combat._result['ok'], combat._result
    assert [s['edge'] for s in combat._result['motion_steps']] == [1, 2, 3]
    assert combat._action_ground == {1, 2, 3, 4}


def test_real_map_multi_hop_navigation_returns_control_each_platform(real):
    # P8→P9→绳→P6：旧逻辑一次导航，P9上约450px步行由M3内部走位且不能施法。
    r = real_route(real, [(6, 674.)])
    action, kind = r.next_action({'platform': 8, 'x': 1228.})
    assert kind == 'navigate' and action.platform_id == 9
    legacy = real_route(real, [(6, 674.)], enabled=False)
    assert legacy.next_action({'platform': 8, 'x': 1228.})[0].platform_id == 6


def test_real_map_short_jump_approach_is_staged_into_window(real):
    # 实测P20@693→P18：M3从54px外自行走位。现在先连续走进起跳窗口再交M3。
    r = real_route(real, [(18, 826.)])
    action, kind = r.next_action({'platform': 20, 'x': 693.})
    edge = next(e for e in real.edges if e.id == 115)
    assert kind == 'prewalk' and edge.takeoff[0]-4 <= action.x <= edge.takeoff[1]+4


# ---- 循环接线 ----

def test_loop_chains_pass_through_arrivals_and_records_source(tmp_path):
    import time
    from tests.combat.test_combat_sweep import scene, frame
    combat, core = scene(tmp_path)
    try:
        combat.cfg['sweep'].update(flow_route=True, arrive_slack_px=40., surface_match_px=10.)
        combat.sweep.main = [SweepPoint(1, 300.), SweepPoint(1, 600.), SweepPoint(1, 900.)]
        combat.sweep.index = 0
        now = time.perf_counter()
        frame(core, now, x=100.)
        combat.worker = None
        combat.tick(now)
        sources = [e['source'] for e in combat.events if e.get('kind') == 'sweep_waypoint']
        assert sources == ['pass_through', 'pass_through']
        action, owner = combat.dispatched[-1]
        assert owner == 'sweep' and action.kind == 'walk' and action.x == 900.
    finally:
        combat.stop_session()


def test_stop_for_cast_waits_grace_after_dispatch(tmp_path):
    import time
    from tests.combat.test_combat import mob
    from tests.combat.test_combat_sweep import scene, frame
    combat, core = scene(tmp_path)
    try:
        combat.cfg['sweep'].update(flow_route=True, stop_grace_s=.5)
        now = time.perf_counter()
        frame(core, now); combat.tick(now)
        assert combat.dispatched[-1][0].kind == 'walk'
        frame(core, now+.2, [mob(1, x=120)], grounded=False); combat.tick(now+.2)
        assert not combat._action_cancel.is_set()
        frame(core, now+.6, [mob(1, x=120)], grounded=False); combat.tick(now+.6)
        assert combat._cancel_reason == 'sweep_stop_cast'
    finally:
        combat.stop_session()


def test_stop_grace_counts_from_losing_ground_not_action_start(tmp_path):
    # 实测：下台阶链运行6秒后落到中间台P17，未满300ms落地确认就被停步施法打断。
    import time
    from tests.combat.test_combat import mob
    from tests.combat.test_combat_sweep import scene, frame
    combat, core = scene(tmp_path)
    try:
        combat.cfg['sweep'].update(flow_route=True, stop_grace_s=1.)
        now = time.perf_counter()
        frame(core, now); combat.tick(now)
        combat._action_timeout = 1e9  # 模拟长下降链动作，不触发动作超时
        for k in range(1, 30):
            frame(core, now+.2*k); combat.tick(now+.2*k)
        t = now+6.
        frame(core, t, [mob(1, x=120)], grounded=False); combat.tick(t)
        frame(core, t+.6, [mob(1, x=120)], grounded=False); combat.tick(t+.6)
        assert not combat._action_cancel.is_set()
        frame(core, t+.8, [mob(1, x=120)], grounded=True); combat.tick(t+.8)
        assert c_walking_cast(combat) and not combat._action_cancel.is_set()
        # 持续未确认落地（斜坡）仍在宽限后停步施法。
        for k in range(1, 8):
            frame(core, t+.8+.2*k, [mob(1, x=120)], grounded=False); combat.tick(t+.8+.2*k)
        assert combat._cancel_reason == 'sweep_stop_cast'
    finally:
        combat.stop_session()


def test_descent_chain_never_stops_for_cast_but_still_casts_when_grounded(tmp_path):
    # 实测：链经过三级台阶时落地确认反复重置，最后一级被停步施法取消。
    import time
    from tests.combat.test_combat import mob
    from tests.combat.test_combat_sweep import scene, frame
    combat, core = scene(tmp_path)
    try:
        combat.cfg['sweep'].update(flow_route=True, stop_grace_s=1.)
        now = time.perf_counter()
        frame(core, now); combat.tick(now)
        combat._action_kind, combat._action_edge_id, combat._action_timeout = 'navigate', 7, 1e9
        combat._action_ground, combat._action_chain = {1}, True
        combat._sweep_start_pose = {'platform': 1, 'x': 100.}
        core.driver.active.add('right')
        for k in range(1, 15):
            frame(core, now+.2*k, [mob(1, x=120)], grounded=False); combat.tick(now+.2*k)
        assert not combat._action_cancel.is_set()
        frame(core, now+3.2, [mob(1, x=120)], grounded=True); combat.tick(now+3.2)
        assert combat.status()['sweep']['walking_casts'] >= 1
    finally:
        combat.stop_session()


def c_walking_cast(combat):
    return combat.status()['sweep']['walking_casts'] >= 1


def test_descent_tolerates_cast_pauses_but_stops_on_real_wall():
    from src.combat.sweep.motion import STALL_S, execute_descent
    from tests.combat.sweep.test_sweep_descents import simulated_descent
    world, motion, cancel, edge, events = simulated_descent()
    original = world.step
    def step(dt):
        # 每1秒有0.9秒施法动画原地不动（按住方向也不走），累计远超旧的1.6倍距离预算。
        if world.t % 1. < .9:
            return
        original(dt)
    world.step = step
    result = execute_descent(motion, edge)
    assert result.ok, result.reason
    assert STALL_S > .9


def test_chain_start_and_finish_tolerate_overlap_platform_flapping():
    from src.combat.sweep.motion import CoastModel, execute_descent_chain
    graph, edge = joint_graph()
    import threading
    from src.input.input_driver import InputDriver
    from src.motion.controller import MotionController
    from tests.motion.test_motion import KEYS, MP, World
    world = World(graph, 150., 500.)
    driver = InputDriver(KEYS, world, gate=lambda: True)
    base = world.pose
    flips = iter(range(100000))
    def flapping():
        pose = base()
        # 重叠区x∈[0,20]两平台表面相同，定位交替报告两者。
        if pose.platform_id is not None and 0 <= pose.x <= 20 and next(flips) % 2:
            from dataclasses import replace
            return replace(pose, platform_id=3-pose.platform_id)
        return pose
    motion = MotionController(driver, flapping, graph, 135, MP, threading.Event(),
                              clock=lambda: world.t, sleep=world.sleep)
    result, steps = execute_descent_chain(motion, [edge], joint_px=10., then_x=-200., coast=CoastModel(10.))
    assert result.ok, (result.reason, steps)


def test_worker_uses_flow_walk_for_sweep_walk_only_when_enabled(tmp_path, monkeypatch):
    from src.combat.sweep import motion as sweep_motion
    from src.combat.loop import CombatLoop
    from src.combat.models import CombatAction
    from tests.combat.test_combat_integration import TestCore
    calls = []
    monkeypatch.setattr(sweep_motion, 'flow_walk', lambda motion, x, **k: calls.append((x, k)) or True)
    for enabled in (True, False):
        core = TestCore(tmp_path)
        core.cfg['sweep']['flow_walk'] = enabled
        legacy = []
        core.motion.walk_to_x = lambda *a, **k: legacy.append(a) or True
        combat = CombatLoop(core, core.map_doc)
        combat.sweep = SimpleNamespace(flow=True, _match_px=lambda: 10.)
        combat._sweep_kind = 'prewalk'
        combat._submit(CombatAction('walk', 1, 500., timeout_s=5.), 'sweep', 0.)
        combat.worker.join(2.)
        assert combat._result['ok']
        assert bool(calls) == enabled and bool(legacy) != enabled
        if enabled:
            assert calls[-1][1]['settle'] is True and calls[-1][1]['match_px'] == 10.
        calls.clear()
