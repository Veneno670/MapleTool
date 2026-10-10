"""抓绳策略的按键顺序、分档重试、退出和急停；不用于推断实机成功率。"""

import threading
from dataclasses import replace

import pytest

from src.input.input_driver import InputDriver
from src.motion.controller import MotionController
from src.topology.model import Edge, Foothold, LadderRope, Platform, TopologyGraph
from tests.test_motion import KEYS, MP, World


def rope_case(monkeypatch, bounds=(0, 116), rope_x=52, success_at=None):
    lower = Platform(1, [Foothold(1, 0, 0, bounds[0], 500, bounds[1], 500, 0, 0)])
    upper = Platform(2, [Foothold(2, 0, 1, rope_x-40, 300, rope_x+40, 300, 0, 0)])
    rope = LadderRope(1, rope_x, 300, 470, False, True)
    edge = Edge(1, 1, 2, "climb_up", "up", (rope_x, rope_x), (rope_x, rope_x), 3, 1)
    graph = TopologyGraph("test", {1: lower, 2: upper}, [rope], [], [edge])
    world = World(graph, rope_x, 500)
    driver = InputDriver(KEYS, world, gate=lambda: True)
    cancel = threading.Event()
    motion = MotionController(driver, world.pose, graph, 135, MP, cancel,
                              clock=lambda: world.t,
                              sleep=lambda dt: setattr(world, "t", world.t+dt))
    jumps, walks, direction_t = [], [], {}

    def record(key, down, ts):
        if down and key in ("left", "right"):
            direction_t[key] = world.t
        if key == "jump" and down:
            direction = next((k for k in ("left", "right") if k in driver.active), None)
            jumps.append({"interval": None if direction is None else world.t-direction_t[direction],
                          "direction": direction, "x": world.x, "up": "up" in driver.active})

    def walk(x, **kwargs):
        walks.append(x)
        world.x = x
        return True

    def finish(*args):
        world.platform, world.rope = upper, None
        return upper.id

    driver.add_listener(record)
    monkeypatch.setattr(motion, "walk_to_x", walk)
    monkeypatch.setattr(motion, "wait_landing", lambda *a, **k: world.platform.id)
    monkeypatch.setattr(motion, "_on_rope_steady", lambda *a: len(jumps) == success_at)
    monkeypatch.setattr(motion, "_hold_until_platform", finish)
    return world, motion, edge, jumps, walks, cancel


@pytest.mark.parametrize("success_at,expected", [
    (1, [.2]),
    (4, [.2]*3 + [.15]),
    (7, [.2]*3 + [.15]*3 + [.12]),
    (9, [.2]*3 + [.15]*3 + [.12]*3),
])
def test_narrow_stage_order_and_stop_on_success(monkeypatch, success_at, expected):
    world, motion, edge, jumps, walks, _ = rope_case(monkeypatch, success_at=success_at)
    result = motion.execute(edge)
    assert result.ok
    assert [j["interval"] for j in jumps] == pytest.approx(expected)
    assert all(j["up"] for j in jumps)
    assert len(walks) == success_at
    # P11 同样的安全区：长侧距绳 44px，短侧 32px；不得走到平台外助跑。
    assert walks == [96 if i % 3 != 1 else 20 for i in range(success_at)]
    assert not world.keys and not motion.driver.active


def test_narrow_exhaustion_then_three_vertical_attempts(monkeypatch):
    world, motion, edge, jumps, walks, _ = rope_case(monkeypatch)
    result = motion.execute(edge)
    assert not result.ok and result.landed == edge.source
    assert result.reason == "多次垂直跳跃仍未抓住绳梯"
    assert [j["interval"] for j in jumps[:9]] == pytest.approx([.2]*3+[.15]*3+[.12]*3)
    assert [j["direction"] for j in jumps[9:]] == [None]*3
    assert len(jumps) == 12 and walks[-3:] == [52]*3
    assert not world.keys and not motion.driver.active


def test_vertical_fallback_success_stops_retries(monkeypatch):
    world, motion, edge, jumps, walks, _ = rope_case(monkeypatch, success_at=10)
    assert motion.execute(edge).ok
    assert len(jumps) == 10 and jumps[-1]["direction"] is None
    assert walks[-1] == 52
    assert not world.keys


@pytest.mark.parametrize("bounds,rope_x,start_x", [
    ((0, 300), 150, 235),  # 常规默认 85px。
    ((0, 180), 90, 160),   # 两侧只有 70px（包含等于 70）。
    ((0, 180), 40, 125),   # 绳偏向左侧，只有右侧够远，也不能启用短间隔。
])
def test_regular_platform_keeps_250ms(monkeypatch, bounds, rope_x, start_x):
    world, motion, edge, jumps, walks, _ = rope_case(monkeypatch, bounds, rope_x, success_at=1)
    assert motion.execute(edge).ok
    assert jumps[0]["interval"] == pytest.approx(.25)
    assert walks == [start_x]
    assert not world.keys


