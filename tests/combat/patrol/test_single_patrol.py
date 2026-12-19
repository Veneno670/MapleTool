"""合并后的单平台模式（docs/backlog/MOB_CHASE.md §4.0、§4.6、§4.9）：路线读写、计划、状态机与战斗循环接入。

离线合成，不控制游戏。定点开 / 关只在「平台上没怪时」不同；追怪、吃花都是开关；定时巡逻已去掉。
"""
import time

import pytest

from src.combat.chase import ChasePlan, ChaseTarget
from src.combat.patrol.route import (PatrolPlatform, new_route, route_from_dict, route_to_dict, save_route, load_route)
from src.combat.patrol.platform_plan import RouteError, SinglePlan, auto_tolerance, single_plan
from src.combat.patrol.single import SinglePlatformPatrol
from src.common.config import load_config
from src.combat.sweep.route import SweepPoint
from src.perception.buffs import BuffReading
from src.topology.model import Foothold, LadderRope, Platform, TopologyGraph
from tests.combat.test_combat import mob
from tests.combat.patrol.test_patrol_route_loop import finish, frame, kinds, route_obj, scene


def flat(pid, x0, x1, y=100):
    return Platform(pid, [Foothold(pid, 0, 0, x0, y, x1, y, 0, 0)])


def graph(*platforms, ropes=()):
    return TopologyGraph('t', {p.id: p for p in platforms}, list(ropes), [], [])


def anchor_route(anchor=None, pid=2, name='定点', **kw):
    return new_route('103010000', name, 'anchor', 'sig-old', [PatrolPlatform(pid, (500., pid*100-10.))], anchor, **kw)


# ---- 路线文件 ----

def test_route_round_trip_drops_timed_patrol_fields(tmp_path):
    legacy = {'tolerance_px': 50, 'interval_s': 30, 'sweep_laps': 2, 'chase_on_platform': False, 'x': 480}
    route = anchor_route(legacy)
    data = route_to_dict(route)
    assert data['anchor'] == {'x': 480, 'tolerance_px': 50}          # 定时巡逻与旧小步追开关不再写出
    assert 'chase_on_platform' not in data                             # 旧路线追怪按开读入
    save_route(route, tmp_path)
    assert load_route('定点', tmp_path).anchor == {'x': 480, 'tolerance_px': 50}
    single = new_route('1', 's', 'single', 'x', [PatrolPlatform(1, (0., 0.))])
    assert 'anchor' not in route_to_dict(single)


def test_chase_switch_and_flower_round_trip(tmp_path):
    route = new_route('1', 's', 'single', 'x', [PatrolPlatform(1, (0., 0.))], chase_on_platform=False,
                      flower={'enabled': True, 'x': 300, 'lead_s': 12})
    save_route(route, tmp_path)
    back = load_route('s', tmp_path)
    assert back.chase_on_platform is False and back.flower == {'enabled': True, 'x': 300, 'lead_s': 12}


@pytest.mark.parametrize('kwargs,match', [
    ({'anchor': {'tolerance_px': -5}}, '正数'), ({'anchor': {'bogus': 1}}, '未知字段'),
    ({'anchor': {'x': 'a'}}, '有限'), ({'anchor': {'x': 5, 'offset_px': 3}}, '偏移'),
    ({'chase_on_platform': 'yes'}, 'true/false'), ({'flower': {'enabled': 'y'}}, 'true/false'),
    ({'flower': {'lead_s': 0}}, '正数'), ({'flower': {'x': 'a'}}, '有限')])
def test_parameters_validated(kwargs, match):
    with pytest.raises(RouteError, match=match):
        anchor_route(kwargs.pop('anchor', None), **kwargs)


def test_flower_without_point_and_multi_mode_rejected():
    with pytest.raises(RouteError, match='选择位置'):
        new_route('1', 's', 'single', 'x', [PatrolPlatform(1, (0., 0.))], flower={'enabled': True})
    with pytest.raises(RouteError, match='只用于单平台'):
        new_route('1', 'm', 'multi', 'x', [PatrolPlatform(1, (0., 0.)), PatrolPlatform(2, (0., 0.))],
                  chase_on_platform=True)
    with pytest.raises(RouteError, match='只用于'):
        route_from_dict({'version': 1, 'map_id': '1', 'name': 'a', 'patrol_mode': 'multi',
                         'topology_signature': 'x', 'anchor': {},
                         'platforms': [{'platform_id': 1, 'pick': [0, 0], 'x_range': None},
                                       {'platform_id': 2, 'pick': [0, 0], 'x_range': None}]})
    # 单平台的 anchor 是站点（11-04 起与吃花位分开）
    new_route('1', 's', 'single', 'x', [PatrolPlatform(1, (0., 0.))], anchor={'x': 300})


# ---- 计划 ----

def test_station_and_flower_point_are_separate():
    cfg = load_config()
    g = graph(flat(34, 642, 1158))
    plan = single_plan(g, 34, cfg, spawn_xs=[700, 1000])
    assert plan.point.x == 850 and plan.point_source == 'spawn_center'           # 默认站点：刷新点中点
    assert plan.flower_point is None
    assert [p.x for p in plan.endpoints] == [802., 998.] and plan.chase_bounds == (802., 998.)
    manual = single_plan(g, 34, cfg, anchor={'x': 700}, spawn_xs=[700, 1000])
    assert manual.point.x == 700 and manual.point_source == 'manual'             # 站点可以手动调
    flower = single_plan(g, 34, cfg, flower={'enabled': True, 'x': 700}, spawn_xs=[700, 1000])
    assert flower.point.x == 850 and flower.flower_point.x == 700                 # 吃花位不改站点
    assert flower.summary()['flower_x'] == 700 and flower.summary()['x'] == 850
    old = single_plan(g, 34, cfg, anchor={'x': 720}, flower={'enabled': True})
    assert old.point.x == 720 and old.flower_point.x == 720                       # 旧定点路线：定点即吃花位


def test_legacy_anchor_without_x_converts_with_offset_for_flower():
    cfg = load_config()
    g = graph(flat(9, 672, 1128))
    plan = single_plan(g, 9, cfg, anchor={'offset_px': 40}, flower={'enabled': True}, spawn_xs=[727, 1063])
    assert plan.point.x == pytest.approx(895+40) and plan.point_source == 'legacy_auto'
    assert plan.flower_point.x == pytest.approx(895+40)


def test_station_center_counts_spawns_on_merged_steps():
    from src.combat.patrol.platform_plan import MergedStep, station_center
    step = MergedStep('right', 19, 130., 220., 60.)
    spawns = {18: [-535., -40., 90.], 19: [200.], 20: [255.]}
    assert station_center((-580., 130.), spawns[18]) == -222.5
    assert station_center((-580., 130.), spawns[18], (step,), spawns) == pytest.approx((-535+200)/2)
    assert station_center((-580., 130.), [], (step,), {19: [200., 210.]}) == 130.     # 夹在选定平台内
    assert station_center((0., 100.), [50.]) == 50.                                   # 不足两个：范围中点


def test_real_map_p18_station_with_p19_merged():
    from pathlib import Path
    from src.ui.render.routes import load_bundle
    b = load_bundle(Path(__file__).resolve().parents[3]/'data/maps/200010111/map.json')
    plan = single_plan(b.graph, 18, b.cfg, spawn_xs=b.guard.spawn_xs[18], step_spawns=b.guard.spawn_xs)
    assert [s.platform_id for s in plan.merged_steps] == [19]
    # P19 没有刷新点，P20 不合并：刷新点中点 −222.5，但离刷新点 −203 只有 19.5px（11-18 长测：刷怪那波被推开的比例高 5~10 倍）
    assert plan.spawn_center_x == -222.5
    assert plan.point.x == -121.5 and plan.point_source == 'spawn_avoid'           # −203 与 −40 正中，往右 101px
    assert plan.spawn_clearance_px == pytest.approx(81.5) and plan.tolerance_px == pytest.approx(33.5)
    assert not plan.station_note


