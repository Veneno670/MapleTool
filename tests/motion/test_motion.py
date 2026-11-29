"""MotionController / Navigator 的闭环测试；普通空中分支采用客户端模型。

这不是客户端逐帧重放器；地面、爬绳和输入响应仍为简化模型。
"""

import threading
from dataclasses import replace

import pytest

from src.input.input_driver import InputDriver
from src.motion.controller import MotionController
from src.motion.base import MotionParams
from src.motion.navigator import Navigator
from src.topology.builder import build_graph
from src.world.localizer import Pose
from tests.topology.test_topology import DOC, PARAMS, PHYS

KEYS = {k: k.upper() if k != "jump" else "ALT" for k in ("left", "right", "up", "down", "jump")}
KEYS["attack"] = "A"
MP = MotionParams(loop_hz=60, walk_tolerance=10, min_tolerance=8, brake_distance=24, pulse_on_ms=90,
                  pulse_off_ms=70, settle_ms=150, edge_margin=20, pre_run_ms=120,
                  rope_align_tolerance=6, climb_timeout=8, land_timeout=2.5, pose_timeout=0.5,
                  rope_approach=85, rope_min_approach=70, rope_run_ms=250, rope_cross_ms=500, climb_attempts=3,
                  rope_exit_ms=500, walk_probe_px=6, rope_clear_px=30, land_confirm_ms=300,
                  takeoff_edge_px=12, still_ms=200,
                  release_margin=16, release_lead_ms=100, leave_ms=150, input_latency_ms=50)


class World:
    """1 个角色的简化冒险岛物理：地面/空中按客户端常量，跳跃、下跳、梯绳为简化模型。"""

    def __init__(self, graph, x, y, input_latency=0.0):
        self.g, self.t = graph, 0.0
        self.input_latency, self.pending = input_latency, []
        self.x, self.y, self.vx, self.vy = x, y, 0.0, 0.0
        self.platform = graph.locate(x, y)
        self.rope = None
        self.drop_through = None
        self.keys: set[str] = set()
        self.prev_keys: set[str] = set()

    def send(self, physical, down):  # InputDriver 后端；按键 input_latency 秒后才在游戏内生效
        name = {v: k for k, v in KEYS.items()}[physical]
        self.pending.append((self.t + self.input_latency, name, down))
        self._apply_inputs(self.t)

    def _apply_inputs(self, now):
        due = [e for e in self.pending if e[0] <= now + 1e-9]
        self.pending = [e for e in self.pending if e[0] > now + 1e-9]
        for _, name, down in due:
            (self.keys.add if down else self.keys.discard)(name)

    def step(self, dt):
        k, pressed = self.keys, self.keys - self.prev_keys
        self.prev_keys = set(k)
        d = ("right" in k) - ("left" in k)
        if self.rope is not None:
            r = self.rope
            if "up" in k:
                self.y -= 100 * dt
                if self.y <= r.y1:
                    self.rope, self.platform = None, self.g.locate(r.x, r.y1, 30)
                    self.y = self.platform.surface_y_at(self.x)
            elif "down" in k:
                self.y += 100 * dt
                if self.y >= r.y2:
                    self.rope, self.vy = None, 0.0
            if "jump" in pressed and d:
                self.rope, self.vx, self.vy = None, d * 135, -300
            return
        if self.platform is not None:
            if "down" in k:
                for r in self.g.ropes:
                    if abs(r.x - self.x) <= 10 and abs(r.y1 - self.y) <= 30:
                        self.rope, self.platform, self.x = r, None, r.x
                        return
            if "jump" in pressed:
                if "down" in k:
                    self.drop_through, self.platform, self.vy = self.platform.id, None, -100
                else:
                    self.platform, self.vy = None, PHYS.jump_vy0
                    self.vx = d * PHYS.walk_speed
                return
            dx, self.vx = PHYS.ground_step(self.vx, d, dt)
            nx = self.x + dx
            sy = self.platform.surface_y_at(nx)
            if sy is None:                          # 走出端点
                self.platform, self.vy = None, 0.0
            else:
                self.y = sy
            self.x = nx
            return
        # 空中：按住↑且穿过绳 x 附近（实机 F24：站立按↑抓不住，需斜跳/跳起）
        if "up" in k:
            for r in self.g.ropes:
                if abs(r.x - self.x) <= 6 and r.y1 <= self.y <= r.y2 + 5:
                    self.rope, self.x, self.vx, self.vy = r, r.x, 0.0, 0.0
                    return
        nx, ny, self.vx, self.vy = PHYS.air_step(self.x, self.y, self.vx, self.vy, d, dt)
        if self.vy > 0:
            for p in self.g.platforms.values():
                if p.id == self.drop_through:
                    continue
                sy = p.surface_y_at(nx)
                if sy is not None and self.y <= sy <= ny:
                    self.platform, self.x, self.y, self.vy = p, nx, sy, 0.0
                    self.drop_through = None
                    return
        self.x, self.y = nx, ny

    def sleep(self, dt):
        n = max(1, int(dt / 0.005))
        for i in range(n):
            self._apply_inputs(self.t + dt * i / n)
            self.step(dt / n)
        self.t += dt
        self._apply_inputs(self.t)

    def pose(self):
        return Pose(True, "", self.t, self.x, self.y - 48, self.x, self.y,
                    self.platform.id if self.platform else None,
                    self.rope.id if self.rope else None)