def test_regular_exhaustion_does_not_enable_narrow_policy(monkeypatch):
    world, motion, edge, jumps, walks, _ = rope_case(monkeypatch, (0, 300), 150)
    assert not motion.execute(edge).ok
    assert [j["interval"] for j in jumps] == pytest.approx([.25]*3)
    assert not world.keys


def test_no_safe_diagonal_start_goes_directly_vertical(monkeypatch):
    world, motion, edge, jumps, walks, _ = rope_case(monkeypatch, (0, 30), 15, success_at=1)
    assert motion.execute(edge).ok
    assert jumps[0]["direction"] is None and walks == [15]
    assert not world.keys


def test_falling_elsewhere_stops_stages_and_fallback(monkeypatch):
    world, motion, edge, jumps, walks, _ = rope_case(monkeypatch)
    monkeypatch.setattr(motion, "wait_landing", lambda: 99)
    result = motion.execute(edge)
    assert result.landed == 99 and not result.ok
    assert len(jumps) == 1
    assert not world.keys and not motion.driver.active


def test_cancel_during_narrow_stage_releases_keys(monkeypatch):
    world, motion, edge, jumps, walks, cancel = rope_case(monkeypatch)
    def cancel_at_rope_check(*args):
        cancel.set()
        return False
    monkeypatch.setattr(motion, "_on_rope_steady", cancel_at_rope_check)
    result = motion.execute(edge)
    assert result.reason == "急停" and not result.ok
    assert len(jumps) == 1
    assert not world.keys and not motion.driver.active


def test_cancel_during_run_does_not_press_jump(monkeypatch):
    world, motion, edge, jumps, walks, cancel = rope_case(monkeypatch)
    def sleep(dt):
        world.t += dt
        if dt == .2:
            cancel.set()
    motion.sleep = sleep
    result = motion.execute(edge)
    assert result.reason == "急停" and not jumps
    assert not world.keys and not motion.driver.active


def test_positioning_off_platform_does_not_jump(monkeypatch):
    world, motion, edge, jumps, walks, _ = rope_case(monkeypatch)
    def bad_walk(*args, **kwargs):
        world.platform = None
        return True
    monkeypatch.setattr(motion, "walk_to_x", bad_walk)
    result = motion.execute(edge)
    assert not result.ok and not jumps
    assert not world.keys and not motion.driver.active


def test_p11_geometry_with_simulated_movement():
    """116px 平台、绳两侧安全空间 32/44px、绳底高 30px 的实际运动模拟。"""
    lower = Platform(1, [Foothold(1, 0, 0, 0, 500, 116, 500, 0, 0)])
    upper = Platform(2, [Foothold(2, 0, 1, 12, 300, 92, 300, 0, 0)])
    rope = LadderRope(1, 52, 300, 470, False, True)
    edge = Edge(1, 1, 2, "climb_up", "up", (52, 52), (52, 52), 3, 1)
    graph = TopologyGraph("test", {1: lower, 2: upper}, [rope], [], [edge])
    world = World(graph, 52, 500)
    driver = InputDriver(KEYS, world, gate=lambda: True)
    motion = MotionController(driver, world.pose, graph, 135, MP, threading.Event(),
                              clock=lambda: world.t, sleep=world.sleep)
    result = motion.execute(edge)
    assert result.ok, result
    assert world.platform.id == 2
    assert not world.keys and not driver.active


def test_failed_narrow_jumps_land_near_rope_despite_position_bias():
    """故意使绳底不可达并给定位加16px偏差，仍须留在原窄台完成三个间隔档。"""
    lower = Platform(1, [Foothold(1, 0, 0, 0, 500, 116, 500, 0, 0)])
    upper = Platform(2, [Foothold(2, 0, 1, 12, 300, 92, 300, 0, 0)])
    rope = LadderRope(1, 52, 300, 400, False, True)
    edge = Edge(1, 1, 2, "climb_up", "up", (52, 52), (52, 52), 3, 1)
    graph = TopologyGraph("test", {1: lower, 2: upper}, [rope], [], [edge])
    world = World(graph, 52, 500)
    driver = InputDriver(KEYS, world, gate=lambda: True)
    jumps = []
    driver.add_listener(lambda k, down, t: jumps.append(world.x) if k == 'jump' and down else None)
    def biased_pose():
        pose = world.pose()
        return replace(pose, x=pose.x+16, raw_x=pose.raw_x+16)
    motion = MotionController(driver, biased_pose, graph, 135, MP, threading.Event(),
                              clock=lambda: world.t, sleep=world.sleep)
    result = motion.execute(edge)
    assert not result.ok and result.landed == 1
    assert len(jumps) == 12
    assert world.platform.id == 1 and not world.keys and not driver.active
