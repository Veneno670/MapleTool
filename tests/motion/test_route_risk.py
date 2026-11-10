"""规划代价加上路上的怪与窄平台风险（10-31 用户：优先走没有怪的路；P11 下跳不要贴着 P18 的边）。"""
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from src.common.config import load_config
from src.motion.navigator import Navigator
from src.motion.route_risk import RouteRisk, RouteRiskParams
from src.topology.builder import BuildParams, Physics
from src.topology.cache import load_or_build
from src.topology.planner import find_path
from tests.motion.test_navigator_penalty import FakeMotion

ROOT = Path('data/maps/200010111')
# 按测试配置的物理参数取拓扑：磁盘上的 topology.json 是缓存，实机用角色配置跑过后内容会不同
_CFG = load_config()
GRAPH = load_or_build(ROOT, Physics.from_cfg(_CFG['physics']), BuildParams.from_cfg(_CFG['topology']))
DOC = json.loads((ROOT/'map.json').read_text(encoding='utf-8'))
PARAMS = RouteRiskParams.from_cfg(_CFG['route_risk'])


def route(start, x, risk=None):
    plan = find_path(GRAPH, start, x, 18, 131.25, goal_x=-82.5,
                     penalty=None if risk is None else risk.snapshot())
    return [s.edge.target for s in plan.steps]


def test_spawn_points_and_mobs_falling_off_higher_platforms():
    risk = RouteRisk(GRAPH, DOC, PARAMS)
    assert risk.spawns[18] == 8 and risk.spawns[21] == 6 and risk.spawns[28] == 12
    assert not any(risk.spawns.get(p) for p in (11, 15, 17, 19))
    # P19 没有刷怪点，但 P18 的怪会从右端掉下来（10-31 回位时 25% 的帧看到 P19 上有怪）
    assert risk.mobs[19] == pytest.approx(8 * PARAMS.drain_share)
    presence = risk.presence()
    assert presence[18] == pytest.approx(.57, abs=.03)       # 实测 56%
    assert presence[11] == presence[15] == presence[17] == 0


@pytest.mark.parametrize('start,x', [(17, 456.), (21, 470.), (28, -88.)])
def test_mob_free_detour_beats_the_short_narrow_route(start, x):
    assert route(start, x)[-3:] == [20, 19, 18]               # 只看理想耗时：P20→P19→P18
    assert route(start, x, RouteRisk(GRAPH, DOC, PARAMS))[-3:] == [15, 11, 18]


def test_already_on_p20_still_takes_the_only_short_way():
    assert route(20, 250., RouteRisk(GRAPH, DOC, PARAMS)) == [19, 18]


def test_mobs_seen_on_the_detour_send_it_back_to_the_short_route():
    world = (GRAPH.platforms[11].x_min + 100, GRAPH.platforms[11].surface_y_at(GRAPH.platforms[11].x_min + 100))
    risk = RouteRisk(GRAPH, DOC, PARAMS, live_mobs=lambda: [{'world': world}] * 4)
    assert risk.live_counts() == {11: 4}
    assert route(17, 456., risk) == [20, 19, 18]


def test_disabled_risk_adds_nothing_and_broken_perception_is_ignored():
    off = RouteRisk(GRAPH, DOC, replace(PARAMS, enabled=False))
    assert route(17, 456., off) == [20, 19, 18]

    def broken():
        raise RuntimeError('no perception')
    assert RouteRisk(GRAPH, DOC, PARAMS, live_mobs=broken).live_counts() == {}


def test_navigator_adds_risk_and_tells_motion_the_goal():
    motion = FakeMotion([(15, False)])
    motion.platform = 17
    seen = {}

    def execute(edge):
        seen.update(edge=(edge.source, edge.target), goal=(motion.goal_platform, motion.goal_x))
        motion.platform = 15
        raise SystemExit
    motion.execute = execute
    nav = Navigator(motion)
    nav.risk = RouteRisk(GRAPH, DOC, PARAMS)
    nav.avoid_mobs = True
    with pytest.raises(SystemExit):
        nav.navigate(18, -82.5)
    assert seen == {'edge': (17, 15), 'goal': (18, -82.5)}
    assert motion.goal_platform is None and motion.goal_x is None
    # 不是定点巡逻：有风险模型也按理想耗时走 P20
    motion.platform = 17
    nav.avoid_mobs = False
    assert nav.route_risk() is None
    with pytest.raises(SystemExit):
        nav.navigate(18, -82.5)
    assert seen['edge'] == (17, 20)


def test_aim_x_picks_the_down_jump_point_without_walking_there():
    """脱困导航只到平台（定点 x 由随后单独的 walk 完成），但最后一跳下跳要知道定点 x。
    10-31 实测：没传 x，P11 下跳落在 P18 的 56，而不是定点 −82.5。"""
    motion = FakeMotion([(18, False)])
    motion.platform = 11
    walked, seen = [], {}
    motion.walk_to_x = lambda *a, **k: walked.append(a) or True
    original = motion.execute

    def execute(edge):
        seen['goal'] = (motion.goal_platform, motion.goal_x)
        return original(edge)
    motion.execute = execute
    assert Navigator(motion).navigate(18, None, -82.5).ok
    assert seen['goal'] == (18, -82.5) and walked == []


def test_recovery_timeout_follows_the_route_navigation_will_take():
    from src.combat.control.recovery import RecoveryMixin
    from src.common.config import load_config
    risk = RouteRisk(GRAPH, DOC, PARAMS)
    pose = NS(ok=True, platform_id=28, x=-88., rope_id=None)
    loop = NS(cfg=load_config(), _get_pose=lambda: pose,
              core=NS(motion=NS(graph=GRAPH, walk_speed=131.25), navigator=NS(route_risk=lambda: None)))
    plain = RecoveryMixin._route_timeout(loop, 18, -82.5)
    loop.core.navigator.route_risk = risk.snapshot
    detour = RecoveryMixin._route_timeout(loop, 18, -82.5)
    # 绕 P15/P11 的路线本身更长：时限跟着放宽，但不把风险代价也算成要等的时间
    assert plain < detour < plain + 20


# ---- 下跳点：离目标平台两端留出被击退的距离 ----

def down_jump_motion(margin):
    from tests.motion.test_running_takeoff import scene
    _, motion, _, _ = scene(20.)
    motion.graph = GRAPH
    motion.p = replace(motion.p, down_jump_land_margin_px=margin)
    return motion, next(e for e in GRAPH.edges if (e.source, e.target, e.action) == (11, 18, 'down_jump'))


def test_down_jump_keeps_away_from_the_target_edge():
    motion, edge = down_jump_motion(80)
    # 从 P15 过来人在 P11 右侧（x≈275）：原来在区间右端 109 起跳，落点离 P18 右端（130）21px
    x, lo, hi = motion._down_jump_x(edge, 275.)
    assert x == hi == GRAPH.platforms[18].x_max - 80
    assert motion._down_jump_x(edge, -20.)[0] == -20.          # 已在安全区内就原地跳


def test_down_jump_lands_on_the_goal_when_it_is_in_the_window():
    motion, edge = down_jump_motion(80)
    motion.goal_platform, motion.goal_x = 18, -82.5
    assert motion._down_jump_x(edge, 275.)[0] == -82.5


def test_zero_margin_keeps_the_old_nearest_point():
    motion, edge = down_jump_motion(0)
    assert motion._down_jump_x(edge, 275.)[0] == edge.takeoff[1] - 5