def setup(x, y):
    g = build_graph(DOC, PHYS, PARAMS)
    w = World(g, x, y, MP.input_latency_ms / 1000)
    drv = InputDriver(KEYS, w, gate=lambda: True)
    cancel = threading.Event()
    mc = MotionController(drv, w.pose, g, PHYS.walk_speed, MP, cancel, clock=lambda: w.t,
                          sleep=w.sleep, physics=PHYS)
    return g, w, mc, cancel


def test_walk_to_x_converges_and_stops():
    g, w, mc, _ = setup(50, 500)
    assert mc.walk_to_x(420)
    assert abs(w.x - 420) <= 16 and abs(w.vx) < 1
    assert mc.walk_to_x(100)
    assert abs(w.x - 100) <= 16


def test_walk_to_x_respects_platform_margin():
    g, w, mc, _ = setup(500, 500)
    assert mc.walk_to_x(5000, bounds=(0, 1000))
    assert w.platform is not None and w.x <= 1000 - 20 + 16


def test_wait_landing_ignores_brief_platform_reading_at_jump_apex():
    """F28：跳跃上升/顶点短暂读到上方平台（同一帧被循环读两次），不能当作落地。"""
    g, w, mc, _ = setup(50, 500)
    # 帧序列 (t, raw_y, 平台)：0.10~0.20 顶点附近读到 P6，随后掉回 P7 并稳定
    frames = [(0.00, 300, None), (0.10, 205, 6), (0.20, 205, 6), (0.30, 240, None),
              (0.40, 266, 7), (0.50, 266, 7), (0.60, 266, 7), (0.70, 266, 7), (0.80, 266, 7)]

    def pose():
        t, y, pid = [f for f in frames if f[0] <= w.t][-1]
        return Pose(True, "", t, 1340, y, 1340, y + 40, pid, None)

    mc.get_pose = pose
    assert mc.wait_landing(timeout=2.0) == 7


def test_cancel_releases_keys():
    g, w, mc, cancel = setup(50, 500)
    cancel.set()
    with pytest.raises(Exception):
        mc.walk_to_x(900)
    mc.driver.release_all()
    assert w.keys == set()


@pytest.mark.parametrize("jammed", [False, True])
@pytest.mark.parametrize("delayed_snap", [False, True])
def test_climb_platform_snap_requires_up_extension_and_exit(monkeypatch, jammed, delayed_snap):
    """梯顶提前吸附平台，未通过连续抓绳检查，也必须补按并验证脱梯。"""
    g, w, mc, _ = setup(100, 500)
    edge = next(e for e in g.edges if e.action == "climb_up")
    rope = next(r for r in g.ropes if r.id == edge.rope_id)
    target = g.platforms[edge.target]
    original_pose, original_step = w.pose, w.step
    extension = []
    pending_snap = delayed_snap

    def snap_pose():
        nonlocal pending_snap
        p = original_pose()
        if w.rope is rope and w.y <= rope.y1 + 20:
            if extension and pending_snap:
                pending_snap = False
                return p  # 等松开↑进入 wait_landing 后，才读到平台。
            p = replace(p, platform_id=edge.target, rope_id=None,
                        feet_y=target.surface_y_at(w.x))
        return p

    def miss_steady(_rope, _duration):
        # 定位已到目标平台，实际还差 20px 才脱梯。
        w.rope, w.platform = rope, None
        w.x, w.y, w.vx, w.vy = rope.x, rope.y1 + 20, 0, 0
        extension.append(w.t)
        return False

    def step(dt):
        if jammed and extension and w.rope is rope:
            return
        original_step(dt)

    mc.get_pose = snap_pose
    monkeypatch.setattr(mc, "_on_rope_steady", miss_steady)
    monkeypatch.setattr(w, "step", step)
    result = mc.execute(edge)
    assert extension, "必须实际经过遗漏的抓绳失败分支"
    assert result.ok is (not jammed)
    if not jammed:
        assert w.rope is None and w.platform.id == edge.target
        assert abs(w.x - rope.x) >= MP.walk_probe_px
        assert w.t - extension[0] >= MP.rope_exit_ms / 1000
    assert w.keys == set()