def test_station_avoids_spawn_points():
    """用户 11-18：站点离刷新点至少 65px；中间空当取正中，两端空当取离中点最近的可用点，选离中点最近的。"""
    from src.combat.patrol.platform_plan import clear_of_spawns
    assert clear_of_spawns(500., [300., 700.], 0., 1000., 65.) == (500., False)      # 本来就够远：不动
    assert clear_of_spawns(500., [300., 480., 700.], 0., 1000., 65.) == (590., True)   # 480~700 正中
    assert clear_of_spawns(500., [300., 480., 560.], 0., 1000., 65.) == (390., True)   # 右边空当太窄，选左边
    assert clear_of_spawns(100., [80., 300.], 0., 1000., 65.) == (15., True)       # 左端空当（离中点 85）比 80~300 正中（90）近
    assert clear_of_spawns(100., [80., 300.], 40., 1000., 65.) == (190., True)     # 左端不够宽：只能去中间
    assert clear_of_spawns(50., [40., 100.], 0., 160., 65.) == (50., False)          # 没有够宽的空当：不动


def test_spawn_contact_counts_new_mobs_born_next_to_player():
    """理论被撞飞：新怪第一次认出时横向离人 < 48px、同一高度才记；走进来的老怪、上层的怪不记。"""
    from types import SimpleNamespace
    from src.combat.control.route import RouteMixin
    events = []
    host = SimpleNamespace(cfg=load_config(), _single=SimpleNamespace(state='hold'), _record=events.append,
                           map_doc={'life': [{'type': 'm', 'x': -203, 'cy': -397}, {'type': 'm', 'x': -40, 'cy': -397}]})
    born = lambda i, x, y=-397., age=.1: {'track_id': i, 'mob_id': '5120001', 'world': (x, y), 'first_seen': 10.-age}
    view = {'pose': {'x': -222.5, 'feet_y': -397.}, 'mobs': [born(1, -205.), born(2, -150.), born(3, -210., age=2.),
                                                              born(4, -215., y=-277.)]}
    RouteMixin._spawn_contact_tick(host, view, 10.)
    RouteMixin._spawn_contact_tick(host, view, 10.1)          # 同一只只记一次
    assert [(e['track_id'], e['dx'], e['state']) for e in events] == [(1, 17.5, 'hold')]
    assert events[0]['spawn_x'] == -203. and events[0]['spawn_dx'] == -2.0 and events[0]['age_s'] == .1


def test_station_tolerance_and_return_trigger_keep_clear_of_spawns():
    cfg = load_config()
    g = graph(flat(1, 0, 1000))
    plan = single_plan(g, 1, cfg, spawn_xs=[200., 480., 700., 800.])
    assert plan.point.x == 590. and plan.point_source == 'spawn_avoid'
    assert plan.tolerance_px == 50.                                       # 离刷新点 110：容差 50 不用收
    tight = single_plan(g, 1, cfg, spawn_xs=[200., 500., 640., 800.])
    assert tight.point.x == 570. and tight.tolerance_px == pytest.approx(70.-48.)
    m = SinglePlatformPatrol(tight, cfg, 0.)
    assert m.return_px == pytest.approx(22.)                              # 触发线也封顶，不让人停在刷新点旁
    manual = single_plan(g, 1, cfg, anchor={'x': 505.}, spawn_xs=[200., 500., 640., 800.])
    assert manual.point.x == 505. and '只有 5px' in manual.station_note   # 手动站点不挪，只提示
    assert SinglePlatformPatrol(manual, cfg, 0.).return_px == 80.
    cfg['patrol_route']['anchor']['spawn_clear_px'] = 0                   # 关掉
    assert single_plan(g, 1, cfg, spawn_xs=[200., 500., 640., 800.]).point.x == 500.


def test_station_uses_highest_level_mob_spawns_only():
    """自动确定站点只看该平台等级最高的怪物刷新点；关闭开关或缺少等级时安全回退。"""
    from src.combat.patrol.platform_plan import MergedStep, station_center
    cfg = load_config()
    g = graph(flat(12, 870, 1470))
    all_xs = [1010., 1129., 1133., 1211., 1273.]
    levels = {12: [(1010., 90), (1129., 51), (1133., 72), (1211., 43), (1273., 90)]}
    plan = single_plan(g, 12, cfg, spawn_xs=all_xs, spawn_levels=levels)
    assert plan.point.x == pytest.approx(1141.5)
    assert plan.point_source == 'spawn_center'
    assert plan.spawn_clearance_px == pytest.approx(131.5)
    assert plan.tolerance_px == pytest.approx(50.)
    # 手动站点压在低等级刷怪点上不提示，压在最高等级刷怪点旁才提示
    manual_low = single_plan(g, 12, cfg, anchor={'x': 1130.}, spawn_xs=all_xs, spawn_levels=levels)
    assert not manual_low.station_note
    manual_high = single_plan(g, 12, cfg, anchor={'x': 1020.}, spawn_xs=all_xs, spawn_levels=levels)
    assert '只有 10px' in manual_high.station_note
    # 合并小台阶只有低级怪时不拉偏主台站点
    step = MergedStep('right', 13, 1470., 1620., 40.)
    step_levels = {12: levels[12], 13: [(1550., 43)]}
    assert station_center((870., 1470.), all_xs, (step,), {12: all_xs, 13: [1550.]},
                          platform_id=12, spawn_levels=step_levels) == pytest.approx(1141.5)
    # 缺少某个怪物等级时安全回退到全部刷新点
    unknown = {12: [(1010., 90), (1129., None), (1133., 72), (1211., 43), (1273., 90)]}
    fallback = single_plan(g, 12, cfg, spawn_xs=all_xs, spawn_levels=unknown)
    assert fallback.point.x == pytest.approx(945.) and fallback.point_source == 'spawn_avoid'
    # 关闭开关时按全部刷新点计算
    cfg['patrol_route']['anchor']['station_highest_level_only'] = False
    legacy = single_plan(g, 12, cfg, spawn_xs=all_xs, spawn_levels=levels)
    assert legacy.point.x == pytest.approx(945.) and legacy.point_source == 'spawn_avoid'


def test_real_map_211042200_p12_station_centered_between_firehounds():
    """211042200 地图：双火焰猎犬平台（P12/P15/P3/P13）在 UI 与控制台均取两只火焰猎犬中点。"""
    from pathlib import Path
    from src.combat.patrol.route import resolve_route
    from src.ui.render.routes import generate, load_bundle
    b = load_bundle(Path(__file__).resolve().parents[3] / 'data/maps/211042200/map.json')
    expected = {12: 1141.5, 15: 199.5, 3: 2685.0, 13: 3573.5}
    for pid, target_x in expected.items():
        pl = b.graph.platforms[pid]
        ui_plan = generate(b.graph, [pid], b.walk_speed, mode='single', cfg=b.cfg, guard=b.guard)
        assert ui_plan.anchor['x'] == pytest.approx(target_x)
        assert ui_plan.anchor['point_source'] == 'spawn_center'
        assert ui_plan.anchor['tolerance_px'] == pytest.approx(50.)
        rt = new_route('211042200', f'P{pid}', 'single', b.signature,
                       [PatrolPlatform(pid, ((pl.x_min + pl.x_max) / 2, pl.surface_y_at((pl.x_min + pl.x_max) / 2)))])
        resolved = resolve_route(rt, b.graph, '211042200', b.signature, b.cfg, b.guard)
        assert resolved.single.point.x == pytest.approx(target_x)
        assert resolved.single.point_source == 'spawn_center'
        assert resolved.single.tolerance_px == pytest.approx(50.)


