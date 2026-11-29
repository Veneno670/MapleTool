"""通用扫荡规划的拓扑分组、边际效率与兼容测试。"""
from types import SimpleNamespace

import pytest

from src.common.config import load_config
from src.topology.model import Edge, Foothold, Platform, TopologyGraph
from src.combat.sites import load_spawns
from src.combat.sweep import plan as sweep
from src.combat.sweep.route import SweepPoint
from tests.combat.test_combat_sites import real_map


def scene(counts, links):
    platforms = {p: Platform(p, [Foothold(p, 0, 0, 0, p*1000, 1000, p*1000, 0, 0)]) for p in counts}
    edges = [Edge(i, a, b, 'jump', 'right', (500,500), (500,500), 1) for i,(a,b) in enumerate(links)]
    graph = TopologyGraph('test', platforms, [], [], edges)
    spawns = [SimpleNamespace(id=f'{p}:{i}', platform_id=p, x=100+i*100, cy=p*1000) for p,n in counts.items() for i in range(n)]
    cfg = load_config()
    cfg['sweep'].update(backbone='ratio', tower_max_s_per_spawn=1000.)
    return spawns, graph, cfg


def test_one_way_and_isolated_groups_do_not_abort():
    spawns, graph, cfg = scene({1:2, 2:4, 3:1}, [(1,2)])
    plan = sweep.build_sweep_plan(spawns, graph, cfg)
    assert {p.platform_id for p in plan.main} == {2}
    assert {p for g in plan.unreachable_groups for p in g['platforms']} == {1,3}
    assert any(g['missing_directions'] for g in plan.unreachable_groups)
    route = sweep.build_sweep_route(spawns, graph, cfg, plan=plan)
    assert route.status()['unreachable_groups'] == plan.unreachable_groups


def test_expensive_remote_unit_is_tower_or_dropped():
    spawns, graph, cfg = scene({1:5, 2:1}, [(1,2),(2,1)])
    cost = lambda a,b: abs(a.x-b.x)/100 if a.platform_id == b.platform_id else 100
    plan = sweep.build_sweep_plan(spawns, graph, cfg, cost)
    assert {p.platform_id for p in plan.main} == {1}
    assert {p.platform_id for p in plan.tower} == {2}
    cfg['sweep']['tower_max_s_per_spawn'] = 1
    plan = sweep.build_sweep_plan(spawns, graph, cfg, cost)
    assert not plan.tower and plan.dropped[0]['platform_id'] == 2


def test_reachable_group_can_use_non_spawn_intermediate_platform():
    spawns, graph, cfg = scene({1:2, 2:2, 3:1}, [(1,3),(3,2),(2,1)])
    spawns = [s for s in spawns if s.platform_id != 3]
    assert not sweep.build_sweep_plan(spawns, graph, cfg).unreachable_groups


def test_single_point_holds_without_counting_phantom_laps():
    spawns, graph, cfg = scene({1:1}, [])
    from src.topology.model import Platform, Foothold
    graph.platforms[1] = Platform(1, [Foothold(1, 0, 0, 0, 0, 200, 0, 0, 0)])
    route = sweep.build_sweep_route(spawns, graph, cfg)
    assert len(route.main) == 1
    for _ in range(5):
        action, reason = route.next_action({'platform':1, 'x':100})
        assert action is None and reason == 'holding'
    assert route.laps == 0


def test_cost_model_adapter_and_empty_group():
    spawns, graph, cfg = scene({1:3}, [])
    model = SimpleNamespace(predict_leg=lambda *args: 7.)
    assert sweep.build_sweep_plan(spawns, graph, cfg, model).T_main == 14
    with pytest.raises(RuntimeError, match='no_reachable_spawn_group'):
        sweep.build_sweep_plan([], graph, cfg)


