"""单平台定点（docs/specs/M8_ANCHOR_PATROL_SPEC.md）：路线校验、站位计算、状态机与战斗循环接入；离线合成，不控制游戏。"""
import math
import time

import pytest

from src.combat.patrol.anchor import AnchorPatrol
from src.combat.patrol.route import (AnchorPlan, PatrolPlatform, RouteError, anchor_plan, auto_tolerance,
                                     new_route, route_from_dict, route_to_dict, save_route, load_route)
from src.common.config import load_config
from src.combat.sweep.route import SweepPoint
from src.topology.model import Foothold, LadderRope, Platform, TopologyGraph
from tests.combat.test_combat import mob
from tests.combat.patrol.test_patrol_route_loop import finish, frame, kinds, scene


def flat(pid, x0, x1, y=100):
    return Platform(pid, [Foothold(pid, 0, 0, x0, y, x1, y, 0, 0)])


def graph(*platforms, ropes=()):
    return TopologyGraph('t', {p.id: p for p in platforms}, list(ropes), [], [])


def anchor_route(anchor=None, pid=2, name='定点'):
    return new_route('103010000', name, 'anchor', 'sig-old', [PatrolPlatform(pid, (500., pid*100-10.))], anchor)


# ---- 路线文件 ----


def test_anchor_never_dispatches_occlusion_recovery(tmp_path):
    """定点模式不因看不到自己而横移或停止：旧的遮挡横移恢复已整体删除（06B §9.5）。"""
    loop, core = anchor_scene(tmp_path)
    try:
        now = time.perf_counter()
        frame(core, now)
        core.snapshot['self'] = {'position': 'unusable', 'seen': False}
        for k in range(1, 60):
            frame(core, now+k)
            loop.tick(now+k)
        assert 'player_occlusion_recovery' not in kinds(loop)
        assert loop.running and not loop.stop_reason
        assert not any(owner == 'recovery' for _, owner in loop.dispatched)
    finally:
        loop.stop_session()


def test_single_patrol_occlusion_does_not_move_or_stop(tmp_path):
    """单平台巡逻同样不再为解除遮挡而横移：遮挡只影响攻击许可。"""
    loop, core = scene(tmp_path)
    try:
        now = time.perf_counter()
        frame(core, now)
        core.snapshot['self'] = {'position': 'unusable', 'seen': False}
        for k in range(1, 40):
            frame(core, now+k)
            loop.tick(now+k)
        assert 'player_occlusion_recovery' not in kinds(loop)
        assert loop.running and not loop.stop_reason
    finally:
        loop.stop_session()

def test_anchor_route_round_trip_and_old_modes_unchanged(tmp_path):
    route = anchor_route({'tolerance_px': 50, 'interval_s': 30, 'sweep_laps': 2, 'chase_on_platform': True})
    data = route_to_dict(route)
    assert data['patrol_mode'] == 'anchor' and data['anchor']['sweep_laps'] == 2
    save_route(route, tmp_path)
    assert load_route('定点', tmp_path).anchor == route.anchor
    single = new_route('1', 's', 'single', 'x', [PatrolPlatform(1, (0., 0.))])
    assert 'anchor' not in route_to_dict(single)          # 旧模式写出的文件不变


@pytest.mark.parametrize('anchor,match', [
    ({'sweep_laps': 0}, '圈数'), ({'sweep_laps': 21}, '圈数'), ({'sweep_laps': 1.5}, '圈数'),
    ({'interval_s': 0}, '大于0'), ({'interval_s': math.inf}, '有限'), ({'tolerance_px': -5}, '正数'),
    ({'chase_on_platform': 'yes'}, 'true/false'), ({'bogus': 1}, '未知字段')])
def test_anchor_parameters_validated(anchor, match):
    with pytest.raises(RouteError, match=match):
        anchor_route(anchor)


def test_anchor_mode_requires_exactly_one_platform_and_anchor_only_for_anchor_mode():
    with pytest.raises(RouteError, match='恰好选择1个'):
        new_route('1', 'a', 'anchor', 'x', [PatrolPlatform(1, (0., 0.)), PatrolPlatform(2, (0., 0.))])
    with pytest.raises(RouteError, match='只用于'):
        route_from_dict({'version': 1, 'map_id': '1', 'name': 'a', 'patrol_mode': 'single',
                         'topology_signature': 'x', 'anchor': {},
                         'platforms': [{'platform_id': 1, 'pick': [0, 0], 'x_range': None}]})


