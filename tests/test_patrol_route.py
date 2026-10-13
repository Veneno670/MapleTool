"""指定平台巡逻纯算法（M5_FIXED_PATROL_SPEC §3、§4.1、§4.2、§4.3）；离线，不依赖游戏或桥接。"""
import itertools
import json
import math
from dataclasses import replace
from pathlib import Path

import pytest

from src.common.config import load_config
from src.combat.sweep import SweepPoint
from src.topology.model import Edge, Foothold, LadderRope, Platform, TopologyGraph

ROOT = Path(__file__).resolve().parents[1]
BOUNDS = (-2920, -85, 1750, 2038)   # 103010000 map.json scene.world_bounds
# P50为坡面，x=-600与x=100处表面y=1386；点选取表面上方10px（规格示例[-600,1500]在地面以下）。


@pytest.fixture(scope='module')
def real():
    from src.topology.builder import BuildParams, Physics
    from src.topology.cache import load_or_build
    cfg = load_config()
    graph = load_or_build(ROOT/'data/maps/103010000', Physics.from_cfg(cfg['physics']),
                          BuildParams.from_cfg(cfg['topology']))
    return graph, cfg


def flat(pid, x0, x1, y):
    return Platform(pid, [Foothold(pid, 0, 0, x0, y, x1, y, 0, 0)])


def synthetic(*platforms, ropes=()):
    return TopologyGraph('t', {p.id: p for p in platforms}, list(ropes), [], [])


# ---- 坐标换算 ----

@pytest.mark.parametrize('scale', [1., .5, .25, 2.])
def test_world_pixel_round_trip(scale):
    from src.combat.patrol_route import pixel_to_world, world_to_pixel
    for wx, wy in ((-2920, -85), (0, 0), (1750, 2038), (-600.5, 1500.25)):
        px, py = world_to_pixel(wx, wy, BOUNDS, scale)
        assert pixel_to_world(px, py, BOUNDS, scale) == pytest.approx((wx, wy))


def test_world_pixel_matches_spec_formula():
    from src.combat.patrol_route import pixel_to_world, world_to_pixel
    assert world_to_pixel(-2920, -85, BOUNDS) == (0., 0.)
    assert pixel_to_world(4670, 2123, BOUNDS) == (1750., 2038.)
    # 显示缩放为0.5时，屏幕像素先除以倍率再换算。
    assert pixel_to_world(100, 50, BOUNDS, .5) == (-2920+200., -85+100.)


def test_invalid_scale_or_bounds_rejected():
    from src.combat.patrol_route import RouteError, pixel_to_world
    with pytest.raises(RouteError):
        pixel_to_world(0, 0, BOUNDS, 0.)
    with pytest.raises(RouteError):
        pixel_to_world(0, 0, (0, 0, -1, 10))


# ---- 点选命中 ----

def test_pick_real_platform_midpoints(real):
    from src.combat.patrol_route import pick_platform
    graph, cfg = real
    for pid in (50, 39, 27):
        p = graph.platforms[pid]
        x = (p.x_min+p.x_max)/2
        assert pick_platform(graph, x, p.surface_y_at(x)-10, cfg) == pid


def test_pick_between_two_layers_hits_lower_platform(real):
    from src.combat.patrol_route import pick_platform
    graph, cfg = real
    upper, lower = graph.platforms[1], graph.platforms[7]
    x = 1035
    uy, ly = upper.surface_y_at(x), lower.surface_y_at(x)
    assert ly-uy > 120
    assert pick_platform(graph, x, ly-40, cfg) == 7


def test_pick_empty_space_returns_none(real):
    from src.combat.patrol_route import pick_platform
    graph, cfg = real
    assert pick_platform(graph, -2900, -5000, cfg) is None
    assert pick_platform(graph, 99999, 1500, cfg) is None


