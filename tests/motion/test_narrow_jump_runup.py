"""真实第二图窄起跳窗口的模型回归；模型证据不代替实机。"""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import threading

import pytest

from src.common.config import load_config
from src.input.input_driver import InputDriver
from src.motion.controller import MotionController, MotionParams
from src.topology.builder import Physics, BuildParams
from src.topology.cache import load_or_build
from tests.motion.test_motion import World, KEYS


def scene(direction='right', x=671., enabled=True):
    cfg = load_config()
    graph = deepcopy(load_or_build(Path('data/maps/106000130'), Physics.from_cfg(cfg['physics']),
                                  BuildParams.from_cfg(cfg['topology'])))
    # Rebuilding with corrected integration changes edge IDs and sample windows.
    edge = next(e for e in graph.edges if e.source == 6 and e.target == 5
                and e.action == 'jump' and e.direction == 'right')
    if direction == 'left':
        for platform in graph.platforms.values():
            platform.segments = [replace(s, x1=-s.x2, y1=s.y2, x2=-s.x1, y2=s.y1)
                                 for s in reversed(platform.segments)]
        edge = replace(edge, direction='left', takeoff=(-edge.takeoff[1], -edge.takeoff[0]),
                       landing=(-edge.landing[1], -edge.landing[0]))
        x = -x
    params = MotionParams.from_cfg(cfg['motion'])
    world = World(graph, x, graph.platforms[6].surface_y_at(x), params.input_latency_ms / 1000)
    driver = InputDriver(KEYS, world, gate=lambda: True)
    cancel = threading.Event()
    motion = MotionController(driver, world.pose, graph, cfg['physics']['walk_speed'], params,
                              cancel, clock=lambda: world.t, sleep=world.sleep,
                              physics=Physics.from_cfg(cfg['physics']))
    motion.narrow_jump_runup = enabled
    events = []
    driver.add_listener(lambda key, down, ts: events.append(
        (key, down, world.t, world.x, world.platform.id if world.platform else None)))
    return world, motion, cancel, edge, events


@pytest.mark.parametrize('direction', ['left', 'right'])
@pytest.mark.parametrize('x', [602.2, 671.])
def test_real_narrow_window_launches_before_source_edge_and_lands(direction, x):
    world, motion, _, edge, events = scene(direction, x)
    result = motion.execute(edge)
    assert result.ok and result.landed == 5
    launch = next(e for e in events if e[0] == 'jump' and e[1])
    source = motion.graph.platforms[6]
    assert launch[4] == 6
    assert source.x_min+motion.p.takeoff_edge_px <= launch[3] <= source.x_max-motion.p.takeoff_edge_px
    assert not motion.driver.active


def test_disabling_running_alignment_preserves_original_narrow_failure():
    world, motion, _, edge, events = scene(enabled=False)
    result = motion.execute(edge)
    assert not result.ok and result.reason == '走不到起跳点'
    assert not motion.driver.active


def test_cancel_during_running_alignment_releases_every_key():
    world, motion, cancel, edge, events = scene()
    sleep = motion.sleep
    def interrupted(dt):
        sleep(dt)
        if world.t >= .3:
            cancel.set()
    motion.sleep = interrupted
    result = motion.execute(edge)
    assert not result.ok and result.reason == '急停'
    assert not motion.driver.active


def test_blocked_running_alignment_is_bounded_without_jump():
    world, motion, _, edge, events = scene()
    world.step = lambda dt: None
    result = motion.execute(edge)
    assert not result.ok and world.t < 10.
    assert not any(e[0] == 'jump' and e[1] for e in events)
    assert not motion.driver.active


def test_empty_edge_safe_window_still_rejected_without_input():
    world, motion, _, edge, events = scene()
    edge = replace(edge, takeoff=(758., 759.))
    result = motion.execute(edge)
    assert not result.ok and result.reason == '起跳区间离平台端点太近'
    assert not events


def test_source_changed_before_running_approach_never_jumps():
    world, motion, _, edge, events = scene()
    edge = replace(edge, source=5)
    result = motion.execute(edge)
    assert not result.ok
    assert not any(e[0] == 'jump' and e[1] for e in events)
    assert not motion.driver.active