# ---- 站位与间隔 ----

def test_anchor_point_is_midpoint_of_walkable_range():
    cfg = load_config()
    g = graph(flat(34, 642, 1158))
    plan = anchor_plan(g, 34, cfg, loop_seconds=4.7)
    assert plan.point.x == pytest.approx(900.)
    assert plan.bounds == (642., 1158.)
    assert plan.interval_s == pytest.approx(10*2*196/135) and plan.interval_source == 'factor'
    assert [p.x for p in plan.sweep_points] == [802., 998.]
    assert plan.auto_x and plan.auto_tolerance and plan.sweep_laps == 1 and not plan.chase_on_platform


def test_fixed_interval_and_laps_override_factor():
    cfg = load_config()
    plan = anchor_plan(graph(flat(1, 0, 1000)), 1, cfg, overrides={'interval_s': 25, 'sweep_laps': 3},
                       loop_seconds=14.)
    assert plan.interval_s == 25. and plan.interval_source == 'fixed' and plan.sweep_laps == 3
    floor = anchor_plan(graph(flat(1, 0, 1000)), 1, cfg, overrides={'interval_s': 2}, loop_seconds=14.)
    assert floor.interval_s == cfg['patrol_route']['anchor']['min_interval_s']


@pytest.mark.parametrize('offset', [-40, 0, 40])
def test_anchor_offset_uses_safe_midpoint_and_keeps_sweep(offset, tmp_path):
    cfg = load_config()
    g = graph(flat(9, 672, 1128))
    base = anchor_plan(g, 9, cfg, inset=(0, 80))
    plan = anchor_plan(g, 9, cfg, inset=(0, 80), overrides={'offset_px': offset})
    assert plan.point.x == 900 + offset
    assert plan.sweep_points == base.sweep_points
    route = anchor_route({'offset_px': offset})
    save_route(route, tmp_path)
    assert load_route('定点', tmp_path).anchor['offset_px'] == offset


def test_anchor_offset_rejects_out_of_bounds_and_nonfinite():
    with pytest.raises(RouteError, match='超出'):
        anchor_plan(graph(flat(9, 672, 1128)), 9, load_config(), inset=(0, 80),
                    overrides={'offset_px': 300})
    for value in (math.nan, math.inf, True, '40'):
        with pytest.raises(RouteError, match='有限'):
            anchor_route({'offset_px': value})


def test_tolerance_scales_with_platform_length():
    cfg = load_config()
    walk = cfg['motion']['walk_tolerance']
    short, mid, long = (auto_tolerance(span, cfg) for span in (100, 476, 3000))
    assert short == 2*walk                     # 短平台：不低于两倍到点容差
    assert mid == pytest.approx(59.5)          # P34：约60px
    assert long == 170-30                      # 长平台：不超过技能半宽-保留距离
    assert short < mid < long


def test_anchor_avoids_rope_top_and_validates_custom_x():
    cfg = load_config()
    rope = LadderRope(7, 500., 100., 300., False, True)
    plan = anchor_plan(graph(flat(1, 0, 1000), ropes=[rope]), 1, cfg)
    assert plan.point.x == 500.
    with pytest.raises(RouteError, match='超出可走区间'):
        anchor_plan(graph(flat(1, 0, 1000)), 1, cfg, overrides={'x': -5})
    with pytest.raises(RouteError, match='容差'):
        anchor_plan(graph(flat(1, 0, 1000)), 1, cfg, overrides={'tolerance_px': 400})


def test_short_platform_never_schedules_sweep():
    cfg = load_config()
    plan = anchor_plan(graph(flat(1, 0, 150)), 1, cfg, loop_seconds=0.)
    assert [p.x for p in plan.sweep_points] == [55., 95.]
    assert math.isfinite(plan.interval_s)


# ---- 状态机 ----