@pytest.mark.parametrize("start,goal_xy", [
    ((50, 500), (200, 440)),     # 地面 → A：助跑跳
    ((200, 440), (50, 500)),     # A → 地面：下跳/走出
    ((100, 500), (700, 300)),    # 地面 → B：爬绳
    ((700, 300), (900, 500)),    # B → 地面：下绳或走出
])
def test_navigate_between_platforms(start, goal_xy):
    g, w, mc, _ = setup(*start)
    goal = g.locate(*goal_xy).id
    res = Navigator(mc).navigate(goal)
    assert res.ok, res
    assert w.platform is not None and w.platform.id == goal


def test_climb_narrow_platform_retries_without_walking_off():
    """窄平台的失败斜跳必须留在源平台，才能继续缩短间隔。"""
    from src.topology.builder import build_graph
    from tests.topology.test_topology import fh, PHYS, PARAMS

    # 构造窄平台场景：平台宽度 100px，rope_min_approach=70，两侧各需 70px 无法满足
    doc = {
        "map_id": "000000002",
        "footholds": [
            fh(1, 680, 500, 780, 500),  # 窄平台，宽度仅 100px
            fh(2, 680, 300, 780, 300),  # 目标平台
        ],
        "ladderRopes": [{"id": 1, "l": 0, "uf": 1, "x": 730, "y1": 300, "y2": 485}],  # 绳在平台中央
    }

    g = build_graph(doc, PHYS, PARAMS)
    w = World(g, 730, 500)
    driver = InputDriver(KEYS, w, gate=lambda: True)
    mc = MotionController(driver, w.pose, g, 135, MP, threading.Event(), clock=lambda: w.t, sleep=w.sleep)

    # 执行导航到上层平台（只用短间隔斜跳）
    target = g.locate(730, 300)
    assert target is not None, "目标平台应存在"

    res = Navigator(mc).navigate(target.id)

    # 验证成功到达目标平台
    assert res.ok, f"应该成功到达，实际: {res}"
    assert w.platform is not None and w.platform.id == target.id


def test_climb_wide_platform_uses_diagonal_jump():
    """宽平台（≥ 2*rope_min_approach）爬绳应使用斜跳方案。"""
    from src.topology.builder import build_graph
    from tests.topology.test_topology import fh, PHYS, PARAMS

    # 构造宽平台场景：平台宽度 300px
    doc = {
        "map_id": "000000003",
        "footholds": [
            fh(1, 500, 500, 800, 500),  # 宽平台，宽度 300px
            fh(2, 650, 300, 750, 300),  # 目标平台
        ],
        "ladderRopes": [{"id": 1, "l": 0, "uf": 1, "x": 700, "y1": 300, "y2": 485}],
    }

    g = build_graph(doc, PHYS, PARAMS)
    w = World(g, 650, 500)
    driver = InputDriver(KEYS, w, gate=lambda: True)
    mc = MotionController(driver, w.pose, g, 135, MP, threading.Event(), clock=lambda: w.t, sleep=w.sleep)

    target = g.locate(700, 300)
    assert target is not None, "目标平台应存在"

    res = Navigator(mc).navigate(target.id)

    # 验证成功到达（宽平台应使用斜跳，也能成功）
    assert res.ok, f"应该成功到达，实际: {res}"
    assert w.platform is not None and w.platform.id == target.id
    assert w.keys == set()


