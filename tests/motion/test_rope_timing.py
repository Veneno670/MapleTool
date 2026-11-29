"""抓绳策略的按键顺序、分档重试、退出和急停；不用于推断实机成功率。"""

import threading
from dataclasses import replace

import pytest

from src.input.input_driver import InputDriver
from src.motion.controller import MotionController
from src.motion.base import MotionAborted
from src.motion.navigator import Navigator
from src.topology.model import Edge, Foothold, LadderRope, Platform, TopologyGraph
from tests.motion.test_motion import KEYS, MP, World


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
    (1, [.125]),
    (4, [.125]*3 + [.1]),
    (5, [.125]*3 + [.1]*2),
    (6, [.125]*3 + [.1]*3),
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


def test_narrow_exhaustion_stops_after_six_diagonal_attempts(monkeypatch):
    world, motion, edge, jumps, walks, _ = rope_case(monkeypatch)
    result = motion.execute(edge)
    assert not result.ok and result.landed == edge.source
    assert result.reason == "斜跳抓绳重试已耗尽"
    assert [j["interval"] for j in jumps[:6]] == pytest.approx([.125]*3+[.1]*3)
    assert all(j['direction'] is not None for j in jumps)
    assert len(jumps) == 6 and len(walks) == 6 and 52 not in walks
    assert not world.keys and not motion.driver.active


def test_seventh_attempt_is_not_made_after_diagonal_exhaustion(monkeypatch):
    world, motion, edge, jumps, walks, _ = rope_case(monkeypatch, success_at=7)
    assert not motion.execute(edge).ok
    assert len(jumps) == 6 and all(j['direction'] is not None for j in jumps)
    assert 52 not in walks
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


@pytest.mark.parametrize('distance,expected', [(49, .125), (50, .15), (69, .15), (70, .25)])
def test_distance_band_boundaries(monkeypatch, distance, expected):
    bounds = (0, 2*distance+40)
    rope_x = distance+20
    world, motion, edge, jumps, _, _ = rope_case(monkeypatch, bounds, rope_x, success_at=1)
    assert motion.execute(edge).ok
    assert jumps[0]['interval'] == pytest.approx(expected)
    assert not world.keys


def test_short_band_stops_after_three_150ms_attempts(monkeypatch):
    world, motion, edge, jumps, walks, _ = rope_case(monkeypatch, (0,160), 80)
    result = motion.execute(edge)
    assert not result.ok
    assert [j['interval'] for j in jumps[:3]] == pytest.approx([.15]*3)
    assert result.reason == '斜跳抓绳重试已耗尽'
    assert all(j['direction'] is not None for j in jumps)
    assert len(jumps) == 3 and len(walks) == 3 and 80 not in walks
    assert not world.keys


def test_short_band_uses_available_50px_side(monkeypatch):
    world, motion, edge, jumps, walks, _ = rope_case(monkeypatch, (0,130), 52, success_at=1)
    assert motion.execute(edge).ok
    assert walks == [110]  # 左侧仅32px、右侧58px，选右侧150ms。
    assert jumps[0]['interval'] == pytest.approx(.15)
    assert not world.keys


def test_timing_thresholds_load_from_config():
    from src.common.config import load_config
    from src.motion.base import MotionParams
    params = MotionParams.from_cfg(load_config()['motion'])
    assert (params.rope_extreme_distance, params.rope_extreme_run_ms,
            params.rope_extreme_retry_run_ms, params.rope_short_run_ms) == (50,125,100,150)


@pytest.mark.parametrize('width', [30,40])
def test_no_safe_diagonal_start_returns_without_keys(monkeypatch, width):
    world, motion, edge, jumps, walks, _ = rope_case(monkeypatch, (0, width), width/2, success_at=1)
    result = motion.execute(edge)
    assert not result.ok and result.reason == '没有安全的斜跳起点'
    assert not jumps and not walks
    assert not world.keys


def test_falling_elsewhere_stops_current_edge(monkeypatch):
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
        if dt == .125:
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