def test_pick_prefers_point_above_surface():
    from src.combat.patrol_route import pick_platform
    cfg = load_config()
    # 点击在上台下方15px、下台上方20px：点在下台上方（人站的位置）的权重优先。
    graph = synthetic(flat(1, 0, 100, 100), flat(2, 0, 100, 135))
    assert pick_platform(graph, 50, 115, cfg) == 2
    # 只在点击位置略低于表面时也能命中（容差pick_above_px）。
    graph = synthetic(flat(1, 0, 100, 100))
    assert pick_platform(graph, 50, 110, cfg) == 1
    assert pick_platform(graph, 50, 125, cfg) is None
    assert pick_platform(graph, 50, 100-81, cfg) is None


def test_pick_rejects_non_finite():
    from src.combat.patrol_route import pick_platform
    graph = synthetic(flat(1, 0, 100, 100))
    assert pick_platform(graph, math.nan, 90, load_config()) is None


# ---- 单平台两端点 ----

def test_single_points_span_whole_platform_inside_edge_margin(real):
    from src.combat.patrol_route import single_platform_points
    graph, cfg = real
    p = graph.platforms[50]
    margin = cfg['motion']['edge_margin']
    points = single_platform_points(graph, 50, cfg)
    assert [q.platform_id for q in points] == [50, 50]
    assert points[0].x == pytest.approx(p.x_min+margin) and points[1].x == pytest.approx(p.x_max-margin)
    assert points[0].x < points[1].x


def test_single_points_avoid_rope_tops(real):
    from src.combat.patrol_route import single_platform_points
    graph, cfg = real
    clearance = cfg['motion']['rope_clear_px']
    tops = [r.x for r in graph.ropes if (y := graph.platforms[39].surface_y_at(r.x)) is not None
            and abs(y-r.y1) <= cfg['combat']['platform_tolerance_px']]
    for q in single_platform_points(graph, 39, cfg):
        assert all(abs(q.x-t) >= clearance for t in tops)
    # 合成：端点正好落在绳顶上时移开。
    graph = synthetic(flat(1, 0, 1000, 100), ropes=[LadderRope(1, 25., 100., 300., False, True)])
    left = single_platform_points(graph, 1, cfg)[0]
    assert abs(left.x-25.) >= clearance and 20 <= left.x


def test_short_platform_becomes_holding_point():
    from src.combat.patrol_route import single_platform_points
    cfg = load_config()
    graph = synthetic(flat(1, 0, 150, 100))
    points = single_platform_points(graph, 1, cfg)
    assert points == [SweepPoint(1, 75.)]


def test_x_range_limits_patrol_segment():
    from src.combat.patrol_route import single_platform_points
    cfg = load_config()
    graph = synthetic(flat(1, 0, 2000, 100))
    points = single_platform_points(graph, 1, cfg, x_range=(500., 1200.))
    assert [q.x for q in points] == [500., 1200.]
    # 超出平台的范围被钳到边距内。
    points = single_platform_points(graph, 1, cfg, x_range=(-500., 300.))
    assert points[0].x == 20.


@pytest.mark.parametrize('x_range', [(1500., 1600.), (900., 400.)])
def test_too_narrow_or_inverted_range_is_error(x_range):
    from src.combat.patrol_route import RouteError, single_platform_points
    cfg = load_config()
    graph = synthetic(flat(1, 0, 1000, 100))
    with pytest.raises(RouteError):
        single_platform_points(graph, 1, cfg, x_range=x_range)


def test_platform_narrower_than_margins_is_error():
    from src.combat.patrol_route import RouteError, single_platform_points
    graph = synthetic(flat(1, 0, 30, 100))
    with pytest.raises(RouteError, match='太窄'):
        single_platform_points(graph, 1, load_config())


def test_unknown_platform_is_error():
    from src.combat.patrol_route import RouteError, single_platform_points
    with pytest.raises(RouteError):
        single_platform_points(synthetic(flat(1, 0, 1000, 100)), 9, load_config())


# ---- 路线文件 ----

def make_route(**overrides):
    from src.combat.patrol_route import PatrolPlatform, new_route
    route = new_route('103010000', 'P50固定平台', 'single', 'sig-1',
                      [PatrolPlatform(50, (-600., 1376.))])
    return replace(route, **overrides)