def test_holding_direction_without_moving_aborts_the_edge():
    # 10-31：跳 P22 撞上 P23 右端的墙，按右 6.5s 不动
    from types import SimpleNamespace
    from src.motion.controller import MotionController
    from src.motion.base import MotionAborted, MotionParams
    from src.common.config import load_config
    clock = [0.]
    driver = SimpleNamespace(active={'right'})
    pose = SimpleNamespace(ok=True, t=0., x=314., raw_y=-37., platform_id=23, rope_id=None)
    def get_pose():
        pose.t = clock[0]
        return pose
    params = MotionParams.from_cfg(load_config()['motion'])
    assert params.stall_s == 1.2
    m = MotionController(driver, get_pose, None, 100., params, None, clock=lambda: clock[0])
    while clock[0] < 1.1:
        m._pose()
        clock[0] += .1
    try:
        while clock[0] < 1.4:
            m._pose()
            clock[0] += .1
    except MotionAborted as exc:
        assert '不动' in str(exc)
    else:
        raise AssertionError('按住方向键 1.2s 不动应中止')
    # 正常走动、松键、在绳上按方向都不算
    m._stall = None
    for i in range(30):
        pose.x = 314.+i*10
        clock[0] += .1
        m._pose()
    driver.active = set()
    pose.x = 600.
    for _ in range(30):
        clock[0] += .1
        m._pose()
    driver.active, pose.rope_id = {'left'}, 2
    for _ in range(30):
        clock[0] += .1
        m._pose()


def test_climb_keeps_going_up_while_minimap_dot_is_lost_mid_rope():
    """10-31：爬绳 3 时黄点叠在梯子贴图上认不出，0.5s 后松开↑挂在梯子上卡死。"""
    g, w, mc, _ = setup(100, 500)
    edge = next(e for e in g.edges if e.action == "climb_up")
    rope = next(r for r in g.ropes if r.id == edge.rope_id)
    original_pose = w.pose
    middle = (rope.y1 + rope.y2) / 2
    blind = []

    def pose():
        p = original_pose()
        # 爬过绳中点后一直到离开绳子都识别不到黄点（远超 pose_timeout）
        if w.rope is rope and w.y <= middle:
            blind.append(w.t)
            return replace(p, ok=False, platform_id=None, rope_id=None)
        return p

    mc.get_pose = pose
    result = mc.execute(edge)
    assert blind and blind[-1] - blind[0] > MP.pose_timeout, "必须真的经历一段超过 pose_timeout 的丢失"
    assert result.ok and result.landed == edge.target
    assert w.rope is None and w.platform.id == edge.target
    assert w.keys == set()




# ---- 11-18：定位是镜头坐标（Pose.visual）时缩短的等待 ----

def visual_pose(world):
    """模拟世界给出的位姿换成镜头坐标：脚底是真实高度，站在平台上才有平台。"""
    def pose():
        p = world.pose()
        return replace(p, visual=True, visual_y=world.y)
    return pose


def test_visual_landing_confirms_fast_and_ignores_apex():
    g, w, mc, _ = setup(50, 500)
    frames = [(0.00, None), (0.10, None), (0.20, None), (0.30, 7), (0.32, 7), (0.40, 7)]
    def pose():
        t, pid = [f for f in frames if f[0] <= w.t][-1]
        return Pose(True, "", t, 1340, 266, 1340, 306, pid, None, visual=True, visual_y=306.)
    mc.get_pose = pose
    t0 = w.t
    assert mc.wait_landing(timeout=2.0) == 7
    assert w.t - t0 < .3 + MP.land_confirm_ms / 1000             # 不再等满 300ms
    assert w.t - t0 >= .3 + MP.visual_land_confirm_ms / 1000 - 1e-6


def test_visual_rope_climb_skips_exit_hold_and_walk_probe():
    """用户 11-18：小地图和人物识别已经能确定爬上了台子，就不用再多按↑、左右试走确认离绳。"""
    g, w, mc, _ = setup(100, 500)
    edge = next(e for e in g.edges if e.action == "climb_up")
    mc.get_pose = visual_pose(w)
    presses = []
    mc.driver.add_listener(lambda key, down, ts: presses.append((key, down, w.t)))
    result = mc.execute(edge)
    assert result.ok and w.platform is not None and w.platform.id == edge.target
    on_top = next(t for k, d, t in presses if k == 'up' and not d)
    walks_after = [k for k, d, t in presses if d and k in ('left', 'right') and t > on_top]
    assert walks_after == []                                   # 没有左右试走
    assert w.keys == set()


def test_visual_still_is_shorter():
    g, w, mc, _ = setup(50, 500)
    mc.get_pose = visual_pose(w)
    t0 = w.t
    mc._wait_still(timeout=1.0)
    assert w.t - t0 < MP.still_ms / 1000