@pytest.mark.parametrize('direction', ['left', 'right'])
@pytest.mark.parametrize('bias', [-8., 8.])
def test_quantization_offset_launches_on_source_and_lands(direction, bias):
    world, motion, _, edge, events = scene(direction)
    get = motion.get_pose
    motion.get_pose = lambda: replace(get(), x=get().x+bias)
    result = motion.execute(edge)
    assert result.ok and result.landed == 5
    launch = next(e for e in events if e[0] == 'jump' and e[1])
    assert launch[4] == 6
    source = motion.graph.platforms[6]
    assert source.x_min < launch[3] < source.x_max
    assert not motion.driver.active


def test_ordinary_jump_keeps_identical_input_sequence_with_flag_enabled():
    from tests.motion.test_motion import setup
    records = []
    for enabled in (False, True):
        graph, world, motion, _ = setup(200., 440.)
        motion.narrow_jump_runup = enabled
        edge = next(e for e in graph.edges if e.source == world.platform.id
                    and e.action == 'jump' and e.direction == 'right')
        events = []
        motion.driver.add_listener(lambda key, down, ts: events.append((key, down, world.t)))
        result = motion.execute(edge)
        records.append((result.ok, result.landed, events))
    assert records[0] == records[1]


def test_missed_window_aborts_without_pressing_jump():
    world, motion, _, edge, events = scene()
    get = motion.get_pose
    def overshot():
        pose = get()
        if 'right' in motion.driver.active and world.x > 715.:
            return replace(pose, x=755.)
        return pose
    motion.get_pose = overshot
    result = motion.execute(edge)
    assert not result.ok and result.reason == '错过窄窗口安全起跳点'
    assert not any(e[0] == 'jump' and e[1] for e in events)
    assert not motion.driver.active


@pytest.mark.parametrize('direction', ['left', 'right'])
@pytest.mark.parametrize('delay', [.04, .1])
def test_delayed_frames_do_not_launch_after_leaving_source(direction, delay):
    world, motion, _, edge, events = scene(direction)
    poses = [world.pose()]
    sleep = motion.sleep
    def recording(dt):
        sleep(dt)
        poses.append(world.pose())
    motion.sleep = recording
    def delayed_pose():
        before = [p for p in poses if p.t <= world.t-delay]
        return before[-1] if before else poses[0]
    motion.get_pose = delayed_pose
    result = motion.execute(edge)
    assert result.ok and result.landed == 5
    launch = next(e for e in events if e[0] == 'jump' and e[1])
    assert launch[4] == 6
    assert not motion.driver.active


@pytest.mark.parametrize('delay', [0., .04, .08, .1, .12])
def test_real_localizer_quantized_delayed_frames(delay):
    from types import SimpleNamespace
    from src.world.localizer import Localizer
    world, motion, _, edge, events = scene()
    localizer = Localizer(Path('data/maps/106000130'), motion.graph, load_config())
    history, next_update = [world.pose()], [0.]
    def update_frame():
        if localizer.latest is not None and world.t < next_update[0]-1e-8:
            return
        # 25fps目标周期，允许模型子步带来的调度抖动。
        next_update[0] = world.t+1/25
        frame_t = max(world.t-delay, 0.)
        earlier = [p for p in history if p.t <= frame_t+1e-8]
        actual = earlier[-1] if earlier else history[0]
        sx, sy = localizer.geo.step
        cx = round((actual.x+localizer.geo.center_x)/sx-.5)
        # 保留纵向精确值，隔离本回归关注的横向量化和帧龄。
        cy = (actual.feet_y-localizer.dot_feet_offset+localizer.geo.center_y)/sy-.5
        localizer.tracker.update = lambda frame, t: SimpleNamespace(ok=True, dot_canvas=(cx, cy))
        localizer.update(None, frame_t)
    update_frame()
    motion.get_pose = lambda: localizer.latest
    motion.driver.add_listener(lambda key, down, ts:
        localizer.on_key(key, down, world.t, set(motion.driver.active)))
    sleep = motion.sleep
    def captured_sleep(dt):
        steps = max(1, int(dt/.005))
        for _ in range(steps):
            sleep(dt/steps)
            history.append(world.pose())
            update_frame()
    motion.sleep = captured_sleep
    result = motion.execute(edge)
    launch = next(e for e in events if e[0] == 'jump' and e[1])
    source = motion.graph.platforms[edge.source]
    assert launch[4] == edge.source and source.x_min < launch[3] < source.x_max
    assert result.ok and result.landed == edge.target
    assert not motion.driver.active
