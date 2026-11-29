"""Hard rule: clearing endpoints never constrain navigation takeoff/landing."""
import pytest

from src.common.config import load_config
from src.combat.patrol.platform_plan import single_plan, single_platform_points, short_patrol_bounds, RouteError
from src.combat.sweep.route import SweepRoute, SweepPoint
from src.combat.sweep.plan import _platform_points
from src.topology.model import Edge, LadderRope
from tests.combat.patrol.test_single_patrol import graph, flat


def test_short_motion_stops_ten_pixels_before_spawn_and_does_not_cross():
    assert short_patrol_bounds(0, 100, 50, [35, 65]) == (45, 55)
    assert short_patrol_bounds(0, 100, 50, []) == (30, 70)
    assert short_patrol_bounds(0, 100, 50, [47]) == (50, 70)
    assert short_patrol_bounds(0, 100, 50, [53]) == (30, 50)


@pytest.mark.parametrize('spawns,center,ends', [([], 50, [30, 70]), ([40], 50, [50, 70]),
                                               ([20, 60], 40, [30, 50])])
def test_anchor_and_single_share_short_platform_rules(spawns, center, ends):
    cfg = load_config(); g = graph(flat(1, 0, 100))
    anchor = single_plan(g, 1, cfg, anchor_on=True, spawn_xs=spawns)
    single = single_platform_points(g, 1, cfg, spawn_xs=spawns, short_walk=True, avoid_rope=False)
    assert anchor.point.x == center
    assert [p.x for p in anchor.endpoints] == ends == [p.x for p in single]


def test_no_space_is_explicit_instead_of_crossing_spawn():
    cfg = load_config(); g = graph(flat(1, 0, 100))
    with pytest.raises(RouteError, match='安全移动'):
        single_plan(g, 1, cfg, anchor_on=True, spawn_xs=[45, 55])


def test_short_oscillation_requires_actual_motion_to_each_endpoint():
    cfg = load_config(); g = graph(flat(1, 0, 100))
    points = single_platform_points(g, 1, cfg, spawn_xs=[30, 70],
                                    short_walk=True, avoid_rope=False)
    route = SweepRoute(points, g, cfg, 0., 0)
    route.precise_arrival = True
    assert not route._reached(1, 50, points[0])
    assert not route._reached(1, 50, points[1])
    assert route._reached(1, 40, points[0])
    assert route._reached(1, 60, points[1])


def test_multi_and_full_map_do_not_add_short_oscillation():
    cfg = load_config(); g = graph(flat(1, 0, 100))
    assert len(single_platform_points(g, 1, cfg)) == 1
    assert len(_platform_points([], 1, g, cfg)) == 1


def test_single_ignores_rope_but_multi_avoids_it():
    cfg = load_config()
    g = graph(flat(1, 0, 1000), ropes=[LadderRope(1, 160, 100, 300, False, True)])
    single = single_platform_points(g, 1, cfg, short_walk=True, avoid_rope=False)
    multi = single_platform_points(g, 1, cfg)
    assert single[0].x == 160
    assert abs(multi[0].x-160) >= 40


@pytest.mark.parametrize('action', ['jump', 'down_jump', 'walk_off', 'climb_up'])
def test_navigation_takeoff_is_not_clipped_to_clearing_endpoint(action):
    cfg = load_config(); g = graph(flat(1, 0, 1000), flat(2, 0, 1000, 200))
    edge = Edge(1, 1, 2, action, 'right', (950, 950), (900, 900), 1)
    g.edges.append(edge)
    points = single_platform_points(g, 1, cfg)
    assert points[-1].x == 840
    route = SweepRoute([SweepPoint(2, 500)], g, cfg, 0., 0)
    plan = route._plan(1, 500, route.current)
    assert plan.steps[0].walk_to_x == 950
    assert plan.steps[0].edge.landing == (900, 900)
    assert edge.takeoff == (950, 950)