def test_merge_steps_toggle_controls_p15_endpoints_and_round_trip(tmp_path):
    """单平台「合并相邻台阶」开关：关闭后 P15 不再并入相邻岩浆池，端点收缩到平台内侧，且路线可往返读写。"""
    from pathlib import Path
    from src.combat.patrol.platform_plan import skill_half_width
    from src.combat.patrol.route import resolve_route
    from src.ui.render.routes import generate, load_bundle
    b = load_bundle(Path(__file__).resolve().parents[3] / 'data/maps/211042200/map.json')
    pl = b.graph.platforms[15]
    pick = ((pl.x_min + pl.x_max) / 2, pl.surface_y_at((pl.x_min + pl.x_max) / 2))
    inset = max(0., skill_half_width(b.cfg) - 10.)
    pure_endpoints = [float(pl.x_min) + inset, float(pl.x_max) - inset]

    # 默认开启：会合并右侧 P19（高跳跃力下也会合并左侧 P18），端点被外推贴近边缘
    ui_on = generate(b.graph, [15], b.walk_speed, mode='single', cfg=b.cfg, guard=b.guard, merge_steps=True)
    assert 19 in [s['platform_id'] for s in ui_on.anchor['merged_steps']]
    assert ui_on.anchor['endpoints'][-1] > pure_endpoints[-1] + 100.

    # 关闭开关：不再合并，端点缩回平台内侧
    ui_off = generate(b.graph, [15], b.walk_speed, mode='single', cfg=b.cfg, guard=b.guard, merge_steps=False)
    assert ui_off.anchor['merged_steps'] == []
    assert ui_off.anchor['endpoints'] == pytest.approx(pure_endpoints)
    assert ui_off.anchor['x'] == pytest.approx(199.5)

    # 路线保存、读取、运行时解析一致
    rt = new_route('211042200', 'P15不合并', 'single', b.signature, [PatrolPlatform(15, pick)], merge_steps=False)
    save_route(rt, tmp_path)
    loaded = load_route('P15不合并', tmp_path)
    assert loaded.merge_steps is False
    resolved = resolve_route(loaded, b.graph, '211042200', b.signature, b.cfg, b.guard)
    assert resolved.single.merged_steps == ()
    assert resolved.single.platform_ids == {15}
    assert [p.x for p in resolved.single.endpoints] == pytest.approx(pure_endpoints)

    # 多平台模式或非布尔值应被拒绝
    with pytest.raises(RouteError, match='只用于单平台'):
        new_route('211042200', 'bad', 'multi', b.signature, [PatrolPlatform(15, pick), PatrolPlatform(12, (1140., -272.))],
                  merge_steps=False)
    with pytest.raises(RouteError, match='true/false'):
        new_route('211042200', 'bad2', 'single', b.signature, [PatrolPlatform(15, pick)], merge_steps='no')


def test_working_range_is_limited_to_what_the_station_can_see():
    from src.combat.patrol.platform_plan import working_range
    cfg = load_config()
    long = flat(1, 0, 6000)
    assert working_range(long, None, [3000, 3400], cfg) == (2580., 3820., True)    # 刷新点中点两侧各 620
    assert working_range(long, None, [100, 200], cfg) == (0., 1240., True)          # 贴边时不越出平台
    assert working_range(flat(1, 0, 900), None, [], cfg) == (0., 900., False)       # 不超长：整个平台
    assert working_range(long, (1000, 2000), [], cfg) == (1000., 2000., False)
    with pytest.raises(RouteError, match='超过上限'):
        working_range(long, (0, 2000), [], cfg)
    plan = single_plan(graph(long), 1, cfg, spawn_xs=[3000, 3400])
    assert plan.bounds == (2580., 3820.) and plan.range_auto and plan.point.x == 3200


def test_flower_keeps_range_within_lead_time_of_point():
    cfg = load_config()
    cfg['patrol_route']['max_range_px'] = 6000
    g = graph(flat(1, 0, 6000))
    speed = cfg['physics']['walk_speed']
    plan = single_plan(g, 1, cfg, flower={'enabled': True, 'x': 1000, 'lead_s': 15})
    assert plan.endpoints[0].x == 160.
    assert plan.endpoints[-1].x == pytest.approx(1000+15*speed)          # 远端被限制
    free = single_plan(g, 1, cfg)
    assert free.endpoints[-1].x == 5840.


def test_point_and_tolerance_validated():
    cfg = load_config()
    g = graph(flat(1, 0, 1000))
    with pytest.raises(RouteError, match='吃花位.*超出工作范围'):
        single_plan(g, 1, cfg, flower={'enabled': True, 'x': -5})
    with pytest.raises(RouteError, match='站点.*超出工作范围'):
        single_plan(g, 1, cfg, anchor={'x': 1200})
    with pytest.raises(RouteError, match='容差'):
        single_plan(g, 1, cfg, anchor={'tolerance_px': 400})
    with pytest.raises(RouteError, match='容差'):
        single_plan(g, 1, cfg, flower={'enabled': True, 'x': 300, 'tolerance_px': 400})
    plan = single_plan(g, 1, cfg, flower={'enabled': True, 'x': 300})
    assert plan.point.x == 500 and plan.flower_point.x == 300 and plan.anchor and plan.flower['lead_s'] == 15


def test_tolerance_scales_with_platform_length():
    cfg = load_config()
    walk = cfg['motion']['walk_tolerance']
    short, mid, long = (auto_tolerance(span, cfg) for span in (100, 476, 3000))
    assert short == max(2*walk, 25) and mid == 50 and long == 50          # 11-08 用户定固定 50px
    cfg['patrol_route']['anchor']['default_tolerance_px'] = None          # 不配固定值时仍按跨度自适应
    short, mid, long = (auto_tolerance(span, cfg) for span in (100, 476, 3000))
    assert short == 2*walk and mid == pytest.approx(59.5) and long == 170-30


# ---- 状态机 ----

def machine(anchor=True, chase=True, flower=None, point=500.):
    cfg = load_config()
    plan = SinglePlan(1, (0., 1000.), [SweepPoint(1, 160.), SweepPoint(1, 840.)],
                      SweepPoint(1, point) if point is not None else None, anchor, 60., False, chase, flower)
    return SinglePlatformPatrol(plan, cfg, 0.)


def chase_plan(goal, x=500.):
    return ChasePlan(goal, 1, abs(goal-x)/131., (ChaseTarget(7, goal+150, goal+150, 0.),))


def step(m, t, x=500., engaged=False, busy=False, owner=None, plan=None, flower=False, on=True):
    return m.update(t, on_platform=on, x=x, engaged=engaged, busy=busy, cancellable=busy and owner is not None,
                    owner=owner, chase_plan=plan, flower_due=flower)


def test_anchor_on_holds_and_recenters_after_idle():
    m = machine()
    step(m, .1, x=530.)
    assert m.state == 'hold'
    step(m, 1., x=600., engaged=True)
    step(m, 1.5, x=600.)
    assert m.state == 'hold'
    step(m, 2.9, x=600.)
    assert m.state == 'recenter' and m.moves


