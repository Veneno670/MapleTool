"""MotionController：闭环执行单条动作边，并用定位结果验证（设计 05 §4，参数为 M3 实测）。

所有动作在控制台进程内运行（需要低延迟读取定位），只通过 InputDriver 发逻辑键；
取消事件（急停）在每个循环检查，任何退出路径都会松开本动作按下的键。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from src.input.input_driver import InputBlocked, InputDriver
from src.topology.model import Edge, TopologyGraph


class MotionAborted(RuntimeError):
    pass


@dataclass(frozen=True)
class MotionParams:
    loop_hz: float
    walk_tolerance: float
    min_tolerance: float
    brake_distance: float
    pulse_on_ms: float
    pulse_off_ms: float
    settle_ms: float
    edge_margin: float
    pre_run_ms: float
    rope_align_tolerance: float
    climb_timeout: float
    land_timeout: float
    rope_approach: float
    rope_run_ms: float
    rope_cross_ms: float
    climb_attempts: float
    pose_timeout: float

    @classmethod
    def from_cfg(cls, c: dict) -> MotionParams:
        return cls(**{k: float(c[k]) for k in cls.__dataclass_fields__})


@dataclass
class EdgeResult:
    ok: bool
    edge_id: int
    action: str
    landed: int | None
    reason: str = ""
    elapsed: float = 0.0
    samples: list = field(default_factory=list)


class MotionController:
    def __init__(self, driver: InputDriver, get_pose: Callable, graph: TopologyGraph,
                 walk_speed: float, params: MotionParams, cancel,
                 climb_speed: float = 100.0,
                 clock: Callable[[], float] = time.perf_counter,
                 sleep: Callable[[float], None] = time.sleep):
        self.driver = driver
        self.get_pose = get_pose
        self.graph = graph
        self.walk_speed = walk_speed
        self.climb_speed = climb_speed
        self.p = params
        self.cancel = cancel
        self.clock = clock
        self.sleep = sleep
        self.samples: list = []

    # ---- 基础 ----
    def _tick(self) -> None:
        if self.cancel.is_set():
            raise MotionAborted("急停")
        self.sleep(1.0 / self.p.loop_hz)

    def _pose(self):
        """最新有效定位；超时无定位抛出。"""
        t0 = self.clock()
        while True:
            pose = self.get_pose()
            if pose is not None and pose.ok and self.clock() - pose.t <= self.p.pose_timeout:
                if not self.samples or self.clock() - self.samples[-1][0] >= 0.1:
                    self.samples.append((round(self.clock(), 3), round(pose.x, 1),
                                         round(pose.raw_y, 1), pose.platform_id, pose.rope_id,
                                         ",".join(sorted(self.driver.active))))
                return pose
            if self.clock() - t0 > self.p.pose_timeout:
                raise MotionAborted("定位丢失")
            self._tick()

    def _tap(self, key: str, hold_s: float) -> None:
        self.driver.key_down(key)
        try:
            self.sleep(hold_s)
        finally:
            self.driver.key_up(key)

    def _release(self, *keys: str) -> None:
        for k in keys:
            if k in self.driver.active:
                self.driver.key_up(k)

    def wait_landing(self, timeout: float | None = None, exclude: int | None = None) -> int | None:
        """等到连续两次读到站在平台上（且不是 exclude），返回平台 id。"""
        t0, hits, last = self.clock(), 0, None
        while self.clock() - t0 < (timeout or self.p.land_timeout):
            pose = self._pose()
            pid = pose.platform_id
            if pid is not None and pid != exclude:
                hits = hits + 1 if pid == last else 1
                last = pid
                if hits >= 2:
                    return pid
            else:
                hits, last = 0, None
            self._tick()
        pose = self._pose()
        return pose.platform_id

    # ---- 走位 ----
    def walk_to_x(self, target: float, tolerance: float | None = None,
                  bounds: tuple[float, float] | None = None, timeout: float | None = None,
                  keep_direction: bool = False) -> bool:
        # 点按最小步长 ≈10~16px，容差过小会在目标附近来回振荡（F26）
        tol = max(self.p.min_tolerance, self.p.walk_tolerance if tolerance is None else tolerance)
        if bounds is not None:
            lo, hi = bounds[0] + self.p.edge_margin, bounds[1] - self.p.edge_margin
            target = min(max(target, lo), hi) if lo <= hi else (bounds[0] + bounds[1]) / 2
        start = self._pose().x
        limit = timeout or (abs(target - start) / self.walk_speed * 1.6 + 2.0)
        t0 = self.clock()
        try:
            while self.clock() - t0 < limit:
                x = self._pose().x
                dx = target - x
                if abs(dx) <= tol:
                    if not keep_direction:
                        self._release("left", "right")
                        self.sleep(self.p.settle_ms / 1000)
                    return True
                key, other = ("right", "left") if dx > 0 else ("left", "right")
                self._release(other)
                if abs(dx) > self.p.brake_distance + tol:
                    if key not in self.driver.active:
                        self.driver.key_down(key)
                    self._tick()
                else:  # 接近目标：点按，抵消松键滑行
                    self._release(key)
                    self.driver.key_down(key)
                    self.sleep(self.p.pulse_on_ms / 1000)
                    self.driver.key_up(key)
                    self.sleep(self.p.pulse_off_ms / 1000)
            return False
        finally:
            if not keep_direction:
                self._release("left", "right")

    # ---- 动作边 ----
    def execute(self, edge: Edge) -> EdgeResult:
        self.samples = []
        t0 = self.clock()
        try:
            handler = {"walk_off": self._walk_off, "down_jump": self._down_jump,
                       "jump": self._jump, "climb_up": self._climb,
                       "climb_down": self._climb}[edge.action]
            landed, reason = handler(edge)
            ok = landed == edge.target
            if not ok and not reason:
                reason = f"落在 P{landed}，目标 P{edge.target}"
        except (MotionAborted, InputBlocked) as exc:
            landed, ok, reason = None, False, str(exc)
        finally:
            self.driver.release_all()
        return EdgeResult(ok, edge.id, edge.action, landed, reason,
                          round(self.clock() - t0, 3), self.samples)

    def _src_bounds(self, edge: Edge) -> tuple[float, float]:
        p = self.graph.platforms[edge.source]
        return (p.x_min, p.x_max)

    def _jump(self, edge: Edge):
        key = edge.direction
        lo, hi = edge.takeoff
        # 起跳前先助跑 pre_run：有效起点区间整体向反方向平移助跑距离
        run = self.walk_speed * self.p.pre_run_ms / 1000
        shift = -run if key == "right" else run
        a, b = lo + shift, hi + shift
        x = self._pose().x
        if not a <= x <= b:
            inner = 4.0                                 # 走进区间内侧一点
            target = a + inner if x < a else b - inner
            tol = max(self.p.walk_tolerance, min(12.0, (b - a) / 2))
            if not self.walk_to_x(target, tolerance=tol):
                return None, "走不到起跳点"
        self.driver.key_down(key)
        self.sleep(self.p.pre_run_ms / 1000)
        self._tap("jump", 0.08)
        landed = self.wait_landing(timeout=edge.cost + 1.5, exclude=None)
        # 起跳后最初几帧仍可能读到源平台：确认真正离开再落地
        if landed == edge.source and edge.target != edge.source:
            landed = self.wait_landing(timeout=1.0, exclude=edge.source) or landed
        self._release(key)
        return landed, ""

    def _walk_off(self, edge: Edge):
        key = edge.direction
        exit_x = edge.takeoff[1] if key == "right" else edge.takeoff[0]
        if not self.walk_to_x(exit_x - (15 if key == "right" else -15), tolerance=10):
            return None, "走不到平台端点"
        self.driver.key_down(key)
        t0 = self.clock()
        while self._pose().platform_id == edge.source:          # 走出端点
            if self.clock() - t0 > 2.0:
                return edge.source, "走不出平台（可能有墙）"
            self._tick()
        landed = self.wait_landing(timeout=edge.cost + 2.0, exclude=edge.source)
        self._release(key)
        return landed, ""

    def _down_jump(self, edge: Edge):
        x = self._pose().x
        lo, hi = edge.takeoff
        if not self.walk_to_x(min(max(x, lo + 5), hi - 5), tolerance=8):
            return None, "走不到下跳区间"
        self.driver.key_down("down")
        self.sleep(0.06)
        self._tap("jump", 0.1)
        self.sleep(0.25)
        self._release("down")
        return self.wait_landing(timeout=edge.cost + 1.5, exclude=edge.source), ""

    def _climb(self, edge: Edge):
        rope = next(r for r in self.graph.ropes if r.id == edge.rope_id)
        if edge.action == "climb_up":
            return self._climb_up(edge, rope)
        return self._climb_down(edge, rope)

    def _hold_until_platform(self, key: str, rope, target: int):
        """已在绳上：按住方向直到站上平台（顶端自动出绳 / 底端落地）。"""
        length = abs(rope.y2 - rope.y1)
        t0 = self.clock()
        while self.clock() - t0 < length / self.climb_speed + self.p.climb_timeout:
            pose = self._pose()
            if pose.rope_id is None and pose.platform_id is not None:
                break
            self._tick()
        self._release(key)
        return self.wait_landing(timeout=1.5)

    def _on_rope_steady(self, rope, duration: float) -> bool:
        """持续 duration 秒都在该绳上（横跳路过的不会这么久停在绳 x）。"""
        t0 = self.clock()
        while self.clock() - t0 < duration:
            if self._pose().rope_id != rope.id:
                return False
            self._tick()
        return True

    def _climb_up(self, edge: Edge, rope):
        """F24：斜跳抓绳——助跑后按住↑+跳，抛物线穿过绳 x 时抓住。不依赖精确对准。"""
        lo, hi = self._src_bounds(edge)
        lo, hi = lo + self.p.edge_margin, hi - self.p.edge_margin
        x = self._pose().x
        first = -1 if x < rope.x else 1
        sides = [s for s in (first, -first) if lo <= rope.x + s * self.p.rope_approach <= hi]
        if not sides:
            return None, "绳两侧都没有助跑空间"
        for attempt in range(int(self.p.climb_attempts)):
            side = sides[attempt % len(sides)]
            start = rope.x + side * self.p.rope_approach
            if not self.walk_to_x(start, tolerance=12, bounds=self._src_bounds(edge)):
                continue
            key = "left" if side > 0 else "right"
            self.driver.key_down(key)
            self.sleep(self.p.rope_run_ms / 1000)
            self.driver.key_down("up")
            self._tap("jump", 0.08)
            self.sleep(self.p.rope_cross_ms / 1000)
            self._release(key)
            if self._on_rope_steady(rope, 0.3):
                return self._hold_until_platform("up", rope, edge.target), ""
            self._release("up")
            landed = self.wait_landing()
            if landed != edge.source:
                return landed, "抓绳失败并落到其他平台"
        return edge.source, "多次斜跳仍未抓住绳梯"

    def _climb_down(self, edge: Edge, rope):
        """对准后按↓抓绳下爬。小地图精度 ±8、最小点按位移 ≈10~16px（F25），
        所以按「原位 → 右一步 → 左一步 → 右两步 → 左两步」逐次试抓。"""
        if not self.walk_to_x(rope.x, tolerance=self.p.rope_align_tolerance):
            return None, "无法对准绳梯"
        pos = 0
        for target in (0, 1, -1, 2, -2):        # 以「点按步」为单位的试抓位置
            while pos != target:
                step = 1 if target > pos else -1
                self._tap("right" if step > 0 else "left", self.p.pulse_on_ms / 1000)
                self.sleep(self.p.settle_ms / 1000)
                pos += step
            if self._pose().platform_id != edge.source:
                return self._pose().platform_id, "试抓时离开了平台"
            self.driver.key_down("down")
            t0 = self.clock()
            while self.clock() - t0 < 0.35:
                if self._pose().rope_id == rope.id:
                    return self._hold_until_platform("down", rope, edge.target), ""
                self._tick()
            self._release("down")
        return edge.source, "多次对准仍未抓住绳梯"