def machine(interval=20., laps=1, chase=False, tolerance=60.):
    cfg = load_config()
    points = [SweepPoint(1, 20.), SweepPoint(1, 980.)]
    plan = AnchorPlan(SweepPoint(1, 500.), (20., 980.), tolerance, interval, 'fixed', 10., 14., laps,
                      chase, points, True, False)
    return AnchorPatrol(plan, cfg, 0.), points


def step(m, t, x=500., engaged=False, busy=False, on=True, chase=(), cancellable=False):
    return m.update(t, on_platform=on, x=x, engaged=engaged, busy=busy, chase=chase, cancellable=cancellable)


def test_hold_inside_tolerance_and_no_recenter_while_mobs():
    m, _ = machine()
    step(m, .1, x=530.)
    assert m.state == 'hold'                          # 容差内不再微调
    step(m, 1., x=600., engaged=True)
    step(m, 1.5, x=600.)                              # 刚打完怪，未满 idle_s
    assert m.state == 'hold'
    step(m, 2.6, x=600.)
    assert m.state == 'recenter' and m.moves
    step(m, 3., x=505.)
    assert m.state == 'hold' and not m.moves


def test_sweep_due_is_deferred_by_mobs_then_forced():
    m, points = machine(interval=10.)
    step(m, .1)
    assert step(m, 10., engaged=True) is None and m.deferrals == 1
    assert step(m, 12., engaged=True) is None and m.state == 'hold'
    assert step(m, 15.1, engaged=True) == 'sweep'     # 超过 max_defer_s 强制开始
    assert m.status(15.1)['sweep_progress'] == [0, 2]


def test_sweep_waits_for_idle_then_completes_laps_and_restarts_timer():
    m, (left, right) = machine(interval=10., laps=2)
    step(m, .1)
    assert step(m, 10.5) == 'sweep'
    for p in (left, right, left):
        m.on_arrival(p)
    assert step(m, 20.) is None and m.state == 'sweep'
    m.on_arrival(right)
    assert m.sweep_complete
    assert step(m, 21.) == 'anchor' and m.state == 'recenter' and m.sweeps == 1
    assert m.status(21.)['next_sweep_in_s'] == pytest.approx(10.)


def test_due_while_walking_cancels_walk_then_starts():
    m, _ = machine(interval=10.)
    step(m, .1)
    assert step(m, 11., busy=True, cancellable=True) == 'cancel'
    assert step(m, 11.1, busy=True) is None           # 导航等不可取消动作：等它结束
    assert step(m, 11.2) == 'sweep'


def test_pause_freezes_timer_and_off_platform_recenters():
    m, _ = machine(interval=10.)
    step(m, .1)
    m.shift(30.)
    assert step(m, 20.) is None and m.status(20.)['next_sweep_in_s'] == pytest.approx(20.)
    step(m, 21., on=False)
    assert m.state == 'recenter'


def test_chase_only_when_enabled_and_target_stays_inside_bounds():
    m, _ = machine(chase=False)
    step(m, .1)
    assert step(m, 2., chase=[900.]) is None and m.state == 'hold'
    m, _ = machine(chase=True)
    step(m, .1)
    command = step(m, 2., chase=[900.])
    assert command[0] == 'chase' and command[1] == pytest.approx(900-(170-20))
    assert m.state == 'chase'
    step(m, 2.5, busy=True)
    step(m, 3., x=751.)
    assert m.state == 'hold'
    assert step(m, 3.1, x=751., chase=[1100.])[1] == pytest.approx(950.)
    step(m, 3.5, busy=True); step(m, 4., x=951.)
    assert step(m, 4.1, x=951., chase=[1200.]) is None and m.state == 'recenter'   # 区间外打不到的不追，回定点


# ---- 战斗循环接入 ----

def anchor_scene(tmp_path, anchor=None, **kw):
    return scene(tmp_path, route=anchor_route(anchor), **kw)