def test_route_file_round_trip(tmp_path):
    from src.combat.patrol_route import load_route, save_route
    route = make_route()
    path = save_route(route, tmp_path)
    assert path == tmp_path/'P50固定平台.json'
    payload = json.loads(path.read_text(encoding='utf-8'))
    assert payload['version'] == 1 and payload['patrol_mode'] == 'single'
    assert payload['platforms'] == [{'platform_id': 50, 'pick': [-600., 1376.], 'x_range': None}]
    assert load_route(path) == route
    assert load_route('P50固定平台', tmp_path) == route


def test_route_save_is_atomic_and_overwrites(tmp_path):
    from src.combat.patrol_route import PatrolPlatform, load_route, save_route
    save_route(make_route(), tmp_path)
    changed = make_route(platforms=(PatrolPlatform(50, (-600., 1376.), (-1000., 0.)),))
    save_route(changed, tmp_path)
    assert load_route('P50固定平台', tmp_path).platforms[0].x_range == (-1000., 0.)
    assert [p.name for p in tmp_path.iterdir()] == ['P50固定平台.json']


@pytest.mark.parametrize('name', ['', '  ', '../x', 'a/b', 'a\\b', 'c:d', 'x?', '.', '..'])
def test_route_name_must_be_safe_file_name(name, tmp_path):
    from src.combat.patrol_route import RouteError, save_route
    with pytest.raises(RouteError):
        save_route(make_route(name=name), tmp_path)


@pytest.mark.parametrize('mutate', [
    lambda d: d.update(version=2),
    lambda d: d.update(patrol_mode='full'),
    lambda d: d.update(platforms=[]),
    lambda d: d['platforms'][0].update(pick=[1, 'x']),
    lambda d: d['platforms'][0].update(pick=[math.inf, 1]),
    lambda d: d['platforms'][0].update(x_range=[5, 1]),
    lambda d: d['platforms'][0].update(platform_id='50'),
    lambda d: d.pop('map_id'),
])
def test_malformed_route_file_rejected(mutate, tmp_path):
    from src.combat.patrol_route import RouteError, load_route, route_to_dict
    data = route_to_dict(make_route())
    mutate(data)
    path = tmp_path/'bad.json'
    path.write_text(json.dumps(data), encoding='utf-8')
    with pytest.raises(RouteError):
        load_route(path)


def test_m7_editor_draft_is_accepted_and_remapped_by_pick(real, tmp_path):
    # M7编辑器草稿：无created_at、带editor_source/preview附加字段、签名为M7自己的拓扑哈希，
    # 点选y取平台表面高度。控制台按点选重新定位，不依赖M7签名。
    from src.combat.patrol_route import load_route, resolve_route
    draft = {'version': 1, 'map_id': '103010000', 'name': '演示路线single', 'patrol_mode': 'single',
             'topology_signature': '81e92b9b578f8e6e9472cbf2b67d31025d11281305958c79edc5278dfda33b25',
             'platforms': [{'platform_id': 50, 'pick': [-585.0, 1386.0], 'x_range': None}],
             'editor_source': {'version': 1, 'render_path': None}, 'preview': {'seconds': 67.1}}
    path = tmp_path/'8bacf462.json'
    path.write_text(json.dumps(draft, ensure_ascii=False), encoding='utf-8')
    route = load_route(path)
    assert route.created_at == '' and route.name == '演示路线single'
    graph, cfg = real
    resolved = resolve_route(route, graph, '103010000', 'console-signature', cfg)
    assert resolved.platform_ids == [50] and resolved.remapped is True


def test_corrupt_or_missing_route_file_rejected(tmp_path):
    from src.combat.patrol_route import RouteError, load_route
    (tmp_path/'bad.json').write_text('{', encoding='utf-8')
    with pytest.raises(RouteError):
        load_route(tmp_path/'bad.json')
    with pytest.raises(RouteError):
        load_route('不存在', tmp_path)


# ---- 加载校验与重新定位 ----

def resolve(route, real, signature='sig-1', map_id='103010000'):
    from src.combat.patrol_route import resolve_route
    graph, cfg = real
    return resolve_route(route, graph, map_id, signature, cfg)


