"""刷新饱和目标与真实游走区覆盖性质，替代零成本密度目标。"""
from src.combat.sites import load_spawns, SpawnPoint
from src.combat.sweep.route import SweepPoint
from src.combat.sweep.plan import build_sweep_plan
from tests.combat.test_combat_sites import real_map
from tests.combat.test_combat import graph


def test_coverage_uses_walk_zone_and_deduplicates_cross_layer_units():
    from src.combat.sweep.plan import effective_coverage
    _, _, cfg = real_map()
    g = graph()
    spawns = [SpawnPoint(0, 1, 500, 100, (0, 1000))]
    one = effective_coverage(spawns, [[SweepPoint(1, 500)]], g, cfg)
    two = effective_coverage(spawns, [[SweepPoint(1, 500)], [SweepPoint(1, 510)]], g, cfg)
    assert 0 < one[0] < .5
    assert two[0] == one[0]
    assert effective_coverage(spawns, [[SweepPoint(1, 100), SweepPoint(1, 900)]], g, cfg)[0] == 1.


def test_saturated_rate_is_finite_at_zero_time_and_respects_tau():
    from src.combat.sweep.plan import saturated_rate
    assert saturated_rate(5., 0., 20., 1.) == .25
    assert saturated_rate(5., .000001, 20., 1.) <= .25
    assert saturated_rate(5., 10., 10., 1.) > saturated_rate(5., 10., 40., 1.)


def test_real_map_seed_is_a_sweep_and_main_meets_deduplicated_floor():
    doc, g, cfg = real_map()
    cfg['sweep'].update(backbone='ratio', main_min_coverage=.5)
    cfg['spawn']['respawn_tau_s'] = 20.
    plan = build_sweep_plan(load_spawns(doc, g, cfg), g, cfg)
    assert len([p for p in plan.main if p.platform_id == plan.main[0].platform_id]) == 2
    assert plan.effective_main >= .5*plan.effective_reachable
    assert 0 < plan.effective_main <= plan.effective_total <= 45


def test_real_map_slower_respawn_does_not_shrink_main():
    doc, g, cfg = real_map()
    cfg['sweep'].update(backbone='ratio', main_min_coverage=.5)
    spawns = load_spawns(doc, g, cfg)
    coverage = []
    for tau in (10., 20., 40., 100.):
        cfg['spawn']['respawn_tau_s'] = tau
        coverage.append(build_sweep_plan(spawns, g, cfg).effective_main)
    assert coverage == sorted(coverage)


def test_default_real_map_meets_feasible_revised_backbone_properties():
    doc, g, cfg = real_map()
    from src.combat.costs import CostModel
    spawns = load_spawns(doc, g, cfg)
    plan = build_sweep_plan(spawns, g, cfg, CostModel(g, cfg))
    assert plan.e_main >= cfg['sweep']['main_min_coverage']*plan.e_reachable
    from src.combat.sweep.plan import effective_coverage, _platform_points
    units = {s.platform_id for s in spawns}
    ranked = sorted(units, key=lambda p: -sum(effective_coverage(spawns,
        [_platform_points(spawns, p, g, cfg)], g, cfg).values()))
    assert set(ranked[:2]) <= {p.platform_id for p in plan.main}
    assert plan.backbone_calibrated is False
    assert plan.e_total <= plan.e_reachable <= len(spawns)


def test_real_map_effective_coverage_is_relative_to_its_own_ceiling():
    doc, g, cfg = real_map()
    spawns = load_spawns(doc, g, cfg)
    from src.combat.sweep.plan import effective_coverage, _platform_points
    units = [_platform_points(spawns, p, g, cfg) for p in {s.platform_id for s in spawns}]
    ceiling = sum(effective_coverage(spawns, units, g, cfg).values())
    plan = build_sweep_plan(spawns, g, cfg)
    assert abs(plan.e_max-ceiling) < 1e-9
    assert plan.e_total >= .95*plan.e_max_retained
    assert plan.e_main >= cfg['sweep']['main_min_coverage']*plan.e_max
    assert plan.static_coverage_met
    assert not plan.uncovered_spawn_ids
    # 冗余P15单元被移除，但它的出生点仍可被其它单元覆盖，不是漏扫。
    lost = [s for s in plan.excluded_spawns if s['reason'] == 'dropped' and not s['covered']]
    assert {s['platform_id'] for s in lost} == {4}
    assert plan.w_total == 44


def test_insertions_preserve_a_complete_walk_for_each_two_point_unit():
    from src.combat.costs import CostModel
    doc, g, cfg = real_map()
    plan = build_sweep_plan(load_spawns(doc, g, cfg), g, cfg, CostModel(g, cfg))
    legs = list(zip(plan.main, plan.main[1:]+plan.main[:1]))
    for pid in {p.platform_id for p in plan.main}:
        points = [p for p in plan.main if p.platform_id == pid]
        if len(points) == 2:
            assert any(a.platform_id == b.platform_id == pid for a,b in legs)