def test_return_trigger_is_wider_than_arrival_tolerance():
    """11-09 用户：离站点超过 80px 才走回去；走回去仍按站位容差（这里 60px）算到站。"""
    m = machine()
    step(m, .1, x=530.)
    assert m.state == 'hold'
    step(m, 2.6, x=570.)                     # 偏 70px：超出容差但没到触发线，原地接着打
    assert m.state == 'hold'
    step(m, 4., x=590.)                      # 偏 90px：走回去
    assert m.state == 'recenter'
    step(m, 4.5, x=555.)                     # 回到容差内就算到站
    assert m.state == 'hold'


def test_chase_off_returns_to_station_right_away_when_knocked(tmp_path=None):
    m = machine(chase=False)
    step(m, .1)
    step(m, 1., x=620., engaged=True)                 # 被撞开、框里还有怪
    assert m.state == 'recenter' and m.moves          # 追怪关：马上走回站点，路上可以打


def test_chase_from_hold_then_stop_when_mob_enters_range():
    m = machine()
    step(m, .1)
    command = step(m, 1., plan=chase_plan(750.))
    assert command == ('walk', 750., 'anchor_chase') and m.state == 'chase' and not m.moves
    # 怪进框：取消行走原地打，不必走完
    assert step(m, 1.4, x=620., engaged=True, busy=True, owner='anchor_chase') == 'cancel'
    assert m.chase_engaged == 1
    step(m, 1.6, x=620., engaged=True)
    step(m, 2.0, x=620.)
    assert m.state == 'chase'                  # 刚打完未满 idle_s
    step(m, 3.5, x=620.)
    assert m.state == 'recenter'


def test_chase_done_inside_station_tolerance_holds_without_walking_back():
    m = machine()
    step(m, .1)
    step(m, 1., plan=chase_plan(620.))
    step(m, 1.3, x=540., engaged=True, busy=True, owner='anchor_chase')
    step(m, 1.5, x=540., engaged=True)
    step(m, 3.5, x=540.)                              # 540 在站点 500 ± 60 内
    assert m.state == 'hold' and not m.moves


def test_chase_done_waits_for_imminent_wave_instead_of_walking_back():
    """11-18：追完离站点 200px（走回去约 1.5s+0.5），下一波 1s 后就刷：原地等这一波，刷完 0.8s 没怪再回。"""
    m = machine()
    m.waves.last_start, m.waves.period = 0., 7.
    step(m, .1)
    step(m, 4., plan=chase_plan(700.))
    step(m, 4.3, x=700., engaged=True, busy=True, owner='anchor_chase')
    step(m, 4.5, x=700., engaged=True)
    step(m, 6.4, x=700.)                                     # 追完：下一波 7.0，离现在 <1s
    assert m.state == 'hold' and m.events[-2]['kind'] == 'recenter_wait'
    step(m, 7.5, x=700.)
    assert m.state == 'hold'                                 # 还在等这一波刷完
    step(m, 8.4, x=700.)
    assert m.state == 'recenter'                             # 7.0+[0.60~1.35] 后没有要追的：回站点
    far = machine()
    far.waves.last_start, far.waves.period = 0., 7.
    step(far, .1)
    step(far, .5, plan=chase_plan(700.))
    step(far, .8, x=700., engaged=True, busy=True, owner='anchor_chase')
    step(far, 1., x=700., engaged=True)
    step(far, 2.9, x=700.)                                   # 离下一波 4.1s，走回去来得及：照常回
    assert far.state == 'recenter'


def test_pushed_out_of_chase_range_walks_back_even_while_fighting():
    # 11-04 长测：站着打、被怪连续撞退出追怪范围，最后掉下左边缘
    m = machine()
    step(m, .1)
    step(m, 1., x=170., engaged=True)                 # 追怪范围 160..840：左端外 10px，还不算
    assert m.state == 'hold'
    step(m, 1.2, x=120., engaged=True)                # 出界 40px > 30：框里有怪也走回站点
    assert m.state == 'recenter' and m.moves and m.events[-1]['reason'] == 'pushed_out'
    c = machine()
    step(c, .1)
    step(c, 1., plan=chase_plan(200.))
    step(c, 1.3, x=200., engaged=True, busy=True, owner='anchor_chase')
    step(c, 1.5, x=110., engaged=True)                # 追击中被撞出界
    assert c.state == 'recenter' and any(e.get('result') == 'pushed_out' for e in c.events)


def test_pushed_out_toward_merged_step_is_left_alone():
    from src.combat.patrol.platform_plan import MergedStep
    m = machine()
    m.plan.merged_steps = (MergedStep('right', 9, 1000., 1080., 60.),)
    step(m, .1)
    step(m, 1., x=900., engaged=True)                 # 右侧有合并小台阶：掉下去不算跌落，不强行走回
    assert m.state == 'hold'
    step(m, 1.2, x=100., engaged=True)                # 左侧照常
    assert m.state == 'recenter'


def test_direction_commitment_blocks_quick_reversal():
    m = machine()
    step(m, .1)
    assert step(m, 1., plan=chase_plan(750.))[0] == 'walk'
    step(m, 1.3, x=560., busy=True, owner='anchor_chase')
    assert step(m, 1.5, x=580., plan=chase_plan(300., 580.)) is None   # 承诺期内不反向
    assert m.state == 'chase'


def test_replan_only_when_mob_runs_further_after_a_while():
    m = machine()
    step(m, .1)
    step(m, 1., plan=chase_plan(650.))
    # 落点变近 / 变化不大 / 刚起步：都不重派（避免频繁松按方向键的小碎步）
    assert step(m, 1.2, x=540., busy=True, owner='anchor_chase', plan=chase_plan(820., 540.)) is None
    assert step(m, 2.2, x=600., busy=True, owner='anchor_chase', plan=chase_plan(700., 600.)) is None
    assert step(m, 2.3, x=610., busy=True, owner='anchor_chase', plan=chase_plan(800., 610.)) == 'cancel'
    assert step(m, 2.4, x=615.) == ('walk', 800., 'anchor_chase')


def test_after_engaging_waits_before_next_chase():
    m = machine()
    step(m, .1)
    step(m, 1., plan=chase_plan(750.))
    step(m, 1.4, x=620., engaged=True, busy=True, owner='anchor_chase')
    step(m, 1.5, x=620., engaged=True)
    assert step(m, 1.8, x=620., plan=chase_plan(800., 620.)) is None      # 刚停下打完：先站
    assert step(m, 3.3, x=620., plan=chase_plan(800., 620.))[0] == 'walk'


def test_chase_gives_up_after_one_respawn_round_without_hitting():
    m = machine()
    step(m, .1)
    step(m, 1., plan=chase_plan(750.))
    step(m, 5., x=700., busy=True, owner='anchor_chase')
    assert step(m, 8.2, x=740., busy=True, owner='anchor_chase') == 'cancel'   # 超过 7s 还没进框
    step(m, 8.3, x=740.)
    assert m.state == 'recenter' and m.chase_failed == 1


def test_chase_switch_off_never_chases():
    m = machine(chase=False)
    step(m, .1)
    assert step(m, 1., plan=chase_plan(750.)) is None and m.state == 'hold'


def test_flower_overrides_chase_and_returns_to_point():
    m = machine()
    step(m, .1)
    step(m, 1., plan=chase_plan(300.))
    assert step(m, 1.5, x=350., busy=True, owner='anchor_chase', flower=True) == 'cancel'
    cmd = step(m, 1.6, x=340., flower=True)
    assert cmd[0] == 'walk' and cmd[2] == 'flower' and abs(cmd[1] - 500.) <= 20.
    assert m.state == 'flower' and not m.moves
    assert step(m, 3., x=505., flower=True, plan=chase_plan(800., 505.)) is None   # 在点上等，不追
    step(m, 4., x=505., flower=False)
    assert m.state == 'hold'