def test_resolve_matching_signature_keeps_platform(real):
    resolved = resolve(make_route(), real)
    assert resolved.platform_ids == [50] and resolved.remapped is False
    assert [q.platform_id for q in resolved.points] == [50, 50]


def test_signature_change_remaps_by_pick(real):
    from src.combat.patrol_route import PatrolPlatform
    route = make_route(platforms=(PatrolPlatform(999, (-600., 1376.)),))
    resolved = resolve(route, real, signature='sig-new')
    assert resolved.platform_ids == [50] and resolved.remapped is True


def test_signature_change_with_unresolvable_pick_rejected(real):
    from src.combat.patrol_route import PatrolPlatform, RouteError
    route = make_route(platforms=(PatrolPlatform(50, (99999., -99999.)),))
    with pytest.raises(RouteError, match='重新定位'):
        resolve(route, real, signature='sig-new')


def test_missing_platform_with_same_signature_rejected(real):
    from src.combat.patrol_route import PatrolPlatform, RouteError
    with pytest.raises(RouteError):
        resolve(make_route(platforms=(PatrolPlatform(999, (-600., 1376.)),)), real)


def test_map_id_mismatch_rejected(real):
    from src.combat.patrol_route import RouteError
    with pytest.raises(RouteError, match='地图'):
        resolve(make_route(), real, map_id='106000130')


def test_mode_platform_count_and_duplicates_rejected(real):
    from src.combat.patrol_route import PatrolPlatform, RouteError
    two = (PatrolPlatform(50, (-600., 1376.)), PatrolPlatform(39, (-1700., 1290.)))
    with pytest.raises(RouteError):
        resolve(make_route(platforms=two), real)                       # single 只能1个
    with pytest.raises(RouteError):
        resolve(make_route(patrol_mode='multi', platforms=two[:1]), real)  # multi 至少2个
    dup = (PatrolPlatform(50, (-600., 1376.)), PatrolPlatform(50, (100., 1376.)))
    with pytest.raises(RouteError, match='重复'):
        resolve(make_route(patrol_mode='multi', platforms=dup), real)


def test_remap_creating_duplicate_is_rejected(real):
    from src.combat.patrol_route import PatrolPlatform, RouteError
    # 重新定位后两次点选落在同一平台（例如平台被合并）也必须拒绝。
    picks = (PatrolPlatform(1, (-600., 1376.)), PatrolPlatform(2, (100., 1376.)))
    with pytest.raises(RouteError, match='重复'):
        resolve(make_route(patrol_mode='multi', platforms=picks), real, signature='sig-new')


def test_multi_resolution_keeps_click_order(real):
    from src.combat.patrol_route import PatrolPlatform
    graph, cfg = real
    p39 = graph.platforms[39]
    x39 = (p39.x_min+p39.x_max)/2
    picks = (PatrolPlatform(39, (x39, p39.surface_y_at(x39)-5)), PatrolPlatform(50, (-600., 1376.)))
    resolved = resolve(make_route(patrol_mode='multi', platforms=picks), real)
    assert resolved.platform_ids == [39, 50]


def test_topology_signature_helper_matches_cache(real):
    from src.combat.patrol_route import topology_signature
    cache = json.loads((ROOT/'data/maps/103010000/topology.json').read_text(encoding='utf-8'))
    assert topology_signature(ROOT/'data/maps/103010000', load_config()) == cache['signature']


def test_config_section_present():
    cfg = load_config()['patrol_route']
    assert cfg['pick_above_px'] == 20 and cfg['pick_below_px'] == 80
    assert cfg['routes_dir'] == 'patrol_routes' and cfg['optimize_max_exact'] == 8
    assert cfg['off_route_confirm_s'] == .5 and cfg['rejoin_nearest'] is True


# ---- 多平台环线：方向DP与可达性（规格§4.3） ----

