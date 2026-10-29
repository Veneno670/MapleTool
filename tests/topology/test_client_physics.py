"""Regression fixtures derived from client data and native integration evidence."""

from dataclasses import replace

import pytest

from src.common.config import derive_physics
from src.topology.builder import _Builder, build_graph
from tests.topology.test_topology import PHYS, PARAMS, fh


def test_client_snapshot_overrides_handwritten_constants_and_keeps_character_stats():
    p = derive_physics(dict(base_walk_speed=130, jump_speed=600, gravity=1800,
                            terminal_fall=700, walk_drag=1, speed_percent=105, jump_percent=105))
    assert p["walk_speed"] == 131.25
    assert p["jump_vy0"] == -582.75
    assert (p["gravity"], p["terminal_fall"], p["walk_force"], p["walk_drag"]) == (2000, 670, 140000, 80000)
    assert (p["float_drag"], p["float_coefficient"]) == (10000, 0.01)


def test_ground_acceleration_and_slide_follow_client_force_and_drag():
    assert (PHYS.walk_accel, PHYS.walk_decel) == (1400, 800)
    # 125 px/s 满速需 ≈89ms（实测 F16「≈100ms 内满速」），松键滑行 ≈9.8px
    assert PHYS.walk_speed / PHYS.walk_accel == pytest.approx(0.0893, abs=1e-4)
    assert PHYS.stop_distance(125) == pytest.approx(9.765625)
    assert PHYS.walk_distance(0.03) == pytest.approx(0.63)
    assert PHYS.walk_distance(1.0) == pytest.approx(125 - 125 * 125 / 1400 / 2)
    v, x = 0.0, 0.0
    for _ in range(120):
        dx, v = PHYS.ground_step(v, 1, 1 / 120)
        x += dx
    assert v == 125 and x == pytest.approx(PHYS.walk_distance(1.0), abs=0.1)
    x = 0.0
    while v:
        dx, v = PHYS.ground_step(v, 0, 1 / 120)
        x += dx
    assert x == pytest.approx(PHYS.stop_distance(125), abs=0.1)


def test_jump_arc_is_client_parabola():
    assert PHYS.jump_height == pytest.approx(77.00625)
    assert PHYS.jump_apex_time == pytest.approx(0.2775)
    arc = PHYS.jump_arc(0, 0, 1)
    apex = min(arc, key=lambda p: p[2])
    assert apex[2] == pytest.approx(-PHYS.jump_height, abs=0.1)
    # 回到起跳高度：滞空 2·555/2000 = 0.555s，按住方向保持 125 px/s
    t, x, y = arc[-1]
    assert y >= 0 and t == pytest.approx(0.555, abs=1 / 120)
    assert x == pytest.approx(125 * t, abs=0.01)
    assert PHYS.jump_arc(0, 0, 0)[-1][1] == 0


def test_falling_uses_average_velocity_not_end_of_step_velocity():
    doc = dict(map_id="test", footholds=[fh(1, -100, 15, 100, 15)])
    params = replace(PARAMS, sim_dt=0.1)
    builder = _Builder(build_graph(doc, PHYS, params), PHYS, params)
    # First tick falls 10 px (not 20); second tick intersects the floor.
    platform, x, t = builder.simulate(0, 0, 125, 0)
    assert t == pytest.approx(0.2)
    assert x == pytest.approx(25)


@pytest.mark.parametrize("direction,vy,want", [
    (0, -555, (12.495, -45.5, 124.9, -355)),
    (1, -555, (12.5, -45.5, 125, -355)),
    (-1, -555, (11.5, -45.5, 105, -355)),
    (0, 660, (12, 66.5, 115, 670)),
])
def test_normal_air_drag_steering_and_terminal_fall(direction, vy, want):
    assert PHYS.air_step(0, 0, 125, vy, direction, 0.1) == pytest.approx(want)


def test_air_acceleration_target_does_not_clamp_existing_running_speed():
    assert PHYS.air_step(0, 0, 0, 0, 1, 0.1)[2] == pytest.approx(8.928571428571429)
    assert PHYS.air_step(0, 0, 125, 0, 1, 0.1)[2] == 125


def test_controller_does_not_release_high_above_target_as_if_it_stopped_drift():
    from tests.motion.test_motion import setup
    from src.topology.model import Edge
    from src.world.localizer import Pose

    graph, world, mc, _ = setup(200, 440)
    source = graph.locate(200, 440).id
    target = graph.locate(200, 500).id
    edge = Edge(id=999, source=source, target=target, action="walk_off",
                direction="right", takeoff=(190, 200), landing=(200, 220), cost=1)
    def pose():
        feet = 450 if world.t < 0.2 else 500
        return Pose(True, "", world.t, 210, feet-48, 210, feet,
                    None if world.t < 0.2 else target)
    mc.get_pose = pose
    mc.driver.key_down("right")
    mc._hold_until_over("right", edge, timeout=0.5, after=0)
    assert 0.2 <= world.t < 0.3
    assert not mc.driver.active


def test_map_fs_reaches_every_physics_consumer():
    from src.topology.builder import Physics
    from src.world.filter import KalmanParams
    cfg = dict(derive_physics(dict(speed_percent=100, jump_percent=100)), climb_speed=100, rope_reach=30)
    ice = {"info": {"fs": 0.2}}
    assert Physics.from_cfg(cfg).map_fs == 1.0
    assert Physics.from_cfg(cfg, {"info": {}}).map_fs == 1.0
    p = Physics.from_cfg(cfg, ice)
    assert (p.walk_accel, p.walk_decel) == pytest.approx((280, 160))
    k = KalmanParams.from_cfg({k: 0 for k in ("v_max", "push_accel", "drag_accel")} | dict(
        process_accel_noise=1, measurement_noise_floor=1, max_dt=1, reanchor_steps=1, stationary_s=1,
        **{f: 1 for f in KalmanParams.__dataclass_fields__ if f not in
           ("v_max", "push_accel", "drag_accel", "process_accel_noise", "measurement_noise_floor",
            "max_dt", "reanchor_steps", "stationary_s")}), cfg, ice)
    assert (k.push_accel, k.drag_accel) == pytest.approx((280, 160))