def test_flower_point_apart_from_station_walks_there_then_back():
    m = machine()
    m.plan.flower_point = SweepPoint(1, 300.)
    step(m, .1)
    cmd = step(m, 1., flower=True)
    assert cmd[0] == 'walk' and cmd[2] == 'flower' and abs(cmd[1] - 300.) <= 20.  # 吃花到时去吃花位，不是站点
    assert step(m, 3., x=305., flower=True) is None and m.at_flower(305.) and not m.at_point(305.)
    step(m, 4., x=305., flower=False)                                    # 吃到：先自然滞留一小会儿，再回站点
    step(m, 6., x=305., flower=False)
    assert m.state == 'recenter' and m.moves


def arrived_at_flower(point=300.):
    m = machine()
    m.plan.flower_point = SweepPoint(1, point)
    step(m, .1)
    cmd = step(m, 1., flower=True)
    assert cmd[0] == 'walk' and cmd[2] == 'flower' and abs(cmd[1] - point) <= 20.
    assert step(m, 3., x=point+5., flower=True) is None and m.flower_arrived
    return m


def test_flower_knock_within_stay_radius_keeps_fighting():
    """11-18 用户：等花时被撞飞先打怪，不急着移动；被撞开 100px 以内还在神圣祈祷范围里，不回走。"""
    m = arrived_at_flower()
    assert step(m, 4., x=220., engaged=True, flower=True) is None          # 撞开 80px：原地打
    assert step(m, 6., x=220., flower=True) is None                         # 怪打完也不回
    assert m.flower_waiting(220.) and not m.at_flower(220.)


def test_flower_knock_beyond_radius_fights_first_then_returns():
    m = arrived_at_flower()
    assert step(m, 4., x=150., engaged=True, flower=True) is None          # 撞开 150px、框里有怪：先打
    assert step(m, 4.5, x=150., flower=True) is None                        # 刚打完不到 idle_s
    cmd = step(m, 5.9, x=150., flower=True)                                  # 打完过 idle 后回去
    assert cmd[0] == 'walk' and cmd[2] == 'flower' and abs(cmd[1] - 300.) <= 20.


def test_flower_urgent_returns_even_while_fighting():
    """快放花还在等待半径外：不管框里的怪，直接回吃花位（错过一次要等 2 分钟）。"""
    m = arrived_at_flower()
    cmd = m.update(4., on_platform=True, x=150., engaged=True, busy=False, flower_due=True,
                   flower_urgent=True)
    assert cmd[0] == 'walk' and cmd[2] == 'flower' and abs(cmd[1] - 300.) <= 20.
    # 等待半径内：快放花也不动
    assert m.update(4.2, on_platform=True, x=230., engaged=True, busy=False, flower_due=True,
                    flower_urgent=True) is None


def test_flower_arrival_resets_for_next_round():
    m = arrived_at_flower()
    step(m, 4., x=305., flower=False)                                     # 吃到：自然滞留后回站点
    step(m, 6., x=305., flower=False)
    assert m.state == 'recenter'
    cmd = step(m, 200., x=150., engaged=True, flower=True)                  # 下一轮：先去吃花位
    assert cmd[0] == 'walk' and cmd[2] == 'flower' and abs(cmd[1] - 300.) <= 20.
    assert not m.flower_arrived


def test_route_direction_ignores_flower_point_once_waiting():
    """已在吃花位等花、没在走：不再按「途中只打前方」过滤（原来偏开 10px 就不打身后撞人的怪）。"""
    from types import SimpleNamespace
    from src.combat.control.sweep import SweepMixin
    m = arrived_at_flower()
    host = SimpleNamespace(_single=m, worker=None, _owner=None, cfg=load_config(), core=None)
    assert SweepMixin._route_direction(host, {'x': 250.}) is None
    host.worker, host._owner = object(), 'flower'                           # 正在走回吃花位：仍只打前方
    assert SweepMixin._route_direction(host, {'x': 150.}) == 1
    m.flower_arrived = False                                               # 去吃花位的路上：照旧
    host.worker = None
    assert SweepMixin._route_direction(host, {'x': 150.}) == 1


def test_off_platform_abandons_chase():
    m = machine()
    step(m, .1)
    step(m, 1., plan=chase_plan(750.))
    step(m, 1.5, on=False)
    assert m.state == 'recenter'


# ---- 战斗循环接入 ----

def anchor_scene(tmp_path, anchor=None, **kw):
    route_kw = {k: kw.pop(k) for k in ('chase_on_platform', 'flower') if k in kw}
    return scene(tmp_path, route=anchor_route(anchor if anchor is not None else {'x': 500}, **route_kw), **kw)


def test_walk_stall_on_anchor_platform_pauses_instead_of_navigation_failure(tmp_path):
    """11-01 长跑：被怪推开后在定点平台上走不动，连续 3 次判导航失败进脱困，10–14s 不打怪。"""
    from src.combat.control.sweep import ANCHOR_STALL_LIMIT, ANCHOR_STALL_PAUSE_S
    loop, core = anchor_scene(tmp_path, start_x=100.)
    try:
        t = time.perf_counter()
        for k in range(ANCHOR_STALL_LIMIT):
            frame(core, t, x=100.); loop.tick(t)
            assert loop.dispatched[-1][0].kind == 'walk'
            finish(loop, False, '按住left 1.2s 不动（撞墙或卡住）')
            frame(core, t+.1, x=100.); loop.tick(t+.1)
            assert loop.recovery.state == 'idle' and 'anchor_walk_stalled' in kinds(loop)
            count = len(loop.dispatched)
            frame(core, t+.2, x=100.); loop.tick(t+.2)
            assert len(loop.dispatched) == count
            t += ANCHOR_STALL_PAUSE_S + .5
        for _ in range(loop.cfg['sweep']['max_nav_failures']):
            frame(core, t, x=100.); loop.tick(t)
            finish(loop, False, '按住left 1.2s 不动（撞墙或卡住）')
            frame(core, t+.1, x=100.); loop.tick(t+.1)
            t += ANCHOR_STALL_PAUSE_S + .5
        assert 'navigation_failed' in loop.recovery.status().clues or loop.recovery.state == 'active'
    finally:
        loop.stop_session()


def test_single_platform_sessions_route_around_mobs(tmp_path):
    loop, core = anchor_scene(tmp_path)
    assert core.navigator.avoid_mobs is True
    loop.stop_session()
    loop, core = scene(tmp_path, route=route_obj((1, 2), 'multi'))
    try:
        assert core.navigator.avoid_mobs is False                  # 多平台仍要去有怪的地方打
    finally:
        loop.stop_session()


def test_loop_holds_at_point_without_timed_patrol(tmp_path):
    loop, core = anchor_scene(tmp_path, start_x=100., chase_on_platform=False)
    try:
        info = loop.status()['sweep']['patrol_route']
        assert info['patrol_mode'] == 'anchor' and info['single']['x'] == 500.
        assert [(p.platform_id, p.x) for p in loop.sweep.main] == [(2, 500.)]
        t = time.perf_counter()
        frame(core, t, x=100.); loop.tick(t)
        action, owner = loop.dispatched[-1]
        assert owner == 'sweep' and action.kind == 'walk' and action.x == 500.
        finish(loop, True)
        for k in range(1, 60):
            frame(core, t+k, x=480.); loop.tick(t+k)
        assert len(loop.dispatched) == 1 and loop._anchor.state == 'hold'
        assert not any(k.startswith('anchor_sweep') for k in kinds(loop))
    finally:
        loop.stop_session()