def ring(n=3, down_only=()):
    """n个平台各宽一单位并连成环；down_only里的(source,target)只有单向下降边。"""
    platforms = {i: Platform(i, [Foothold(i, 0, 0, 0, i*1000, 1000, i*1000, 0, 0)]) for i in range(1, n+1)}
    edges = []
    for i in range(1, n+1):
        j = i % n + 1
        if (i, j) not in down_only:
            edges.append(Edge(10*i, i, j, 'jump', 'right', (0, 1000), (0, 1000), 1.))
        if (j, i) not in down_only:
            edges.append(Edge(10*i+1, j, i, 'jump', 'left', (0, 1000), (0, 1000), 1.))
    return TopologyGraph('t', platforms, [], [], edges)


def brute_force(dirs, cost):
    """枚举2^n种进入方向，取环线总耗时最小者（与DP对照的标准答案，允许段不可达）。"""
    best = (math.inf, None)
    for combo in itertools.product((0, 1), repeat=len(dirs)):
        total = 0.
        for k, (i, o) in enumerate(zip(dirs, combo)):
            j = (k+1) % len(dirs)
            total += cost(i[o][-1], dirs[j][combo[j]][0])
        if total < best[0]:
            best = (total, combo)
    return best


def test_multi_plan_visits_platforms_in_selected_order():
    from src.combat.patrol_route import plan_multi_platform
    cfg = load_config()
    plan = plan_multi_platform(ring(3), [1, 2, 3], cfg)
    assert plan.errors == []
    assert [(p.platform_id) for p in plan.points] == [1, 1, 2, 2, 3, 3]
    assert len(plan.legs) == 3                       # A→B、B→C、C→A
    assert [leg.to_platform for leg in plan.legs] == [2, 3, 1]
    assert plan.loop_seconds > 0


def test_multi_plan_single_platform_degenerates_to_single():
    from src.combat.patrol_route import plan_multi_platform, single_platform_points
    cfg = load_config()
    graph = ring(3)
    plan = plan_multi_platform(graph, [2], cfg)
    assert plan.points == single_platform_points(graph, 2, cfg)
    assert plan.errors == []


def test_multi_plan_direction_dp_matches_brute_force():
    from src.combat.patrol_route import plan_multi_platform
    cfg = load_config()
    graph = ring(4)
    for pids in ([1, 2, 3, 4], [2, 4, 1], [3, 1, 2]):
        plan = plan_multi_platform(graph, pids, cfg)
        assert plan.errors == []
        ends = [tuple(sorted((p.x for p in plan.points if p.platform_id == pid)))
                for pid in pids]
        dirs = [((SweepPoint(pid, e[0]), SweepPoint(pid, e[1])),
                 (SweepPoint(pid, e[1]), SweepPoint(pid, e[0])))
                for pid, e in zip(pids, ends)]
        # 环线总耗时等于各段规划耗时之和，且不劣于任何暴力方向组合。
        total = sum(leg.seconds for leg in plan.legs)
        assert total == pytest.approx(plan.loop_seconds - plan.walk_seconds)
        assert total <= brute_force(dirs, lambda a, b: leg_cost(graph, cfg, a, b))[0] + 1e-6


def leg_cost(graph, cfg, a, b):
    from src.topology.planner import find_path
    plan = find_path(graph, a.platform_id, a.x, b.platform_id, cfg['physics']['walk_speed'], goal_x=b.x)
    return math.inf if plan is None else plan.total_time


def test_multi_plan_reports_unreachable_leg_and_refuses():
    from src.combat.patrol_route import plan_multi_platform
    cfg = load_config()
    # P3没有出边（只能被到达）→ 环线在 P3→P1 断开，必须拒绝并指出该段。
    graph = ring(3, down_only={(3, 1), (3, 2)})
    plan = plan_multi_platform(graph, [1, 2, 3], cfg)
    assert plan.points == []
    assert plan.errors and 'P3' in plan.errors[0] and 'P1' in plan.errors[0]


def test_multi_plan_records_missing_platform():
    from src.combat.patrol_route import plan_multi_platform
    cfg = load_config()
    plan = plan_multi_platform(ring(3), [1, 9], cfg)
    assert plan.points == [] and any('P9' in e for e in plan.errors)