def test_failed_narrow_grab_aborts_if_inertia_carries_actor_off_source():
    """松键不能保证回到窄台；不可达绳底和定位偏差造成跌落后必须退出重试。"""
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
    assert not result.ok and result.landed is None
    assert len(jumps) == 1  # 离开源平台后不能继续执行剩余五次盲跳。
    assert world.platform is None and not world.keys and not driver.active


def test_releasing_horizontal_keeps_full_up_window(monkeypatch):
    """提前松横向键后，迟到的真实抓绳仍有完整500ms等待窗口。"""
    world, motion, edge, jumps, _, _ = rope_case(monkeypatch)
    released = []
    motion.driver.add_listener(lambda key, down, ts:
                               released.append(world.t) if key == 'left' and not down else None)
    jump_times = []
    motion.driver.add_listener(lambda key, down, ts:
                               jump_times.append(world.t) if key == 'jump' and down else None)
    def delayed_grip(*args):
        return 'up' in motion.driver.active and world.t-jump_times[-1] >= .58
    monkeypatch.setattr(motion, '_on_rope_steady', delayed_grip)
    assert motion.execute(edge).ok
    assert len(jumps) == 1
    assert released[-1]-jump_times[0] < .58
    assert not world.keys


def falling_navigation_case(monkeypatch, success_at=None, bounds=(0,116), rope_x=52):
    world, motion, edge, jumps, walks, cancel = rope_case(monkeypatch, bounds, rope_x, success_at)
    lower = motion.graph.platforms[edge.source]
    below = Platform(3, [Foothold(3, 0, 0, -100, 600, 200, 600, 0, 0)])
    recovery = Edge(2, 3, 1, 'jump', 'left', (0, 116), (0, 116), 1)
    motion.graph.platforms[3] = below
    motion.graph.edges.append(recovery)
    def fall():
        world.platform = below
        return below.id
    def recover(*args):
        world.platform = lower
        world.x = rope_x
        return lower.id, ''
    monkeypatch.setattr(motion, 'wait_landing', fall)
    monkeypatch.setattr(motion, '_jump', recover)
    return world, motion, edge, jumps, walks, cancel


@pytest.mark.parametrize('success_at', [4, 5, 6, None])
def test_navigation_resumes_narrow_stages_after_falls(monkeypatch, success_at):
    """每次失败都落到下层，恢复后仍能走完125→100，最多6次。"""
    world, motion, edge, jumps, walks, _ = falling_navigation_case(monkeypatch, success_at)
    result = Navigator(motion).navigate(edge.target)
    assert result.ok == (success_at is not None)
    count = success_at or 6
    assert len(jumps) == count
    assert [j['interval'] for j in jumps[:6]] == pytest.approx(([.125]*3+[.1]*3)[:min(count,6)])
    assert all(j['direction'] is not None for j in jumps)
    assert len(result.steps) == 2*count-1
    if success_at is None:
        assert result.reason == '斜跳抓绳重试已耗尽'
    assert motion.narrow_retries_remaining(edge) is None
    assert not world.keys and not motion.driver.active


def test_narrow_recovery_failures_keep_original_limit(monkeypatch):
    world, motion, edge, jumps, _, _ = falling_navigation_case(monkeypatch)
    monkeypatch.setattr(motion, '_jump', lambda e: (3, '恢复失败'))
    result = Navigator(motion).navigate(edge.target)
    assert not result.ok and result.reason == '连续失败 4 次'
    assert len(jumps) == 1 and len(result.steps) == 5
    assert motion.narrow_retries_remaining(edge) is None
    assert not world.keys


def test_short_band_navigation_stops_after_three_falls(monkeypatch):
    world, motion, edge, jumps, _, _ = falling_navigation_case(monkeypatch, bounds=(0,160), rope_x=80)
    result = Navigator(motion).navigate(edge.target)
    assert not result.ok and result.reason == '斜跳抓绳重试已耗尽'
    assert [j['interval'] for j in jumps] == pytest.approx([.15]*3)
    assert len(result.steps) == 5
    assert all(j['direction'] is not None for j in jumps)
    assert motion.narrow_retries_remaining(edge) is None
    assert not world.keys and not motion.driver.active


