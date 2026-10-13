"""防击落端点内缩：无出生点/墙端/掉下即回路线不收；按出生点远近收；上限；运行时加收有总上限。"""
import time
from types import SimpleNamespace

import pytest

from src.combat.edge_guard import GuardContext, end_cap, platform_guard, settings
from src.combat.patrol_route import plan_multi_platform, single_platform_points
from src.common.config import load_config
from src.topology.model import Edge, Foothold, Platform, TopologyGraph


def plat(pid, x0, x1, y):
    return Platform(pid, [Foothold(pid, 0, 0, x0, y, x1, y, 0, 0)])


def graph(left_off=True, right_off=True, right_target=3):
    """P1 高台 [0,1000]；左右走下去分别落到 P2（远离路线）/ P3 或 P4。P2→P1 要爬很久。"""
    platforms = {1: plat(1, 0, 1000, 100), 2: plat(2, -400, -50, 400), 3: plat(3, 1050, 1400, 400),
                 4: plat(4, 1050, 1400, 150)}
    edges = []
    if left_off:
        edges.append(Edge(1, 1, 2, 'walk_off', 'left', (0, 5), (-60, -60), .3))
    if right_off:
        edges.append(Edge(2, 1, right_target, 'walk_off', 'right', (995, 1000), (1060, 1060), .3))
    edges += [Edge(3, 2, 1, 'jump', 'right', (-60, -50), (10, 10), 8.),
              Edge(4, 3, 1, 'jump', 'left', (1050, 1060), (990, 990), 8.),
              Edge(5, 4, 1, 'jump', 'left', (1050, 1060), (990, 990), .2)]
    return TopologyGraph('t', platforms, [], [], edges)


@pytest.fixture
def cfg():
    return load_config()


def ctx(*xs):
    return GuardContext({1: list(xs)})


def test_platform_without_spawns_is_never_inset(cfg):
    g = platform_guard(graph(), 1, cfg, [1], GuardContext({}))
    assert g.left.inset == g.right.inset == 0 and g.left.reason == '无出生点'


def test_wall_side_is_not_inset(cfg):
    g = platform_guard(graph(left_off=False), 1, cfg, [1], ctx(50, 950))
    assert g.left.inset == 0 and g.left.reason == '墙/封闭端'
    assert g.right.inset == 80


def test_falling_onto_the_route_or_quick_return_is_free(cfg):
    g = platform_guard(graph(), 1, cfg, [1, 3], ctx(50, 950))
    assert g.right.inset == 0 and g.right.reason == '掉下即在路线上'
    g = platform_guard(graph(right_target=4), 1, cfg, [1], ctx(950))
    assert g.right.inset == 0 and '回路线' in g.right.reason        # P4 回 P1 0.2s+走位 ≤1.5s


def test_inset_depends_on_spawn_distance(cfg):
    g = platform_guard(graph(), 1, cfg, [1], ctx(500, 950))
    assert g.right.inset == 80 and '附近有出生点' in g.right.reason
    assert g.left.inset == 40 and '较远' in g.left.reason


def test_inset_is_capped_by_skill_reach_and_short_platform(cfg):
    g = graph()
    opts = settings(cfg)
    assert end_cap(g.platforms[1], cfg, opts) == pytest.approx(169-30)
    short = TopologyGraph('t', {1: plat(1, 0, 300, 100), 2: plat(2, -400, -50, 400)},
                          [], [], [Edge(1, 1, 2, 'walk_off', 'left', (0, 5), (-60, -60), .3),
                                   Edge(3, 2, 1, 'jump', 'right', (-60, -50), (10, 10), 8.)])
    cap = end_cap(short.platforms[1], cfg, opts)
    assert cap == pytest.approx((300-2*cfg['motion']['edge_margin']-cfg['sweep']['point_span_px'])/2)
    assert platform_guard(short, 1, cfg, [1], GuardContext({1: [10]})).left.inset == pytest.approx(cap)


def test_disabled_keeps_original_endpoints(cfg):
    cfg['patrol_route']['edge_guard'] = {'enabled': False}
    plan = plan_multi_platform(graph(), [1], cfg, guard=ctx(50, 950))
    margin = cfg['motion']['edge_margin']
    assert [p.x for p in plan.points] == [margin, 1000-margin]