def test_real_map_ratio_uses_saturated_deduplicated_coverage():
    doc, graph, cfg = real_map()
    cfg['sweep']['backbone'] = 'ratio'
    plan = sweep.build_sweep_plan(load_spawns(doc, graph, cfg), graph, cfg)
    assert plan.main_coverage_met
    assert plan.effective_main <= plan.effective_total <= len(doc['life'])
    assert len({p.platform_id for p in plan.main}) > 1
    assert plan.T_main > 0


def test_adaptive_tower_does_not_use_fixed_lap_trigger():
    spawns, graph, cfg = scene({1:5, 2:1}, [(1,2),(2,1)])
    cfg['sweep'].update(tower_trigger='adaptive', tower_every_laps=1)
    cost = lambda a,b: abs(a.x-b.x)/100 if a.platform_id == b.platform_id else 100
    route = sweep.build_sweep_route(spawns, graph, cfg, cost)
    for _ in route.main:
        route.advance()
    assert route.laps == 1 and route.phase == 'main'


def test_static_spawn_ids_preserve_count_interface():
    spawns, graph, cfg = scene({1:3}, [])
    ids = sweep._static_spawn_ids(spawns, {1}, graph, cfg)
    assert ids == {s.id for s in spawns}
    assert len(ids) == sweep._static_spawns(spawns, {1}, graph, cfg)


def test_plan_hazard_metadata_is_visible_in_route_status():
    spawns, graph, cfg = scene({1:3}, [])
    plan = sweep.build_sweep_plan(spawns, graph, cfg)
    assert plan.hazards == [] and plan.hazard_unavoidable == [] and plan.jump_segments == []
    plan.hazards.append({'platform_id':1, 'x':100, 'kind':'occlusion'})
    route = sweep.build_sweep_route(spawns, graph, cfg, plan=plan)
    assert route.status()['hazards'] == plan.hazards
    assert route.status()['hazard_unavoidable'] == []
    assert route.status()['jump_segments'] == []


def test_execution_navigation_budget_uses_current_cost_model():
    spawns, graph, cfg = scene({1:1, 2:3}, [(1,2),(2,1)])
    model = SimpleNamespace(predict_leg=lambda *args: 40.)
    route = sweep.build_sweep_route(spawns, graph, cfg, cost=model)
    route.main = [SweepPoint(2, 100)]
    action, reason = route.next_action({'platform':1, 'x':500})
    assert reason == 'navigate'
    assert action.timeout_s == cfg['sweep']['nav_timeout_k']*40+cfg['sweep']['nav_timeout_margin_s']
    model.predict_leg = lambda *args: 60.
    action, _ = route.next_action({'platform':1, 'x':500})
    assert action.timeout_s == cfg['sweep']['nav_timeout_k']*60+cfg['sweep']['nav_timeout_margin_s']


def test_legacy_plan_reports_real_effective_reachable_denominator():
    doc, graph, cfg = real_map()
    cfg['sweep']['backbone'] = 'legacy'
    plan = sweep.build_sweep_plan(load_spawns(doc, graph, cfg), graph, cfg)
    assert 0 < plan.e_main <= plan.e_total <= plan.e_reachable <= 45


def test_coverage_audit_lists_each_unreachable_and_dropped_spawn():
    spawns, graph, cfg = scene({1:3, 2:2, 3:1}, [(1,2),(2,1)])
    cfg['sweep']['tower_max_s_per_spawn'] = 0
    model = lambda a,b: abs(a.x-b.x)/100 if a.platform_id == b.platform_id else 100
    plan = sweep.build_sweep_plan(spawns, graph, cfg, model)
    assert {s['spawn_id'] for s in plan.excluded_spawns if s['reason'] == 'unreachable'} == {'3:0'}
    assert {s['spawn_id'] for s in plan.excluded_spawns if s['reason'] == 'dropped'} == {'2:0','2:1'}
    assert plan.static_coverage_met
    assert set(plan.required_spawn_ids) <= set(plan.covered_spawn_ids)
    assert plan.e_total >= .95*plan.e_max_retained
