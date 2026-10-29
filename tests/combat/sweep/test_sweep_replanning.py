"""失败改道后的预算必须对应实际路径；只读真实地图，不控制游戏。"""
from pathlib import Path

import pytest

from src.common.config import load_config
from src.combat.costs import CostModel
from src.combat.sweep.route import SweepPoint, SweepRoute
from src.topology.builder import Physics, BuildParams
from src.topology.cache import load_or_build


def real_route(online=False):
    cfg = load_config()
    cfg['sweep']['replan_with_penalties'] = True
    # 单独验证导航预算，不让源平台长接近段提前返回prewalk。
    cfg['sweep']['prewalk_min_px'] = 10000.
    # 预算对照沿用旧逐点路线；连贯行走的M3预置走位另见下方及test_sweep_flow。
    cfg['sweep']['flow_route'] = False
    graph = load_or_build(Path('data/maps/106000130'),
                         Physics.from_cfg(cfg['physics']), BuildParams.from_cfg(cfg['topology']))
    route = SweepRoute([SweepPoint(18, 826.)], graph, cfg, 0., 1)
    route.navigation_penalties = {115: 30.}
    if online:
        route.costs = CostModel(graph, cfg)
    return route


@pytest.mark.parametrize('online', [False, True])
def test_retry_budget_covers_selected_rope_detour(online):
    route = real_route(online)
    pose = {'platform': 20, 'x': 626.7}
    plan = route._plan(20, 626.7, route.current)
    assert plan.steps[0].edge.id == 117
    action, kind = route.next_action(pose)
    assert kind == 'navigate'
    # 真实绕路仅爬绳首段已需9.216秒，旧直达预算仅8.439秒。
    assert action.timeout_s > 25.
    assert route.index == route.arrivals == 0


def test_retry_prewalk_aligns_with_detour_not_failed_jump():
    route = real_route()
    route.cfg['sweep']['prewalk_min_px'] = 200.
    action, kind = route.next_action({'platform': 20, 'x': 626.7})
    assert kind == 'prewalk'
    assert action.x == 259.  # 绳x199前保留60px；不是继续走向失败跳点x747。


def test_flow_retry_prewalk_goes_to_rope_start_of_detour():
    route = real_route()
    route.cfg['sweep']['flow_route'] = True
    action, kind = route.next_action({'platform': 20, 'x': 626.7})
    # 连贯模式直接走到M3斜跳抓绳起点（绳x199+rope_approach），仍是改道路线而非失败跳点。
    assert kind == 'prewalk' and action.x == 199.+route.cfg['motion']['rope_approach']


def test_disabling_penalty_alignment_keeps_original_path_and_budget():
    route = real_route()
    route.cfg['sweep']['replan_with_penalties'] = False
    action, kind = route.next_action({'platform': 20, 'x': 626.7})
    assert kind == 'navigate' and action.timeout_s < 10.
    assert route._plan(20, 626.7, route.current).steps[0].edge.id == 115


def test_penalties_choose_path_but_are_not_elapsed_seconds():
    route = real_route()
    route.navigation_penalties = {e.id: 1000. for e in route.graph.edges}
    action, _ = route.next_action({'platform': 20, 'x': 626.7})
    assert action.timeout_s < 10.


def test_decision_receives_current_navigator_penalties(tmp_path):
    import time
    from tests.combat.test_combat_sweep import scene, frame
    combat, core = scene(tmp_path)
    try:
        core.navigator.penalty = {115: 30.}
        now = time.perf_counter()
        frame(core, now)
        combat.tick(now)
        assert combat.sweep.navigation_penalties == {115: 30.}
        # 派发前取快照，不和工作线程共享可变字典。
        core.navigator.penalty[115] = 60.
        assert combat.sweep.navigation_penalties == {115: 30.}
    finally:
        combat.stop_session()