def test_loop_casts_at_anchor_instead_of_recentering(tmp_path):
    loop, core = anchor_scene(tmp_path)
    try:
        t = time.perf_counter()
        frame(core, t, x=490.); loop.tick(t)
        frame(core, t+2, mobs=[mob(1, x=560., pid=2)], x=440.); loop.tick(t+2)
        assert not loop.dispatched and loop._anchor.state == 'hold'
    finally:
        loop.stop_session()


def test_loop_chase_dispatches_and_stops_when_mob_enters_range(tmp_path):
    loop, core = anchor_scene(tmp_path)
    try:
        t = time.perf_counter()
        frame(core, t, x=500.); loop.tick(t)
        frame(core, t+2, mobs=[mob(1, x=900., pid=2, in_range=False)], x=500.); loop.tick(t+2)
        action, owner = loop.dispatched[-1]
        assert owner == 'anchor_chase' and action.kind == 'walk' and 700 < action.x < 900
        assert 'chase_start' in kinds(loop)
        loop.worker = type('W', (), {'is_alive': lambda self: True})()
        frame(core, t+2.5, mobs=[mob(1, x=800., pid=2, in_range=True)], x=650.); loop.tick(t+2.5)
        assert loop._cancel_reason == 'chase_engage' and 'chase_engage' in kinds(loop)
    finally:
        loop.stop_session()


def test_loop_dying_mob_misread_as_hit_does_not_stop_chase(tmp_path):
    loop, core = anchor_scene(tmp_path)
    try:
        t = time.perf_counter()
        frame(core, t, x=500.); loop.tick(t)
        dying = dict(mob(5, x=560., pid=2, in_range=True), action='die1')
        frame(core, t+2, mobs=[dying, mob(1, x=900., pid=2, in_range=False)], x=500.); loop.tick(t+2)
        assert loop.dispatched[-1][1] == 'anchor_chase'
        loop.worker = type('W', (), {'is_alive': lambda self: True})()
        # 11-25 起「见过死亡就一直算死」挪到识别层：确认死亡后 death_hold_s 内一直发布 die1，读成受击也不复活
        # （见 test_confirmed_death_holds_then_alive_reading_is_a_new_spawn），战斗层只按本帧标签排除
        frame(core, t+2.3, mobs=[dying, mob(1, x=880., pid=2, in_range=False)], x=560.); loop.tick(t+2.3)
        assert loop._cancel_reason != 'chase_engage'
    finally:
        loop.stop_session()


def test_loop_chase_switch_off(tmp_path):
    loop, core = anchor_scene(tmp_path, chase_on_platform=False)
    try:
        t = time.perf_counter()
        frame(core, t, x=500.); loop.tick(t)
        frame(core, t+2, mobs=[mob(1, x=900., pid=2, in_range=False)], x=500.); loop.tick(t+2)
        assert not any(owner == 'anchor_chase' for _, owner in loop.dispatched)
    finally:
        loop.stop_session()


def test_loop_old_single_route_now_holds_station_and_chases(tmp_path):
    loop, core = scene(tmp_path)
    try:
        assert loop._single is not None and loop._anchor is loop._single
        assert [(p.platform_id, p.x) for p in loop.sweep.main] == [(2, 500.)]      # 刷新点 100/900 的中点
        t = time.perf_counter()
        frame(core, t, x=500., mobs=[mob(1, x=100., pid=2, in_range=False)]); loop.tick(t)
        assert loop.dispatched[-1][1] == 'anchor_chase'
    finally:
        loop.stop_session()


def test_loop_flower_waits_at_point_until_refresh(tmp_path):
    loop, core = anchor_scene(tmp_path, flower={'enabled': True}, chase_on_platform=False, start_x=300.)
    readings = iter([BuffReading(True, 10.)]*4 + [BuffReading(True, 120.)]*4)
    loop._read_buff = lambda now: next(readings, BuffReading(True, 119.))
    try:
        t = time.perf_counter()
        frame(core, t, x=300.); loop.tick(t)
        action, owner = loop.dispatched[-1]
        assert owner == 'flower' and abs(action.x - 500.) <= 20.
        assert 'flower_depart' in kinds(loop)
        finish(loop, True)
        for k in range(1, 8):
            frame(core, t+k*.5, x=500.); loop.tick(t+k*.5)
        assert 'flower_got' in kinds(loop) and loop._flower.got == 1
        assert loop._single.state == 'hold'
    finally:
        loop.stop_session()


def test_loop_fall_off_route_reports_clue_for_anchor_platform(tmp_path):
    from tests.combat.patrol.test_patrol_route_loop import fall_to_p1
    loop, core = anchor_scene(tmp_path)
    clues = []
    loop.recovery.report = lambda clue: clues.append(clue)
    try:
        t = time.perf_counter()
        end = fall_to_p1(loop, core, t, seconds=.7)
        assert 'patrol_off_route' in kinds(loop)
        assert [clue.kind for clue in clues] == ['off_route']
        assert clues[0].detail['target']['platform_id'] == 2
        finish(loop, False, 'patrol_off_route')
        frame(core, end+.1, pid=1, x=50.); loop.tick(end+.1)
        action, _ = loop.dispatched[-1]
        assert action.kind == 'navigate' and action.platform_id == 2
    finally:
        loop.stop_session()


def test_loop_anchor_on_rope_top_casts_without_chasing(tmp_path):
    from tests.combat.patrol.test_patrol_route_loop import three_platforms
    g = three_platforms()
    g.ropes.append(LadderRope(9, 500., 200., 400., False, True))
    loop, core = anchor_scene(tmp_path, {'x': 560}, graph=g, start_x=500.)
    try:
        t = time.perf_counter()
        frame(core, t, mobs=[mob(1, x=560., pid=2)], x=500.); loop.tick(t)
        assert not any(owner == 'anchor_chase' for _, owner in loop.dispatched)
    finally:
        loop.stop_session()


def test_real_map_preview_matches_runtime():
    from pathlib import Path
    from src.ui.render.routes import load_bundle, generate
    from src.combat.patrol.route import resolve_route
    root = Path(__file__).resolve().parents[3]
    b = load_bundle(root/'data/maps/200060000/map.json')
    flower = {'enabled': True, 'x': 900, 'lead_s': 15}
    r = new_route('200060000', 'test', 'single', b.signature, [PatrolPlatform(9, (900., -85.))], flower=flower)
    runtime = resolve_route(r, b.graph, '200060000', b.signature, b.cfg, b.guard)
    preview = generate(b.graph, [9], b.walk_speed, 'single', cfg=b.cfg, guard=b.guard, flower=flower)
    assert runtime.single.summary() == preview.anchor
    assert runtime.single.flower_point.x == 900.
    # 刷新点中点 895 离刷新点太近（11-18 起挪开），预览与运行时同一结果
    assert runtime.single.point_source == 'spawn_avoid' and runtime.single.spawn_clearance_px >= 65.


def test_loop_publishes_chase_zone_for_overview(tmp_path):
    from src.combat.chase import max_chase_distance
    loop, core = anchor_scene(tmp_path)
    try:
        t = time.perf_counter()
        frame(core, t, x=500.); loop.tick(t)
        (zone,) = loop.overlay_extras()
        x0, y0, w, h = zone['box_world']
        limit = max_chase_distance(loop.cfg, True)
        reach = 170-loop.cfg['combat']['attack_range_margin_px']        # 测试配置技能：雷电术左右 170
        left, right = loop._single.plan.chase_bounds
        assert x0 == pytest.approx(max(left-reach, 500-limit)) and x0+w == pytest.approx(min(right+reach, 500+limit))
        assert (y0, h) == (200-50, 100)                                 # 平台表面 ± 技能上下沿（70-20）
        assert zone['line_world'] == ((left, 200.), (right, 200.))
    finally:
        loop.stop_session()
    assert loop.overlay_extras() is None


