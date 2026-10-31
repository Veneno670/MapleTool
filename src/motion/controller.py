"""MotionController：闭环执行单条动作边，并用定位结果验证（设计 05 §4，参数为 M3 实测）。

所有动作在控制台进程内运行（需要低延迟读取定位），只通过 InputDriver 发逻辑键；
取消事件（急停）在每个循环检查，任何退出路径都会松开本动作按下的键。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from src.input.input_driver import InputBlocked, InputDriver
from src.topology.builder import Physics
from src.topology.model import Edge, TopologyGraph
from src.motion.preflight import before_ground_move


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
    rope_min_approach: float
    rope_run_ms: float
    rope_cross_ms: float
    climb_attempts: float
    pose_timeout: float
    rope_exit_ms: float
    walk_probe_px: float
    rope_clear_px: float
    land_confirm_ms: float
    takeoff_edge_px: float
    still_ms: float
    release_margin: float
    release_lead_ms: float
    leave_ms: float
    rope_extreme_distance: float = 50
    rope_extreme_run_ms: float = 125
    rope_extreme_retry_run_ms: float = 100
    rope_short_run_ms: float = 150
    rope_walk_probe_ms: float = 200
    input_latency_ms: float = 0  # 发键到游戏内生效的延迟；与定位滞后 release_lead_ms 叠加做前瞻
    # 按住左/右却不动（撞墙、卡台阶）超过 stall_s 即中止本边，交给导航给该边加惩罚重新规划；0=不检测
    stall_s: float = 0
    stall_px: float = 6
    stall_cast_s: float = 0.8    # 施法定身：攻击键松开后这么久内不计卡住（技能动作约 0.6s + 输入延迟）

    @classmethod
    def from_cfg(cls, c: dict) -> MotionParams:
        return cls(**{k: float(c[k]) for k in cls.__dataclass_fields__ if k in c})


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
                 sleep: Callable[[float], None] = time.sleep,
                 narrow_jump_runup: bool = True,
                 physics: Physics | None = None):
        self.driver = driver
        self.phys = physics
        self.get_pose = get_pose
        self.graph = graph
        self.walk_speed = walk_speed
        self.climb_speed = climb_speed
        self.p = params
        self.cancel = cancel
        self.clock = clock
        self.sleep = sleep
        self.narrow_jump_runup = narrow_jump_runup
        self.samples: list = []
        self._stall = None      # (按住的方向键, 起点 x, 起始时刻)
        self._narrow_retries: dict[int, int] = {}
        self._narrow_retry_limits: dict[int, int] = {}

    def reset_narrow_retries(self) -> None:
        """每次导航开始/结束清空；掉到别的平台再回来时保留本次导航的档位。"""
        self._narrow_retries.clear()
        self._narrow_retry_limits.clear()

    def narrow_retries_remaining(self, edge: Edge) -> int | None:
        completed = self._narrow_retries.get(edge.id)
        return None if completed is None else max(0, self._narrow_retry_limits[edge.id] - completed)

    # ---- 基础 ----
    def _lead(self) -> float:
        """松键前瞻距离：定位滞后 + 发键生效延迟期间以走速移动的距离。"""
        return self.walk_speed * (self.p.release_lead_ms + self.p.input_latency_ms) / 1000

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
                self._check_stall(pose)
                return pose
            if self.clock() - t0 > self.p.pose_timeout:
                raise MotionAborted("定位丢失")
            self._tick()

    def _pose_if_fresh(self):
        """本拍有可用定位就返回（并照常记录轨迹），没有就返回 None，不等待、不中止。"""
        pose = self.get_pose()
        if pose is None or not pose.ok or self.clock() - pose.t > self.p.pose_timeout:
            return None
        return self._pose()

    def _check_stall(self, pose) -> None:
        """10-31：跳 P22 撞上 P23 右端的墙，按右 6.5s 不动。绳上按方向是正常操作，不算。"""
        held = tuple(sorted({"left", "right"} & self.driver.active))
        now = self.clock()
        # 10-31 长测：扫荡边走边打，施法动作期间人物定身但方向键仍按着，被误判 30 次。
        # 按着方向/跳跃以外的键（攻击/技能）及松开后一个施法动作时长内都不计时。
        if self.driver.active - {"left", "right", "up", "down", "jump"}:
            self._casting_until = now + self.p.stall_cast_s
        if (not self.p.stall_s or not held or pose.rope_id is not None
                or now < getattr(self, "_casting_until", 0.)):
            self._stall = None
            return
        if self._stall is None or self._stall[0] != held or abs(pose.x - self._stall[1]) > self.p.stall_px:
            self._stall = (held, pose.x, now)
        elif now - self._stall[2] >= self.p.stall_s:
            self._stall = None
            raise MotionAborted(f"按住{'/'.join(held)} {self.p.stall_s:.1f}s 不动（撞墙或卡住）")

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
        """等到同一平台、同一纵向读数持续 land_confirm_ms（且不是 exclude），返回平台 id。
        F28：视觉 ≈25fps 而循环 60Hz，同一帧会被数两次；从 P7 起跳上升/顶点经过 P6 表面高度时
        也会读到 P6。所以按帧时间计时，并要求纵向读数不变（跳跃顶点在一个量化格内最多 ≈0.25s）。"""
        t0, last, start = self.clock(), None, None
        while self.clock() - t0 < (timeout or self.p.land_timeout):
            pose = self._pose()
            pid = pose.platform_id
            if pid is not None and pid != exclude:
                key = (pid, round(pose.raw_y))
                if key != last:
                    last, start = key, pose.t
                elif pose.t - start >= self.p.land_confirm_ms / 1000:
                    return pid
            else:
                last = None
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
                    if key in self.driver.active:       # 刚从满速松键：先等滑行结束再看还差多少
                        self._release(key)
                        self._wait_still(timeout=0.8)
                        continue
                    self.driver.key_down(key)
                    self.sleep(self.p.pulse_on_ms / 1000)
                    self.driver.key_up(key)
                    # F31：定位滞后 ≈100ms，按固定间隔连续点按会用旧读数多按 1~2 下而冲过头
                    self._wait_still(timeout=0.6)
            return False
        finally:
            if not keep_direction:
                self._release("left", "right")

    # ---- 动作边 ----
    def _ground_preflight(self, source):
        if before_ground_move(source):
            pose = self._pose()
            if pose.platform_id != source or pose.rope_id is not None:
                raise MotionAborted('清怪后源平台已改变')
            return True
        return False

    def execute(self, edge: Edge) -> EdgeResult:
        self.samples = []
        t0 = self.clock()
        try:
            self._ground_preflight(edge.source)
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

    def _wait_still(self, timeout: float = 1.0) -> float:
        """等到 x 在 still_ms 内变化 < 2px（松键滑行结束），返回停稳后的 x。"""
        t0 = self.clock()
        pose = self._pose()
        ref_x, ref_t = pose.x, pose.t
        while self.clock() - t0 < timeout:
            pose = self._pose()
            if abs(pose.x - ref_x) >= 2.0:
                ref_x, ref_t = pose.x, pose.t
            elif pose.t - ref_t >= self.p.still_ms / 1000:
                break
            self._tick()
        return pose.x

    def _src_bounds(self, edge: Edge) -> tuple[float, float]:
        p = self.graph.platforms[edge.source]
        return (p.x_min, p.x_max)

    def _jump(self, edge: Edge):
        key = edge.direction
        lo, hi = edge.takeoff
        # 起跳前按方向键 pre_run_ms：方向与跳跃键经过同样的输入延迟，助跑位移按客户端地面加速度计算
        run_px = self.phys.walk_distance(self.p.pre_run_ms / 1000) if self.phys else 0.0
        shift = -run_px if key == "right" else run_px
        a, b = lo + shift, hi + shift
        # F29：满速走位 + 识别延迟 + 滑行会冲过头几十 px；停稳后必须确认仍在起跳区间内
        # 区间可能只有 8px 宽（< 点按步长）：两侧各放宽 4px，落点余量 land_margin 足以吸收
        a, b = a - 4, b + 4
        # F30：起跳方向一侧离源平台端点至少 takeoff_edge_px，否则助跑+按键延迟会先走出平台
        src = self.graph.platforms[edge.source]
        if key == "right":
            b = min(b, src.x_max - self.p.takeoff_edge_px)
        else:
            a = max(a, src.x_min + self.p.takeoff_edge_px)
        if a > b:
            return None, "起跳区间离平台端点太近"
        if self._pose().platform_id != edge.source:
            return None, "起跳源平台已改变"
        running = self.narrow_jump_runup and b-a < self.p.min_tolerance
        if running:
            reason = self._narrow_jump_approach(edge, a, b)
            if reason:
                return None, reason
        else:
            for _ in range(3):
                # F30：松键后滑行 ≈30px 持续 ≈0.3s；未停稳时读到的 x 会继续变，助跑位移也是满速 16px
                x = self._wait_still()
                if self._ground_preflight(edge.source):
                    x = self._wait_still()
                if a <= x <= b:
                    break
                # F32：walk_to_x 容差下限 8，窗口窄时「距中点 ≤8」仍可能在窗口外 → 永远判为已到位。
                # 目标改为从越界一侧往回退一个容差：从越界侧接近时，一进入 goal±m 就停，第一个停点 ≤ b（或 ≥ a）。
                # 窗口窄于 2m 时可能越过另一端，下一轮从另一侧再来
                m = self.p.min_tolerance
                goal = b - m if x > b else a + m
                self.walk_to_x(goal, tolerance=m)
            else:
                if not a <= self._wait_still() <= b:
                    return None, "走不到起跳点"
        self.driver.key_down(key)
        if not running:
            self.sleep(self.p.pre_run_ms / 1000)
        self._tap("jump", 0.08)
        self._hold_until_over(key, edge, timeout=edge.cost + 1.5, after=self.p.leave_ms / 1000)
        landed = self.wait_landing(timeout=1.5, exclude=None)
        # 起跳后最初几帧仍可能读到源平台：确认真正离开再落地
        if landed == edge.source and edge.target != edge.source:
            landed = self.wait_landing(timeout=1.0, exclude=edge.source) or landed
        return landed, ""

    def _narrow_jump_approach(self, edge: Edge, a: float, b: float) -> str:
        """窄窗口用连续助跑触发；窗口空、起点改变或错过安全端点时退出。"""
        sign = 1 if edge.direction == 'right' else -1
        entry, safe_end = (a, b) if sign == 1 else (b, a)
        run_px = max(self.p.brake_distance+2*self.p.min_tolerance,
                     self.walk_speed*self.p.pre_run_ms/1000+2*self.p.min_tolerance)
        if not self.walk_to_x(entry-sign*run_px, tolerance=self.p.min_tolerance,
                              bounds=self._src_bounds(edge)):
            return '走不到窄窗口助跑起点'
        self._wait_still()
        self._ground_preflight(edge.source)
        pose = self._pose()
        if pose.platform_id != edge.source or pose.rope_id is not None:
            return '起跳源平台已改变'
        # 控制循环的下一步距离作前瞻，避免两个相邻观测跳过整个亚像素窗口；
        # 跳跃键生效前仍以走速前进 input_latency_ms。
        trigger = entry-sign*self.walk_speed*(1/self.p.loop_hz+self.p.input_latency_ms/1000)
        limit = abs(entry-pose.x)/self.walk_speed*1.6+2.
        start = self.clock()
        self.driver.key_down(edge.direction)
        while self.clock()-start < limit:
            pose = self._pose()
            if pose.platform_id != edge.source or pose.rope_id is not None:
                return '窄窗口助跑离开源平台'
            # latest.x对应该视觉帧；仅在本段持续持方向时补偿帧龄，不重复计入起步前时间。
            age = max(0., min(self.clock()-pose.t, self.clock()-start))
            current_x = pose.x+sign*self.walk_speed*age
            if sign*(current_x-safe_end) > 0:
                return '错过窄窗口安全起跳点'
            if (sign*(current_x-trigger) >= 0
                    and self.clock()-start >= self.p.pre_run_ms/1000):
                return ''
            self._tick()
        return '窄窗口助跑受阻'

    def _hold_until_over(self, key: str, edge: Edge, timeout: float, after: float) -> None:
        """沿规划方向飞行，在下降接近目标表面时释放方向输入。

        客户端空中松键仍保留惯性：不能仅凭横坐标就假定会竖直落下。
        此处只结束方向输入，不保证刹停；实际着陆仍由 wait_landing 验证。
        """
        tgt = self.graph.platforms[edge.target]
        m = min(self.p.release_margin, (tgt.x_max - tgt.x_min) / 2)
        land = (edge.landing[0] + edge.landing[1]) / 2
        release_x = min(max(land, tgt.x_min + m), tgt.x_max - m)
        sign = 1 if key == "right" else -1
        lead = self._lead()
        t0 = self.clock()
        last_y = None
        try:
            while self.clock() - t0 < timeout:
                pose = self._pose()
                sy = tgt.surface_y_at(pose.x)
                descending = last_y is not None and pose.raw_y >= last_y
                vertical_margin = pose.step[1] / 2 if pose.step else 0.0
                near_surface = (sy is not None and pose.feet_y >= sy - vertical_margin
                                and descending)
                # 已越过目标也应结束输入；松键不会消除惯性，后续报告真实落点。
                passed_target = pose.x > tgt.x_max if sign > 0 else pose.x < tgt.x_min
                if (self.clock() - t0 >= after and pose.platform_id != edge.source
                        and (near_surface or passed_target)
                        and sign * (pose.x + sign * lead - release_x) >= 0):
                    return
                last_y = pose.raw_y
                self._tick()
        finally:
            self._release(key)

    def _walk_off(self, edge: Edge):
        key = edge.direction
        exit_x = edge.takeoff[1] if key == "right" else edge.takeoff[0]
        if not self.walk_to_x(exit_x - (15 if key == "right" else -15), tolerance=10):
            return None, "走不到平台端点"
        if self._ground_preflight(edge.source):
            if not self.walk_to_x(exit_x - (15 if key == 'right' else -15), tolerance=10):
                return None, '清怪后走不到平台端点'
        self.driver.key_down(key)
        t0 = self.clock()
        while self._pose().platform_id == edge.source:          # 走出端点
            if self.clock() - t0 > 2.0:
                return edge.source, "走不出平台（可能有墙）"
            self._tick()
        self._hold_until_over(key, edge, timeout=edge.cost + 2.0, after=0.0)
        landed = self.wait_landing(timeout=1.5, exclude=edge.source)
        return landed, ""

    def _clear_of_ropes(self, x: float, lo: float, hi: float, platform: int) -> float:
        """F27：在绳顶按↓+跳会抓住绳挂在顶端而不是下跳。下跳点尽量避开该平台上的绳顶。"""
        surface = self.graph.platforms[platform]
        tops = [r.x for r in self.graph.ropes
                if (sy := surface.surface_y_at(r.x)) is not None and abs(r.y1 - sy) <= 20]
        gap = self.p.rope_clear_px
        if all(abs(x - t) > gap for t in tops):
            return x
        cands = [c for t in tops for c in (t - gap - 4, t + gap + 4)
                 if lo <= c <= hi and all(abs(c - u) > gap for u in tops)]
        return min(cands, key=lambda c: abs(c - x)) if cands else x

    def _down_jump(self, edge: Edge):
        x = self._pose().x
        lo, hi = edge.takeoff
        target = self._clear_of_ropes(min(max(x, lo + 5), hi - 5), lo + 5, hi - 5, edge.source)
        if not self.walk_to_x(target, tolerance=8):
            return None, "走不到下跳区间"
        if self._ground_preflight(edge.source):
            if not self.walk_to_x(target, tolerance=8):
                return None, '清怪后走不到下跳区间'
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
            # 10-31：爬绳 3 时黄点叠在梯子贴图上认不出，0.5s 后「定位丢失」松开↑，人物挂在梯子上卡死。
            # 已经在绳上，继续按住方向只会到顶出绳/到底落地，所以暂时没有定位也照爬，直到读到平台或超时。
            pose = self._pose_if_fresh()
            if pose is not None and pose.rope_id is None and pose.platform_id is not None:
                break
            self._tick()
        if key == "up":
            # F27：挂在绳最上一格与站在平台上，小地图读数完全相同（量化 16）。
            # 读到平台后继续按住↑，确保真正爬出绳顶
            self.sleep(self.p.rope_exit_ms / 1000)
        self._release(key)
        landed = self.wait_landing(timeout=1.5)
        if key == "up" and landed is not None and not self._can_walk():
            self.driver.key_down("up")                  # 仍挂在绳上：再爬一次
            self.sleep(self.p.rope_exit_ms / 1000)
            self._release("up")
            if not self._can_walk():
                return None
            landed = self._pose().platform_id
        return landed

    def _can_walk(self) -> bool:
        """在当前平台安全区内短走，克服起步延迟/量化；挂绳时仍不能横移。"""
        initial = self._pose()
        platform = self.graph.platforms.get(initial.platform_id)
        if platform is None or initial.rope_id is not None:
            return False
        lo, hi = platform.x_min + self.p.edge_margin, platform.x_max - self.p.edge_margin
        if lo >= hi:
            return False
        x0 = initial.x
        # 从静止起步：输入延迟期间不移动，只补偿定位滞后
        lead = self.walk_speed * self.p.release_lead_ms / 1000
        directions = sorted((("right", 1, hi-x0), ("left", -1, x0-lo)),
                            key=lambda item: item[2], reverse=True)
        for key, sign, _ in directions:
            pose = self._pose()
            if pose.platform_id != initial.platform_id or pose.rope_id is not None:
                return False
            predicted_x = pose.x + sign * lead
            if not lo < predicted_x < hi:
                continue
            self.driver.key_down(key)
            t0 = self.clock()
            try:
                while self.clock() - t0 < self.p.rope_walk_probe_ms / 1000:
                    pose = self._pose()
                    if pose.platform_id != initial.platform_id or pose.rope_id is not None:
                        return False
                    predicted_x = pose.x + sign * lead
                    if (abs(pose.x-x0) >= self.p.walk_probe_px
                            or predicted_x <= lo or predicted_x >= hi):
                        break
                    self._tick()
            finally:
                self._release(key)
            self.sleep(self.p.settle_ms / 1000)
            pose = self._pose()
            if pose.platform_id != initial.platform_id or pose.rope_id is not None:
                return False
            if abs(pose.x-x0) >= self.p.walk_probe_px:
                return True
        return False

    def _on_rope_steady(self, rope, duration: float) -> bool:
        """持续 duration 秒都在该绳上（横跳路过的不会这么久停在绳 x）。"""
        t0 = self.clock()
        while self.clock() - t0 < duration:
            if self._pose().rope_id != rope.id:
                return False
            self._tick()
        return True

    def _climb_up(self, edge: Edge, rope):
        """F24：斜跳抓绳——助跑后按住↑+跳，抛物线穿过绳 x 时抓住。不依赖精确对准。
        极窄平台：依次缩短助跑间隔，次数耗尽后返回失败。"""
        lo, hi = self._src_bounds(edge)
        lo, hi = lo + self.p.edge_margin, hi - self.p.edge_margin
        x = self._pose().x
        first = -1 if x < rope.x else 1
        # F36：R14 对照实验——离绳 50px 0/4、60px 2/4、≥70px 全部抓住。理想 rope_approach，
        # 空间不够时钳到平台内，但不得小于 rope_min_approach
        starts, short_starts = {}, {}
        for s in (first, -first):
            if lo > hi:
                break
            ideal_start = rope.x + s * self.p.rope_approach
            # 检查理想起点钳制到平台内后，是否仍满足最小助跑距离
            clamped_start = min(max(ideal_start, lo), hi)
            actual_distance = abs(clamped_start - rope.x)
            if (clamped_start - rope.x) * s > 0:
                short_starts[s] = clamped_start
                if actual_distance >= self.p.rope_min_approach:
                    starts[s] = clamped_start
        if starts:
            return self._climb_up_diagonal(edge, rope, starts, self.p.rope_run_ms)
        # 只有两侧都达不到常规最小距离时才启用短间隔策略。
        # 优先使用空间更大的一侧；失败时交替尝试另一侧。
        short_starts = dict(sorted(short_starts.items(),
                                   key=lambda item: abs(item[1] - rope.x), reverse=True))
        if short_starts:
            available_distance = max(abs(start - rope.x) for start in short_starts.values())
            if available_distance < self.p.rope_extreme_distance:
                runs = (self.p.rope_extreme_run_ms, self.p.rope_extreme_retry_run_ms)
            else:
                # 50~70px 用150ms，不交替使用不足50px的另一侧。
                runs = (self.p.rope_short_run_ms,)
                short_starts = {s: start for s, start in short_starts.items()
                                if abs(start - rope.x) >= self.p.rope_extreme_distance}
            # 在绳附近结束横移，而不是一直走到窄台另一端；给定位误差和落地滑行留余量。
            cross_margin = 2 * self.p.min_tolerance
            cross_bounds = (max(lo, rope.x - cross_margin), min(hi, rope.x + cross_margin))
            attempts = int(self.p.climb_attempts)
            self._narrow_retries.setdefault(edge.id, 0)
            self._narrow_retry_limits[edge.id] = len(runs) * attempts
            for stage, run_ms in enumerate(runs):
                base = stage * attempts
                offset = max(0, self._narrow_retries[edge.id] - base)
                if offset >= attempts:
                    continue
                landed, reason = self._climb_up_diagonal(edge, rope, short_starts, run_ms,
                                                        cross_bounds=cross_bounds,
                                                        attempt_start=offset, retry_base=base)
                if landed != edge.source or reason != "多次斜跳仍未抓住绳梯":
                    return landed, reason
            return edge.source, "斜跳抓绳重试已耗尽"
        return edge.source, "没有安全的斜跳起点"

    def _climb_up_diagonal(self, edge: Edge, rope, starts: dict, run_ms: float,
                           cross_bounds: tuple[float, float] | None = None,
                           attempt_start: int = 0, retry_base: int | None = None):
        """每档 climb_attempts 次；重试前重新站到安全起点并确认仍在源平台。"""
        sides = list(starts)
        if not sides:
            return edge.source, "没有可用的斜跳起点"
        for attempt in range(attempt_start, int(self.p.climb_attempts)):
            if self.cancel.is_set():
                raise MotionAborted("急停")
            pose = self._pose()
            if pose.platform_id != edge.source or pose.rope_id is not None:
                return pose.platform_id, "抓绳重试时未停留在源平台"
            if retry_base is not None:
                self._narrow_retries[edge.id] = retry_base + attempt + 1
            side = sides[attempt % len(sides)]
            start = starts[side]
            if not self.walk_to_x(start, tolerance=12, bounds=self._src_bounds(edge)):
                continue
            x = self._wait_still()
            if self._ground_preflight(edge.source):
                # 清怪期间可能被碰撞；重新对齐本次抓绳起点，下一次重试会再次检查怪物。
                if not self.walk_to_x(start, tolerance=12, bounds=self._src_bounds(edge)):
                    continue
                x = self._wait_still()
            pose = self._pose()
            if pose.platform_id != edge.source or pose.rope_id is not None:
                return pose.platform_id, "走到抓绳起点时离开了源平台"
            if (x - rope.x) * side <= 0:
                continue  # 走位误差越过绳子，不能继续向平台外起跳。
            key = "left" if side > 0 else "right"
            self.driver.key_down(key)
            self.sleep(run_ms / 1000)
            if self.cancel.is_set():
                raise MotionAborted("急停")
            self.driver.key_down("up")
            self._tap("jump", 0.08)
            if cross_bounds is None:
                self.sleep(self.p.rope_cross_ms / 1000)
            else:
                # 极窄平台不能照搬 500ms 横移：抓绳失败时会越过另一端并掉下。
                # 沿用定位滞后提前量，在安全区边缘前松方向，保持↑尝试抓绳。
                t0 = self.clock()
                sign = -side
                lead = self._lead()
                while self.clock() - t0 < self.p.rope_cross_ms / 1000:
                    pose = self._pose()
                    predicted_x = pose.x + sign * lead
                    if (predicted_x <= cross_bounds[0] or predicted_x >= cross_bounds[1]
                            or pose.rope_id == rope.id):
                        self._release(key)
                    # 松方向只结束输入，空中仍会横移；继续按↑等待完整抓绳窗口。
                    self._tick()
            self._release(key)
            # 短梯顶端可能先吸附到目标平台，导致连续抓绳检查失败。
            # 此时仍需保持↑补足出绳时间，并通过横移确认真正脱梯。
            if (self._on_rope_steady(rope, 0.3)
                    or self._pose().platform_id == edge.target):
                return self._hold_until_platform("up", rope, edge.target), ""
            self._release("up")
            landed = self.wait_landing()
            if landed == edge.target:
                # 平台读数也可能在松键等待期间才出现，不能直接报到位。
                self.driver.key_down("up")
                return self._hold_until_platform("up", rope, edge.target), ""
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
            if self._ground_preflight(edge.source):
                if not self.walk_to_x(rope.x, tolerance=self.p.rope_align_tolerance):
                    return None, '清怪后无法对准绳梯'
                pos = 0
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
