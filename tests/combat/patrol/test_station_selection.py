"""默认站点三步法（防跌落安全区 + 单高怪黄金安全侧 + 方案1不避低级怪）与安全追怪边界测试。"""
from __future__ import annotations

import pytest

from src.combat.patrol.platform_plan import single_plan
from src.combat.patrol.single import SinglePlatformPatrol
from src.common.config import load_config
from src.topology.model import Edge, Foothold, Platform, TopologyGraph


def _platform(pid, x0, x1, y=200.0):
    return Platform(pid, [Foothold(pid, 0, 0, x0, y, x1, y, 0, 0)])


def _graph_with_cliffs(x0=0.0, x1=600.0, *, left_cliff=True, right_cliff=False):
    main = _platform(1, x0, x1, y=200.0)
    # 下方无回路低台，确保 walk_off 回台耗时 = inf（高成本悬崖）
    abyss = _platform(99, x0 - 200.0, x1 + 200.0, y=700.0)
    edges = []
    eid = 1
    if left_cliff:
        edges.append(Edge(eid, 1, 99, 'walk_off', 'left', (x0, x0 + 10.0), (x0 - 40.0, x0), 2.0))
        eid += 1
    if right_cliff:
        edges.append(Edge(eid, 1, 99, 'walk_off', 'right', (x1 - 10.0, x1), (x1, x1 + 40.0), 2.0))
    return TopologyGraph('t', {1: main, 99: abyss}, [], [], edges)


def test_single_highest_spawn_picks_cliff_safe_interior_side():
    """只有一个最高等级刷新点且靠近左悬崖时，向平台安全内侧（右墙侧）偏移 80px，而非盲目取平台中点或站向悬崖。"""
    cfg = load_config()
    g = _graph_with_cliffs(0.0, 600.0, left_cliff=True, right_cliff=False)
    # 唯一高怪在 x=150（距左悬崖仅 150px），另有一只低级怪在 x=260
    levels = {1: [(150.0, 90), (260.0, 43)]}
    plan = single_plan(g, 1, cfg, spawn_xs=[150.0, 260.0], spawn_levels=levels)
    # 150 - 80 = 70 落入左悬崖安全区 (<130) 被否决，选 150 + 80 = 230
    assert plan.point.x == pytest.approx(230.0)
    assert plan.point_source == 'spawn_avoid'
    assert plan.point.x >= 130.0  # 严守防跌落安全区


def test_single_highest_spawn_prefers_side_covering_more_spawns_when_both_safe():
    """左右两侧都在悬崖舒适安全区外（≥180px）时，优先选择能顺带覆盖更多本台其他刷新点的一侧。"""
    cfg = load_config()
    g = _graph_with_cliffs(0.0, 700.0, left_cliff=True, right_cliff=False)
    # 唯一高怪在 400，左侧有两只低级怪（260、290），右侧无怪
    # 左侧候选 320 距左悬崖 320px（远高于 180px 舒适线）且多覆盖 2 只低级怪；右侧候选 480 只覆盖 1 只
    levels = {1: [(260.0, 43), (290.0, 43), (400.0, 90)]}
    plan = single_plan(g, 1, cfg, spawn_xs=[260.0, 290.0, 400.0], spawn_levels=levels)
    assert plan.point.x == pytest.approx(320.0)


def test_plan1_keeps_midpoint_even_when_low_level_spawn_is_at_midpoint():
    """方案 1：两只最高等级怪的中点正好压在低等级刷怪点上时，不为了避开低级怪而牺牲高级怪覆盖。"""
    cfg = load_config()
    g = _graph_with_cliffs(0.0, 600.0, left_cliff=True, right_cliff=False)
    # 两只 90 级怪在 200 和 460（中点 330），一只 43 级小怪正好在 330
    levels = {1: [(200.0, 90), (330.0, 43), (460.0, 90)]}
    plan = single_plan(g, 1, cfg, spawn_xs=[200.0, 330.0, 460.0], spawn_levels=levels)
    assert plan.point.x == pytest.approx(330.0)
    assert plan.point_source == 'spawn_center'


def test_multi_highest_spawns_clamped_into_cliff_safe_zone():
    """两只最高等级怪全挤在悬崖一端时，默认站点仍被夹进防跌落安全区（≥130px）。"""
    cfg = load_config()
    g = _graph_with_cliffs(0.0, 600.0, left_cliff=True, right_cliff=False)
    levels = {1: [(40.0, 90), (120.0, 90)]}  # 中点 80 < safe_lo=130
    plan = single_plan(g, 1, cfg, spawn_xs=[40.0, 120.0], spawn_levels=levels)
    assert plan.point.x >= 130.0
    assert plan.point_source == 'spawn_avoid'


def test_safe_chase_bounds_relaxes_wall_and_protects_cliff():
    """追怪边界按左悬崖（留 110px）与右封闭墙（留 edge_margin）区分放宽，pushed_out 同步对齐。"""
    cfg = load_config()
    g = _graph_with_cliffs(3300.0, 3900.0, left_cliff=True, right_cliff=False)
    plan = single_plan(g, 1, cfg, spawn_xs=[3442.0, 3705.0])
    # 原 endpoints 按技能半宽收缩，保持向后兼容；effective_chase_bounds 按悬崖/墙端安全放宽
    assert plan.effective_chase_bounds[0] == pytest.approx(3415.0)
    assert plan.effective_chase_bounds[1] == pytest.approx(3900.0 - float(cfg['motion']['edge_margin']))

    m = SinglePlatformPatrol(plan, cfg, 0.0)
    assert m.pushed_out(3415.0) is False   # 追左端火焰猎犬到 3415 不误触发出界
    assert m.pushed_out(3395.0) is True    # 超过 3415 - 15 = 3400（距悬崖 100px > 最大击飞 89px）立刻触发防跌落回撤
    assert m.pushed_out(3870.0) is False   # 追右墙端火焰猎犬不误触发出界
