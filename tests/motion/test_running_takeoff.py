"""跑着起跳与过顶点提前确认落地（跌落回位重做 阶段 1）；模型证据，不代替实机。"""
from dataclasses import replace

import pytest

from src.world.localizer import Pose
from tests.motion.test_motion import MP, setup


def scene(x, running=1, early=0):
    graph, world, motion, cancel = setup(x, 500.)
    motion.p = replace(MP, running_takeoff=running, land_early_confirm_ms=early)
    edge = next(e for e in graph.edges if e.source == 3 and e.target == 2 and e.direction == 'right')
    events = []
    motion.driver.add_listener(lambda key, down, ts: events.append((key, down, world.t, world.x)))
    return world, motion, edge, events


def _jump_x(events, world):
    """跳跃键按下时人的位置 + 输入延迟期间以走速前进的距离 ≈ 起跳点。"""
    press = next(e for e in events if e[0] == 'jump' and e[1])
    return press[3]


@pytest.mark.parametrize('x', [20., 400.])     # 区间后方起跑 / 已越过区间先退回
def test_running_takeoff_jumps_near_window_centre_without_pulses(x):
    world, motion, edge, events = scene(x)
    result = motion.execute(edge)
    assert result.ok and result.landed == 2
    lo, hi = edge.takeoff
    centre = (lo+hi)/2
    effective = _jump_x(events, world) + MP.input_latency_ms/1000*131.25
    assert abs(effective-centre) < (hi-lo)/4
    # 不再点按对位：方向键按下的次数很少（越过区间时退回 1 次、往前跑 1 次）
    presses = [e for e in events if e[0] in ('left', 'right') and e[1]]
    assert len(presses) <= 3
    assert not motion.driver.active


@pytest.mark.parametrize('x', [20., 400.])
def test_running_takeoff_is_faster_than_still_alignment(x):
    times = {}
    for running in (0, 1):
        world, motion, edge, events = scene(x, running)
        start = world.t
        assert motion.execute(edge).ok
        jump = next(e for e in events if e[0] == 'jump' and e[1])
        times[running] = jump[2]-start
    assert times[1] < times[0]


def test_already_inside_window_jumps_from_rest():
    world, motion, edge, events = scene(150.)
    assert motion.execute(edge).ok
    presses = [e for e in events if e[0] in ('left', 'right') and e[1]]
    assert len(presses) == 1 and edge.takeoff[0] <= _jump_x(events, world) <= edge.takeoff[1]


def test_overshooting_run_falls_back_to_still_alignment_without_jumping_past_window():
    world, motion, edge, events = scene(20.)
    get = motion.get_pose

    def overshot():
        pose = get()
        if 'right' in motion.driver.active and world.x > 100. and not any(e[0] == 'jump' for e in events):
            return replace(pose, x=pose.x+200.)       # 读数突然跳过区间：放弃助跑
        return pose
    motion.get_pose = overshot
    result = motion.execute(edge)
    jumps = [e for e in events if e[0] == 'jump' and e[1]]
    assert jumps and edge.takeoff[0] <= jumps[0][3]+MP.input_latency_ms/1000*131.25 <= edge.takeoff[1]+8
    assert not motion.driver.active


def test_no_room_behind_the_window_keeps_old_alignment():
    world, motion, edge, events = scene(400.)
    platform = motion.graph.platforms[edge.source]
    # 区间入口后方没有余地（离平台起点不足 edge_margin）：不退回，交回原来的停稳对位
    assert motion._back_up(edge, platform.x_min+1.) is None
    assert not motion.driver.active


def _frames(motion, frames):
    clock = [0.]
    motion.clock = lambda: clock[0]

    def sleep(dt):
        clock[0] += dt
    motion.sleep = sleep

    def pose():
        t, y, pid = [f for f in frames if f[0] <= clock[0]+1e-9][-1]
        return Pose(True, '', t, 1340, y, 1340, y+40, pid, None)
    motion.get_pose = pose
    return clock


def test_landing_confirmed_early_only_after_apex_on_expected_platform():
    _, motion, _, _ = scene(20., early=100)
    frames = [(0.00, 300, None), (0.04, 266, 7), (0.08, 266, 7), (0.12, 266, 7), (0.16, 266, 7),
              (0.20, 266, 7), (0.24, 266, 7), (0.28, 266, 7), (0.32, 266, 7), (0.36, 266, 7)]
    clock = _frames(motion, frames)
    # 顶点前读到目标平台：仍要等满 land_confirm_ms
    assert motion.wait_landing(timeout=2., expect=7, descending_after=.2) == 7
    assert clock[0] >= .34
    clock = _frames(motion, frames)
    # 过了顶点才读到：100ms 即确认
    assert motion.wait_landing(timeout=2., expect=7, descending_after=0.) == 7
    assert clock[0] < .2
    clock = _frames(motion, frames)
    # 读到的不是预期目标平台：照旧
    assert motion.wait_landing(timeout=2., expect=6, descending_after=0.) == 7
    assert clock[0] >= .34


