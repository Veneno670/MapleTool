"""地图风险点离线聚类、路线规避与预跳提示。"""
from src.combat.sweep.hazards import HazardStore
from src.combat.sweep.route import SweepPoint
from src.combat.sweep.plan import SweepPlan
from src.combat.sites import SpawnPoint
from src.common.config import load_config
from tests.combat.test_combat import graph


def plan(x=500):
    return SweepPlan([SweepPoint(1, x)], [], 1, 1, 1., 0., [], [])


def test_cluster_merges_nearby_events_and_persists(tmp_path):
    store = HazardStore('test', tmp_path)
    store.record(1, 500, 'sweep_unstick_jump', 10)
    store.record(1, 520, 'player_occlusion_recovery', 11)
    store.record(2, 520, 'sweep_unstick_jump', 12)
    store.save()
    loaded = HazardStore('test', tmp_path)
    assert len(loaded.clusters) == 2
    assert loaded.clusters[0]['count'] == 2 and loaded.clusters[0]['x'] == 510
    assert loaded.digest == store.digest


def test_adjust_point_preserves_hittable_spawn_and_clearance(tmp_path):
    store = HazardStore('test', tmp_path)
    store.record(1, 500, 'player_occlusion_recovery', 1)
    route = plan()
    store.adjust_plan(route, [SpawnPoint(0, 1, 500, 100, (500, 500))], graph(), load_config())
    assert abs(route.main[0].x - 500) >= 60
    assert route.hazard_unavoidable == []


def test_unavoidable_point_kept_when_moving_would_lose_coverage(tmp_path):
    store = HazardStore('test', tmp_path)
    store.record(1, 500, 'player_occlusion_recovery', 1)
    cfg = load_config()
    cfg['skills']['thunderbolt']['range'] = {'lt': [-5, -100], 'rb': [5, 0]}
    cfg['combat']['attack_range_margin_px'] = 0
    route = plan()
    store.adjust_plan(route, [SpawnPoint(0, 1, 500, 100, (500, 500))], graph(), cfg)
    assert route.main == [SweepPoint(1, 500)]
    assert route.hazard_unavoidable


def test_step_cluster_only_triggers_ahead_with_matching_direction(tmp_path):
    store = HazardStore('test', tmp_path)
    store.record(1, 500, 'sweep_unstick_jump', 1)
    assert store.ahead(1, 475, 1) is not None
    assert store.ahead(1, 475, -1) is None
    assert store.ahead(2, 475, 1) is None
    assert store.ahead(1, 450, 1) is None


def test_no_hazard_file_leaves_plan_unchanged(tmp_path):
    route = plan()
    HazardStore('test', tmp_path).adjust_plan(route, [], graph(), load_config())
    assert route.main == [SweepPoint(1, 500)] and not route.hazards


def test_avoidance_does_not_reduce_walk_zone_fraction(tmp_path):
    from src.combat.sweep.plan import effective_coverage
    store = HazardStore('test', tmp_path)
    store.record(1, 100., 'player_occlusion_recovery', 1.)
    cfg, g = load_config(), graph()
    spawns = [SpawnPoint(0, 1, 100., 100., (0., 1000.))]
    route = plan(100.)
    before = effective_coverage(spawns, [route.main], g, cfg)[0]
    store.adjust_plan(route, spawns, g, cfg)
    after = effective_coverage(spawns, [route.main], g, cfg)[0]
    assert after >= before