def test_new_navigation_restarts_at_125ms(monkeypatch):
    world, motion, edge, jumps, _, _ = falling_navigation_case(monkeypatch)
    navigator = Navigator(motion, max_steps=1)
    assert not navigator.navigate(edge.target).ok
    world.platform = motion.graph.platforms[edge.source]
    world.x = 52
    assert not navigator.navigate(edge.target).ok
    assert [j['interval'] for j in jumps] == pytest.approx([.125,.125])
    assert motion.narrow_retries_remaining(edge) is None
    assert not world.keys


def test_narrow_retries_keep_navigation_step_limit(monkeypatch):
    world, motion, edge, jumps, _, _ = falling_navigation_case(monkeypatch)
    result = Navigator(motion, max_steps=5).navigate(edge.target)
    assert not result.ok and result.reason == '超过最大步数'
    assert len(result.steps) == 5 and len(jumps) == 3
    assert motion.narrow_retries_remaining(edge) is None
    assert not world.keys


def test_cancelled_navigation_clears_narrow_progress(monkeypatch):
    world, motion, edge, jumps, _, cancel = falling_navigation_case(monkeypatch)
    def cancel_recovery(*args):
        cancel.set()
        raise MotionAborted('急停')
    monkeypatch.setattr(motion, '_jump', cancel_recovery)
    result = Navigator(motion).navigate(edge.target)
    assert not result.ok and result.reason == '急停'
    assert len(jumps) == 1
    assert motion.narrow_retries_remaining(edge) is None
    assert not world.keys and not motion.driver.active


def test_rope_exit_probe_handles_100ms_start_delay_and_16px_quantization(monkeypatch):
    """90ms点按读不到位移；站上平台后超过起步延迟才进入下一个量化格。"""
    world, motion, _, _, _, _ = rope_case(monkeypatch)
    pressed_at = {}
    def key_event(key, down, ts):
        if down and key in ('left','right'):
            pressed_at[key] = world.t
    motion.driver.add_listener(key_event)
    def delayed_sleep(dt):
        for key, sign in (('left',-1),('right',1)):
            if key in motion.driver.active:
                t0 = pressed_at[key]+.1
                moving_s = max(0,world.t+dt-t0)-max(0,world.t-t0)
                world.x += sign*135*moving_s
        world.t += dt
    motion.sleep = delayed_sleep
    motion.get_pose = lambda: replace(world.pose(), x=round(world.x/16)*16,
                                     raw_x=round(world.x/16)*16)
    assert motion._can_walk()
    assert world.x > 52
    assert not world.keys and not motion.driver.active


def test_rope_exit_probe_rejects_stationary_position(monkeypatch):
    world, motion, _, _, _, _ = rope_case(monkeypatch)
    assert not motion._can_walk()
    assert world.t < 1
    assert not world.keys and not motion.driver.active


def test_rope_exit_probe_does_not_walk_out_of_tiny_safe_area(monkeypatch):
    world, motion, _, _, _, _ = rope_case(monkeypatch, (0,60), 30)
    directions = []
    motion.driver.add_listener(lambda key, down, ts: directions.append(key) if down else None)
    assert not motion._can_walk()
    assert not directions and world.x == 30
    assert not world.keys


def test_rope_exit_probe_stops_if_platform_changes(monkeypatch):
    world, motion, _, _, _, _ = rope_case(monkeypatch)
    def fall_during_probe(dt):
        world.t += dt
        world.platform = None
        world.x += 16
    motion.sleep = fall_during_probe
    assert not motion._can_walk()
    assert not world.keys and not motion.driver.active


def test_cancel_during_rope_exit_probe_releases_horizontal(monkeypatch):
    world, motion, _, _, _, cancel = rope_case(monkeypatch)
    def cancel_during_probe(dt):
        world.t += dt
        cancel.set()
    motion.sleep = cancel_during_probe
    with pytest.raises(MotionAborted, match='急停'):
        motion._can_walk()
    assert not world.keys and not motion.driver.active