# ---- 贴墙起跳：起跳方向端点有墙、目标平台就在墙后（10-31 用户：P24→P23→P22→P21、P20→P19→P18） ----

def wall_scene(monkeypatch, source, target, x, wall=1):
    import json
    import threading
    from pathlib import Path
    import tests.motion.test_motion as tm
    from src.common.config import load_config
    from src.input.input_driver import InputDriver
    from src.motion.controller import MotionController
    from src.motion.base import MotionParams
    from src.topology.builder import Physics
    from src.topology.cache import from_dict
    cfg = load_config()
    root = Path('data/maps/200010111')
    phys = Physics.from_cfg(cfg['physics'], json.loads((root/'map.json').read_text(encoding='utf-8')))
    monkeypatch.setattr(tm, 'PHYS', phys)          # 仿真世界用本图的客户端物理
    graph = from_dict(json.loads((root/'topology.json').read_text(encoding='utf-8'))['graph'])
    params = replace(MotionParams.from_cfg(cfg['motion']), wall_takeoff=wall)
    world = tm.World(graph, x, graph.platforms[source].surface_y_at(x), params.input_latency_ms/1000)
    driver = InputDriver(tm.KEYS, world, gate=lambda: True)
    motion = MotionController(driver, world.pose, graph, phys.walk_speed, params, threading.Event(),
                              clock=lambda: world.t, sleep=world.sleep, physics=phys)
    edge = next(e for e in graph.edges if (e.source, e.target, e.action) == (source, target, 'jump'))
    events = []
    driver.add_listener(lambda key, down, ts: events.append((key, down, world.t, world.x)))
    return world, motion, edge, events


def test_wall_ends_are_found_only_where_the_next_platform_is_behind_a_wall(monkeypatch):
    _, motion, _, _ = wall_scene(monkeypatch, 24, 23, 160.)
    found = {(e.source, e.target): motion._wall_end(e) for e in motion.graph.edges if e.action == 'jump'
             and (e.source, e.target) in {(24, 23), (23, 22), (22, 21), (20, 19), (19, 18), (28, 24), (17, 20)}}
    assert found[(24, 23)] == 230 and found[(23, 22)] == 320 and found[(22, 21)] == 410
    assert found[(20, 19)] == 220 and found[(19, 18)] == 130
    assert found[(28, 24)] is None and found[(17, 20)] is None


@pytest.mark.parametrize('source,target,x', [(24, 23, 160.), (20, 19, 290.)])
def test_wall_takeoff_walks_to_the_wall_and_jumps_without_alignment(monkeypatch, source, target, x):
    times = {}
    for wall in (0, 1):
        world, motion, edge, events = wall_scene(monkeypatch, source, target, x, wall)
        result = motion.execute(edge)
        assert result.ok and result.landed == target
        jump = next(e for e in events if e[0] == 'jump' and e[1])
        times[wall] = jump[2]
        if wall:
            end = motion.graph.platforms[source].x_max if edge.direction == 'right' else motion.graph.platforms[source].x_min
            assert abs(jump[3]-end) <= 16
            assert len([e for e in events if e[0] in ('left', 'right') and e[1]]) == 1
        assert not motion.driver.active
    assert times[1] < times[0]


def test_wall_takeoff_keeps_walking_into_the_target_after_landing(monkeypatch):
    world, motion, edge, events = wall_scene(monkeypatch, 19, 18, 200.)
    motion.p = replace(motion.p, wall_land_inset_px=70)
    result = motion.execute(edge)
    assert result.ok and result.landed == 18
    release = [e for e in events if e[0] == 'left' and not e[1]][-1]
    tgt = motion.graph.platforms[18]
    # 原来在落点附近（离 P18 右端约 20px）就松键；现在按到离右端 ≥70px（减去定位滞后的提前量）
    assert release[3] <= tgt.x_max - 70 + motion._lead() + 1
    assert world.x <= tgt.x_max - 60


def _landing_clear_scene(monkeypatch, scene_fn):
    import src.motion.jump as controller
    calls, threats = [], []

    def threat(platform, zone):
        threats.append(zone)
        return len(threats) == 1        # 第一次有怪，清完就没了
    monkeypatch.setattr(controller, 'landing_threat', threat)
    world, motion, edge, events = scene_fn()
    motion.p = replace(motion.p, landing_clear=1)
    original = motion._ground_preflight
    monkeypatch.setattr(motion, '_ground_preflight',
                        lambda source, edge=None: calls.append((world.t, world.x, source)) or original(source, edge))
    return world, motion, edge, events, calls, threats


def test_wall_takeoff_clears_the_landing_once_before_jumping(monkeypatch):
    world, motion, edge, events, calls, threats = _landing_clear_scene(
        monkeypatch, lambda: wall_scene(monkeypatch, 19, 18, 200.))
    result = motion.execute(edge)
    assert result.ok and result.landed == 18
    assert threats[0][0] == 18 and threats[0][2] == motion.graph.platforms[18].x_max
    jump = next(e for e in events if e[0] == 'jump' and e[1])
    # 走到离墙 40px 内时停下清一次（第 1 次是动作开始时的源平台检查），清完再跳
    near_wall = [c for c in calls if abs(c[1] - 130) <= 45]
    assert len(near_wall) == 1 and near_wall[0][0] < jump[2]
    assert len(threats) == 1 and not motion.driver.active      # 每次起跳只查一次、只清一次