def test_planner_moves_endpoints_inward_and_shortens_loop(cfg):
    margin = cfg['motion']['edge_margin']
    plain = plan_multi_platform(graph(), [1], cfg)
    guarded = plan_multi_platform(graph(), [1], cfg, guard=ctx(500, 950))
    assert [p.x for p in guarded.points] == [margin+40, 1000-margin-80]
    assert guarded.loop_seconds < plain.loop_seconds
    assert guarded.guards[1].right.inset == 80


def test_x_range_still_wins_and_inset_applies_inside_it(cfg):
    points = single_platform_points(graph(), 1, cfg, (200, 800), (40, 80))
    assert [p.x for p in points] == [240, 720]


def test_runtime_extra_is_bounded_by_cap(cfg):
    context = ctx(500, 950)
    context.runtime_extra[(1, 'right')] = 1000
    g = platform_guard(graph(), 1, cfg, [1], context)
    assert g.right.inset == pytest.approx(169-30) and '已到上限' in g.right.reason


# ---- 运行时：同一端被击落多次后本会话加收一次，总量有上限 ----

def live(tmp_path, monkeypatch):
    from tests.test_patrol_route_loop import frame, scene
    from src.combat.loop import CombatLoop
    from src.combat.patrol_route import PatrolPlatform, new_route
    monkeypatch.setattr(CombatLoop, 'edge_guard_context', lambda self: ctx(500, 950))
    g = graph()
    route = new_route('103010000', 'g', 'single', 'sig', [PatrolPlatform(1, (500., 90.))])
    loop, core = scene(tmp_path, route=route, graph=g, start_pid=1, start_x=500.)
    return loop, core, frame


def fall_from_right_end(loop, core, frame, t):
    frame(core, t, pid=1, x=960.)
    loop._patrol_watch(core.snapshot, t)
    frame(core, t+.1, pid=3, x=1100.)
    loop._patrol_watch(core.snapshot, t+.1)
    loop._patrol_watch(core.snapshot, t+.7)
    frame(core, t+1, pid=1, x=500.)
    loop._patrol_watch(core.snapshot, t+1)


def test_repeated_falls_at_one_end_add_one_bounded_inset(tmp_path, monkeypatch, cfg):
    loop, core, frame = live(tmp_path, monkeypatch)
    try:
        before = [p.x for p in loop.sweep.main]
        assert max(before) == 1000-cfg['motion']['edge_margin']-80        # 规划时已内缩 80
        t = time.perf_counter()
        fall_from_right_end(loop, core, frame, t)
        assert [p.x for p in loop.sweep.main] == before          # 第一次不加收
        fall_from_right_end(loop, core, frame, t+2)
        after = [p.x for p in loop.sweep.main]
        assert max(after) == pytest.approx(max(before)-40)        # 第二次加收 40
        assert min(after) == min(before)                           # 另一端不动
        assert loop._custom_route['edge_guard'][0]['right']['inset'] == 120
        adjust = [e for e in loop.events if e.get('kind') == 'edge_guard_adjust']
        assert len(adjust) == 1 and adjust[0]['side'] == 'right'
        for k in range(6):                                        # 继续掉也不再加收（总上限 40）
            fall_from_right_end(loop, core, frame, t+4+2*k)
        assert [p.x for p in loop.sweep.main] == after
        assert len([e for e in loop.events if e.get('kind') == 'edge_guard_adjust']) == 1
    finally:
        loop.stop_session()


def test_fall_away_from_the_ends_is_not_counted(tmp_path, monkeypatch):
    loop, core, frame = live(tmp_path, monkeypatch)
    try:
        t = time.perf_counter()
        for k in range(3):
            frame(core, t+2*k, pid=1, x=500.)
            loop._patrol_watch(core.snapshot, t+2*k)
            frame(core, t+2*k+.1, pid=3, x=1100.)
            loop._patrol_watch(core.snapshot, t+2*k+.1)
            loop._patrol_watch(core.snapshot, t+2*k+.7)
            frame(core, t+2*k+1, pid=1, x=500.)
            loop._patrol_watch(core.snapshot, t+2*k+1)
        assert loop._edge_falls == {}
    finally:
        loop.stop_session()