def test_walk_stall_on_anchor_platform_pauses_instead_of_navigation_failure(tmp_path):
    """11-01 长跑：被怪推开后在定点平台上走不动，连续 3 次判导航失败进脱困，10–14s 不打怪。"""
    from src.combat.control.sweep import ANCHOR_STALL_LIMIT, ANCHOR_STALL_PAUSE_S
    loop, core = anchor_scene(tmp_path, start_x=100.)
    try:
        t = time.perf_counter()
        stalls = 0
        for k in range(ANCHOR_STALL_LIMIT):
            frame(core, t, x=100.); loop.tick(t)
            assert loop.dispatched[-1][0].kind == 'walk'
            finish(loop, False, '按住left 1.2s 不动（撞墙或卡住）')
            frame(core, t+.1, x=100.); loop.tick(t+.1)
            stalls += 1
            assert loop.recovery.state == 'idle'
            assert 'anchor_walk_stalled' in kinds(loop)
            count = len(loop.dispatched)
            frame(core, t+.2, x=100.); loop.tick(t+.2)
            assert len(loop.dispatched) == count          # 先站着（打怪），不马上再走
            t += ANCHOR_STALL_PAUSE_S + .5
        # 连续走不动太多次：仍交给原来的导航失败处理（max_nav_failures 次后进脱困）
        for _ in range(loop.cfg['sweep']['max_nav_failures']):
            frame(core, t, x=100.); loop.tick(t)
            finish(loop, False, '按住left 1.2s 不动（撞墙或卡住）')
            frame(core, t+.1, x=100.); loop.tick(t+.1)
            t += ANCHOR_STALL_PAUSE_S + .5
        assert 'navigation_failed' in loop.recovery.status().clues or loop.recovery.state == 'active'
    finally:
        loop.stop_session()


def test_only_anchor_sessions_route_around_mobs(tmp_path):
    """10-31 用户：选路避开有怪的平台只用于定点巡逻；单平台、多平台、全图巡逻要去有怪的地方打。"""
    loop, core = anchor_scene(tmp_path)
    assert core.navigator.avoid_mobs is True
    loop.stop_session()
    assert core.navigator.avoid_mobs is False
    loop, core = scene(tmp_path)
    try:
        assert core.navigator.avoid_mobs is False
    finally:
        loop.stop_session()


def test_loop_holds_at_midpoint_without_sweeping(tmp_path):
    loop, core = anchor_scene(tmp_path, start_x=100.)
    try:
        info = loop.status()['sweep']['patrol_route']
        assert info['patrol_mode'] == 'anchor' and info['anchor']['x'] == 500.
        assert [(p.platform_id, p.x) for p in loop.sweep.main] == [(2, 500.)]
        t = time.perf_counter()
        frame(core, t, x=100.); loop.tick(t)
        action, owner = loop.dispatched[-1]
        assert owner == 'sweep' and action.kind == 'walk' and action.x == 500.
        finish(loop, True)
        for k in range(1, 6):
            frame(core, t+k, x=480.); loop.tick(t+k)
        assert len(loop.dispatched) == 1 and loop._anchor.state == 'hold'
        assert loop.sweep.laps == 0                       # 守点不按时长补计圈数
    finally:
        loop.stop_session()


def test_loop_runs_scheduled_sweep_then_returns_to_anchor(tmp_path):
    loop, core = anchor_scene(tmp_path, {'interval_s': 12})
    try:
        t0 = time.perf_counter()
        frame(core, t0, x=500.); loop.tick(t0)
        assert not loop.dispatched
        t, x, targets = t0+12.5, 500., []
        for _ in range(8):
            frame(core, t, x=x); loop.worker = None; loop.tick(t)
            if loop.dispatched and loop.dispatched[-1] not in targets:
                action = loop.dispatched[-1]
                targets.append(action)
                x = action[0].x
            t += 1.
        xs = [a.x for a, _ in targets]
        assert xs[:3] in ([160., 840., 500.], [840., 160., 500.])
        assert 'anchor_sweep_start' in kinds(loop) and 'anchor_sweep_done' in kinds(loop)
        status = loop.status()['sweep']['patrol_route']['anchor']
        assert status['sweeps'] == 1 and status['state'] in ('recenter', 'hold')
        assert loop.sweep.laps == 1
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