# ---- 合并相邻小台阶（MOB_CHASE §4.10） ----

def stepped_graph(gap=0., drop=60., length=80., jump_back=True):
    """P2（0..1000, y=200）右端经 x=1000 的竖直墙接 P4（低 drop、长 length；drop<0 为更高）；gap>0 时墙与台阶之间有横向空隙。"""
    from src.topology.model import Edge
    main = Platform(2, [Foothold(21, 0, 0, 0, 200, 1000, 200, 0, 90)])
    wall = Foothold(90, 0, 0, 1000, 200, 1000, 200+drop, 21, 41)
    step = Platform(4, [Foothold(41, 0, 0, 1000+gap, 200+drop, 1000+gap+length, 200+drop, 90, 0)])
    low = Platform(1, [Foothold(11, 0, 0, 0, 100, 1000, 100, 0, 0)])
    edges = [Edge(1, 2, 4, 'walk_off', 'right', (990, 1000), (1000, 1080), 1)]
    if jump_back:
        edges.append(Edge(2, 4, 2, 'jump', 'left', (1000, 1020), (960, 1000), 1))
    return TopologyGraph('t', {1: low, 2: main, 4: step}, [], [wall], edges)


def test_merged_step_rules_11_08():
    """11-08 用户规范：单边相连、高差小于一次跳跃（高低都算）就合并；太长只并入技能够得着的一段；不看工作范围。"""
    from src.combat.patrol.platform_plan import merged_steps, skill_half_width
    cfg = load_config()
    reach = skill_half_width(cfg)
    (step,) = merged_steps(stepped_graph(), 2, cfg)
    assert step.side == 'right' and step.platform_id == 4 and step.drop_px == 60
    assert merged_steps(stepped_graph(gap=5.), 2, cfg) == []           # 有空隙：不算单边相连
    assert merged_steps(stepped_graph(drop=120.), 2, cfg) == []        # 高差超过一次跳跃
    assert merged_steps(stepped_graph(jump_back=False), 2, cfg) == []  # 更低却没有一跳回来的边
    (long,) = merged_steps(stepped_graph(length=600.), 2, cfg)         # 长平台也合并，只算够得着的一段
    assert (long.x_min, long.x_max) == (1000, 1000+reach)
    (high,) = merged_steps(stepped_graph(drop=-60., jump_back=False), 2, cfg)   # 更高的也合并
    assert high.drop_px == -60
    assert len(merged_steps(stepped_graph(), 2, cfg, x_range=(0, 900))) == 1   # 工作范围没到端点照样合并


def test_merged_step_pushes_endpoint_but_stays_on_main_platform():
    cfg = load_config()
    reach = 170-10
    plan = single_plan(stepped_graph(), 2, cfg, anchor_on=True, anchor={'x': 500})
    assert [s.platform_id for s in plan.merged_steps] == [4] and plan.platform_ids == {2, 4}
    assert plan.endpoints[-1].x == pytest.approx(1080-reach)            # 台阶外缘 −（技能单侧 − 10）
    long_step = single_plan(stepped_graph(length=600.), 2, cfg, anchor_on=True, anchor={'x': 500})
    assert long_step.endpoints[-1].x == 1000-cfg['motion']['edge_margin']   # 相邻太长：边界不超过选定平台


def test_loop_drop_to_merged_step_is_not_a_fall(tmp_path):
    loop, core = anchor_scene(tmp_path, graph=stepped_graph())
    clues = []
    loop.recovery.report = lambda clue: clues.append(clue)
    try:
        assert loop.status()['sweep']['patrol_route']['merged_platforms'] == [4]
        t = time.perf_counter()
        frame(core, t, x=500.); loop.tick(t)
        for k in range(1, 12):
            frame(core, t+k*.1, pid=4, x=1040.); loop.tick(t+k*.1)
        assert 'patrol_off_route' not in kinds(loop) and not clues        # 不进脱困，Bark 不发跌落
        assert 'merged_step_drop' in kinds(loop)
        action, owner = loop.dispatched[-1]
        # 回定点：正常导航——先走到台阶上的起跳区，再一跳回 P2
        assert owner == 'sweep' and (action.platform_id == 2 or (action.platform_id == 4 and 1000 <= action.x <= 1020))
        finish(loop, True)
        frame(core, t+2, x=990.); loop.tick(t+2)
        assert 'merged_step_return' in kinds(loop)
    finally:
        loop.stop_session()


def test_walking_back_to_station_stops_to_kill_mob_then_continues(tmp_path):
    """11-08 用户：回站点途中不清掉身边的怪容易被撞飞——按住技能停步打完，再接着走回去。"""
    loop, core = anchor_scene(tmp_path, start_x=100.)
    try:
        t = time.perf_counter()
        frame(core, t, x=100.); loop.tick(t)
        action, owner = loop.dispatched[-1]
        assert owner == 'sweep' and action.kind == 'walk' and loop._anchor.state == 'recenter'
        core.driver.active.add('right')                                    # 行走线程按着右键
        frame(core, t+.3, mobs=[mob(7, x=150., pid=2, in_range=True)], x=130.); loop.tick(t+.3)
        assert loop._cancel_reason == 'sweep_stop_cast' and 'attack' not in core.driver.active   # 先停步
        finish(loop, False, '急停')
        core.driver.active.discard('right')
        frame(core, t+.35, mobs=[mob(7, x=150., pid=2, in_range=True)], x=130.); loop.tick(t+.35)
        assert 'attack' in core.driver.active                              # 下一拍站着出手
        count = len(loop.dispatched)
        for k in range(3):
            frame(core, t+.4+.1*k, mobs=[mob(7, x=150., pid=2, in_range=True)], x=130.); loop.tick(t+.4+.1*k)
        assert len(loop.dispatched) == count and 'attack' in core.driver.active   # 框里有怪：站着打，不起步
        frame(core, t+1., x=130.); loop.tick(t+1.)                                 # 怪死了：松技能、接着走
        assert 'attack' not in core.driver.active and loop.dispatched[-1][0].kind == 'walk'
    finally:
        loop.stop_session()


def test_walking_back_to_station_ignores_mob_behind(tmp_path):
    """11-08 用户：回站点途中身后的怪不打，路线优先；手上按着技能、只剩身后的怪也松开接着走。"""
    loop, core = anchor_scene(tmp_path, start_x=100.)
    try:
        t = time.perf_counter()
        frame(core, t, x=100.); loop.tick(t)
        assert loop._anchor.state == 'recenter'                           # 站点在右边 500
        frame(core, t+.3, mobs=[mob(7, x=100., pid=2, in_range=True)], x=130.); loop.tick(t+.3)
        assert not loop._action_cancel.is_set() and 'attack' not in core.driver.active
        finish(loop, False, '急停')
        core.driver.key_down('attack'); loop.caster._held_key, loop.caster._held_skill = 'attack', loop.caster.skill_name
        frame(core, t+.5, mobs=[mob(7, x=100., pid=2, in_range=True)], x=130.); loop.tick(t+.5)
        assert 'attack' not in core.driver.active and loop.dispatched[-1][0].kind == 'walk'
    finally:
        loop.stop_session()