def test_running_takeoff_hands_back_to_still_alignment_when_landing_has_mobs(monkeypatch):
    world, motion, edge, events, calls, threats = _landing_clear_scene(monkeypatch, lambda: scene(20.))
    result = motion.execute(edge)
    assert result.ok and result.landed == 2
    jump = next(e for e in events if e[0] == 'jump' and e[1])
    lo, hi = edge.takeoff
    assert len(calls) >= 2 and calls[-1][0] < jump[2]       # 停稳对位时清过怪
    assert len(threats) == 1


def _swallow_jumps(world, count):
    """前 count 次跳跃键按下被游戏忽略（放技能硬直里按键无效）。"""
    send, left = world.send, [count]
    jump_code = __import__('tests.motion.test_motion', fromlist=['KEYS']).KEYS['jump']

    def send_filtered(physical, down):
        if physical == jump_code and left[0] > 0:
            if not down:
                left[0] -= 1
            return
        send(physical, down)
    world.send = send_filtered


def _wall(world, motion, edge):
    """仿真世界没有墙：站在源平台上时不许越过起跳方向那一端（实际游戏里墙会挡住）。"""
    src = motion.graph.platforms[edge.source]
    end = src.x_min if edge.direction == 'left' else src.x_max
    step = world.step

    def walled(dt):
        step(dt)
        on_ground = world.platform is not None and world.platform.id == edge.source
        if (on_ground or world.y >= src.surface_y_at(end) - 1) and (world.x - end) * (1 if edge.direction == 'right' else -1) > 0:
            world.x, world.vx = end, 0.
            if world.platform is None and world.vy >= 0:
                world.platform, world.y, world.vy = src, src.surface_y_at(end), 0.
    world.step = walled


@pytest.mark.parametrize('source,target,x', [(20, 19, 250.), (24, 23, 160.)])
def test_swallowed_wall_jump_is_retried_from_the_wall(monkeypatch, source, target, x):
    world, motion, edge, events = wall_scene(monkeypatch, source, target, x)
    _wall(world, motion, edge)
    _swallow_jumps(world, 1)
    result = motion.execute(edge)
    assert result.ok and result.landed == target
    assert len([e for e in events if e[0] == 'jump' and e[1]]) == 2
    assert not motion.driver.active
    # 没跳起来不算贴墙起跳失败
    assert motion._wall_takeoff_failed.get((id(motion.graph), edge.id), 0) == 0


def test_swallowed_window_jump_is_retried_in_place():
    world, motion, edge, events = scene(150.)
    _swallow_jumps(world, 1)
    assert motion.execute(edge).ok
    assert len([e for e in events if e[0] == 'jump' and e[1]]) == 2


def test_gives_up_after_repeated_swallowed_jumps(monkeypatch):
    from src.motion.base import JUMP_RETRIES
    world, motion, edge, events = wall_scene(monkeypatch, 20, 19, 250.)
    _wall(world, motion, edge)
    _swallow_jumps(world, JUMP_RETRIES + 1)
    result = motion.execute(edge)
    assert not result.ok and result.reason == '跳跃键没生效' and result.landed == 20
    assert len([e for e in events if e[0] == 'jump' and e[1]]) == JUMP_RETRIES + 1
    assert not motion.driver.active


def test_failed_jump_releases_direction_once_back_on_source(monkeypatch):
    """跳起来但被挡回源平台（10-31：P20→P19 被撞回 P20 后还按着左键顶墙 1s 直到超时）。"""
    world, motion, edge, events = wall_scene(monkeypatch, 20, 19, 250.)
    step = world.step

    def blocked(dt):
        step(dt)
        if world.platform is not None and world.platform.id == 19:   # 一上 P19 就被推回 P20
            world.platform, world.x, world.y = motion.graph.platforms[20], 240., motion.graph.platforms[20].surface_y_at(240.)
            world.vx = world.vy = 0.
    world.step = blocked
    started = world.t
    result = motion.execute(edge)
    assert not result.ok and result.landed == 20
    jump = next(e for e in events if e[0] == 'jump' and e[1])
    release = next(e for e in events if e[0] == 'left' and not e[1] and e[2] > jump[2])
    # 过顶点、读回原高度就松键：不再按满 edge.cost+1.5s，也不再多等 1s 排除源平台
    assert release[2] - jump[2] < .9
    assert world.t - started < 3.


def test_wall_takeoff_falls_back_to_window_after_two_failures(monkeypatch):
    _, motion, edge, _ = wall_scene(monkeypatch, 24, 23, 160.)
    monkeypatch.setattr(motion, '_takeoff_and_land', lambda e, running, release_x=None: 28)     # 被打下去
    for _ in range(2):
        assert motion._wall_end(edge) == 230
        assert motion.execute(edge).landed == 28
    assert motion._wall_end(edge) is None