def test_loop_chase_switch(tmp_path):
    loop, core = anchor_scene(tmp_path, {'chase_on_platform': True})
    try:
        t = time.perf_counter()
        frame(core, t, x=500.); loop.tick(t)
        frame(core, t+2, mobs=[mob(1, x=900., pid=2, in_range=False)], x=500.); loop.tick(t+2)
        action, owner = loop.dispatched[-1]
        assert owner == 'anchor_chase' and action.kind == 'walk' and 700 < action.x < 900
        assert 'anchor_chase' in kinds(loop)
    finally:
        loop.stop_session()


def test_loop_fall_off_route_reports_clue_for_anchor_platform(tmp_path):
    """定点掉落只提交 off_route 线索；回归动作由脱困模块负责（06B §9.6）。"""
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
        assert loop.running and not loop.stop_reason
        finish(loop, False, 'patrol_off_route')
        frame(core, end+.1, pid=1, x=50.); loop.tick(end+.1)
        action, _ = loop.dispatched[-1]
        assert action.kind == 'navigate' and action.platform_id == 2
    finally:
        loop.stop_session()


def test_loop_pause_shifts_next_sweep(tmp_path):
    loop, core = anchor_scene(tmp_path, {'interval_s': 20})
    try:
        before = loop._anchor.next_sweep_at
        loop.pause('lie_detector_pause')
        loop._paused_at -= 5.
        loop.resume()
        assert loop._anchor.next_sweep_at == pytest.approx(before+5., abs=.5)
    finally:
        loop.stop_session()


def test_hold_on_rope_top_moves_off_before_casting():
    m, _ = machine()
    step(m, .1)
    command = m.update(1., on_platform=True, x=500., engaged=True, busy=False, reposition=460.)
    assert command == ('chase', 460.) and m.state == 'chase'


def test_loop_anchor_on_rope_top_walks_off_and_casts(tmp_path):
    from src.topology.model import LadderRope
    from tests.combat.patrol.test_patrol_route_loop import three_platforms
    g = three_platforms()
    g.ropes.append(LadderRope(9, 500., 200., 400., False, True))   # P2 表面 y=200，绳顶在 x=500
    loop, core = anchor_scene(tmp_path, {'x': 560}, graph=g, start_x=500.)
    try:
        t = time.perf_counter()
        frame(core, t, mobs=[mob(1, x=560., pid=2)], x=500.); loop.tick(t)
        assert not any(owner == 'anchor_chase' for _, owner in loop.dispatched)
        assert not any(e['kind'] == 'anchor_chase' for e in loop.events)
    finally:
        loop.stop_session()


def test_anchor_short_sweep_cannot_skip_twenty_pixel_moves(tmp_path):
    loop, core = anchor_scene(tmp_path)
    try:
        points = [SweepPoint(2, 480.), SweepPoint(2, 520.)]
        loop._anchor_route(points)
        assert not loop.sweep._reached(2, 500., points[0])
        assert not loop.sweep._reached(2, 500., points[1])
        assert loop.sweep._reached(2, 480., points[0])
    finally:
        loop.stop_session()


def test_anchor_spawn_midpoint_ignores_rope_and_guard():
    cfg = load_config()
    g = graph(flat(9, 672, 1128), ropes=[LadderRope(1, 895., 100., 300., False, True)])
    plan = anchor_plan(g, 9, cfg, inset=(80, 80), spawn_xs=[727, 897, 1007, 1063])
    assert plan.point.x == 895.
    assert [p.x for p in plan.sweep_points] == [832., 968.]


def test_anchor_real_map_preview_matches_runtime():
    from pathlib import Path
    from src.ui.render.routes import load_bundle, generate
    from src.combat.patrol.route import resolve_route
    root = Path(__file__).resolve().parents[3]
    b = load_bundle(root/'data/maps/200060000/map.json')
    r = new_route('200060000', 'test', 'anchor', b.signature, [PatrolPlatform(9, (900., -85.))])
    runtime = resolve_route(r, b.graph, '200060000', b.signature, b.cfg, b.guard)
    preview = generate(b.graph, [9], b.walk_speed, 'anchor', cfg=b.cfg, guard=b.guard)
    assert runtime.anchor.summary() == preview.anchor
    assert runtime.anchor.point.x == 895.
    assert preview.actions[0].points[0][0] == 832.
    assert preview.actions[0].points[-1][0] == 968.