def test_loop_records_wave_with_leftover_mobs_and_turns_urgent(tmp_path):
    """11-09 清残怪：认出一轮刷新时记 wave 事件（刷新时平台上还活着的旧怪数）；快到下一轮时进入清残怪窗口。"""
    loop, core = anchor_scene(tmp_path)
    try:
        t = time.perf_counter()
        old = dict(mob(1, x=800., pid=2, in_range=False), first_seen=t-5.)
        frame(core, t, mobs=[old], x=500.); loop.tick(t)
        new = [dict(mob(i, x=300.+i, pid=2, in_range=False), first_seen=t+.9) for i in (2, 3)]
        frame(core, t+1., mobs=[old, *new], x=500.); loop.tick(t+1.)
        wave = [e for e in loop.events if e['kind'] == 'wave']
        assert len(wave) == 1 and wave[0]['left'] == 1 and wave[0]['left_x'] == [800]
        waves = loop._single.waves
        assert not waves.urgent(t+2., 2.) and waves.urgent(t+.9+waves.period-1., 2.)
    finally:
        loop.stop_session()


def test_loop_does_not_redispatch_walk_right_after_an_instant_failure(tmp_path):
    """11-25 19:40：被撞飞时定位没有平台，走路一步没走就失败，决策线程立刻重派，164ms 里派了 136 次。
    一步没走就失败后 WALK_RETRY_S 内不再派单平台走路。"""
    loop, core = anchor_scene(tmp_path)
    try:
        t = time.perf_counter()
        frame(core, t, x=500.); loop.tick(t)
        loop._walk_retry_at = time.perf_counter() + 10.
        before = len(loop.dispatched)
        frame(core, t+2, mobs=[mob(1, x=900., pid=2, in_range=False)], x=500.); loop.tick(t+2)
        assert len(loop.dispatched) == before
        loop._walk_retry_at = 0.
        frame(core, t+2.2, mobs=[mob(1, x=900., pid=2, in_range=False)], x=500.); loop.tick(t+2.2)
        assert loop.dispatched[-1][1] == 'anchor_chase'
    finally:
        loop.stop_session()


def test_sweep_path_also_waits_after_an_instant_walk_failure(tmp_path):
    """11-25 19:40:13：掉到合并小台阶上时由扫荡派走路，同样一步没走就失败，空转 824 次。"""
    loop, core = anchor_scene(tmp_path)
    try:
        t = time.perf_counter()
        loop._walk_retry_at = time.perf_counter() + 10.
        before = len(loop.dispatched)
        frame(core, t, x=100.); loop.tick(t)       # 离站点很远：本该派扫荡/回站点的走路
        assert len(loop.dispatched) == before
        loop._walk_retry_at = 0.
        frame(core, t+.3, x=100.); loop.tick(t+.3)
        assert len(loop.dispatched) > before
    finally:
        loop.stop_session()


def test_hurt_mob_nearby_keeps_the_station_from_recentering():
    """同层附近有残怪：不回站点；残怪没了（死了或 hurt_s 过期）才回。"""
    m = machine()
    step(m, .1, x=530.)
    step(m, 1., x=600., engaged=True)
    m.update(2.6, on_platform=True, x=600., engaged=False, busy=False, hurt_near=True)
    assert m.state == 'hold'
    assert any(e['kind'] == 'hurt_stay' for e in m.events)
    m.update(3.0, on_platform=True, x=600., engaged=False, busy=False, hurt_near=False)
    assert m.state == 'recenter'


def test_hurt_mobs_expire_and_must_be_alive_on_the_same_level(tmp_path):
    loop, core = anchor_scene(tmp_path)
    try:
        pose = {'x': 500., 'feet_y': 200.}
        alive = dict(mob(1, x=600., pid=2, in_range=False), world=(600., 200.))
        upper = dict(mob(2, x=520., pid=2, in_range=False), world=(520., 80.))
        far = dict(mob(3, x=900., pid=2, in_range=False), world=(900., 200.))
        perception = {'stale': False, 'pose': dict(pose, ok=True), 'mobs': [alive, upper, far]}
        loop._hurt = {1: 10., 2: 10., 3: 10., 4: 10.}       # 4 已不在画面里
        hurt, near = loop._hurt_mobs(perception, 11., pose)
        assert hurt == frozenset({1, 2, 3}) and near          # 1 同层 100px 内
        loop._hurt = {2: 10., 3: 10.}
        assert loop._hurt_mobs(perception, 11., pose)[1] is False   # 2 不同层、3 太远
        loop._hurt = {1: 10.}
        assert loop._hurt_mobs(perception, 14.5, pose) == (frozenset(), False) and loop._hurt == {}   # 过期
    finally:
        loop.stop_session()


def test_flower_done_with_a_hurt_mob_nearby_holds_instead_of_walking_back():
    """吃完花附近还有残怪：先站定打完，不直接走回站点（11-25 22:12：7 次吃完花丢下残怪）。"""
    m = machine()
    m.plan.flower_point = SweepPoint(1, 300.)
    step(m, .1)
    step(m, 1., flower=True)
    step(m, 3., x=305., flower=True)
    m.update(4., on_platform=True, x=305., engaged=False, busy=False, flower_due=False, hurt_near=True)
    assert m.state == 'hold'
    m.update(6., on_platform=True, x=305., engaged=False, busy=False, hurt_near=False)
    assert m.state == 'recenter'                                         # 残怪没了照常回站点


def test_idle_range_and_flower_jitter_and_multi_clear_idle_vary():
    from types import SimpleNamespace
    from src.combat.control.route import RouteMixin

    idle_waits = []
    flower_xs = []
    engage_holds = []
    for k in range(25):
        m = machine()
        m.plan.flower_point = SweepPoint(1, 300.)
        step(m, .1)
        cmd = step(m, 1., flower=True)
        flower_xs.append(cmd[1])
        m._idle_elapsed(10.0, 9.0, 'test')
        idle_waits.append(m._idle_caches['test'][1])

        mc = machine()
        step(mc, .1)
        step(mc, 1., plan=chase_plan(750.))
        before = len(mc._engage_hold_sampler.samples.get('engage', ()))
        step(mc, 1.4, x=620., engaged=True, busy=True, owner='anchor_chase')
        step(mc, 1.5, x=620., engaged=True)
        after = len(mc._engage_hold_sampler.samples.get('engage', ()))
        assert after - before == 1
        engage_holds.append(mc.hold_until - 1.5)
    assert all(0.75 <= w <= 1.85 for w in idle_waits) and len({round(w, 3) for w in idle_waits}) > 8
    assert all(280.0 <= x <= 320.0 for x in flower_xs) and len(set(flower_xs)) > 5
    assert all(0.75 <= h_s <= 1.75 for h_s in engage_holds) and len({round(h_s, 3) for h_s in engage_holds}) > 8

    # Dual-platform multi_clear_idle_s sampling
    cfg = load_config()
    h = SimpleNamespace(
        cfg=cfg,
        _custom_route={'patrol_mode': 'multi', 'platforms': [1]},
        _multi_flower=None,
        _flower=None,
        _dead_tracks={},
        _multi_clear_since=None,
        _multi_clear_sampler=None,
        _multi_clear_need_s=1.05,
        _hurt_mobs=lambda p, n, pose: (frozenset(), False),
        core=SimpleNamespace(motion=SimpleNamespace(graph=SimpleNamespace(platforms={1: Platform(1, [Foothold(1, 0, 0, 0, 200, 1000, 200, 0, 0)])}))),
        worker=None,
        _owner=None,
        _action_kind=None,
        _multi_chase_session=SimpleNamespace(
            unreachable=lambda now: frozenset(),
            near_allowed=lambda now: True,
            note=lambda reason, now: None,
        ),
    )
    needs = []
    for k in range(25):
        h._multi_clear_since = None
        RouteMixin._multi_tick(h, {'pose': {'platform': 1, 'x': 500., 'feet_y': 200., 'rope': None}, 'mobs': []}, 10.0 + k, [])
        needs.append(h._multi_clear_need_s)
    assert all(0.8 <= v <= 1.45 for v in needs) and len({round(v, 3) for v in needs}) > 8
