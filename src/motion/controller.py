"""MotionController：闭环执行单条动作边，并用定位结果验证（设计 05 §4，参数为 M3 实测）。

所有动作在控制台进程内运行（需要低延迟读取定位），只通过 InputDriver 发逻辑键；
取消事件（急停）在每个循环检查，任何退出路径都会松开本动作按下的键。

各类动作边分在 mixin 里：jump.py（跳跃/下跳）、climb.py（绳索）、teleport.py（瞬移）；
参数、结果类型与常量在 base.py。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from src.input.humanize import HoldSampler, hold_s
from src.input.input_driver import InputBlocked, InputDriver
from src.topology.builder import Physics
from src.topology.model import Edge, TopologyGraph
from src.common.activity import Activity
from src.motion.base import EdgeResult, MotionAborted, MotionParams, reached_then_lost
from src.motion.climb import ClimbMixin
from src.motion.jump import JumpMixin
from src.motion.preflight import before_ground_move
from src.motion.teleport import TeleportMixin


log = logging.getLogger(__name__)


class MotionController(TeleportMixin, JumpMixin, ClimbMixin):
    def __init__(self, driver: InputDriver, get_pose: Callable, graph: TopologyGraph,
                 walk_speed: float, params: MotionParams, cancel,
                 climb_speed: float = 100.0,
                 clock: Callable[[], float] = time.perf_counter,
                 sleep: Callable[[float], None] = time.sleep,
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
        # 战斗会把 self.sleep 换成「叫停就抛出」的等待；必须等满的场合（瞬移后按住方向键）用原始的
        self._raw_sleep = sleep
        self.samples: list = []
        self._stall = None      # (按住的方向键, 起点 x, 起始时刻)
        self._narrow_retries: dict[int, int] = {}
        self._narrow_retry_limits: dict[int, int] = {}
        self._wall_takeoff_failed: dict[tuple, int] = {}   # (图, 边) → 贴墙起跳失败次数；失败 2 次改用区间起跳
        # 只给诊断用：回位时间按「正在做什么」归类（起跳对位、落地确认、停稳……）
        self.activity = Activity()
        # 本次导航的终点（Navigator 设置）：最后一跳是下跳时直接在终点 x 上方跳
        self.goal_platform: int | None = None
        self.goal_x: float | None = None
        self._last_teleport = float('-inf')
        self._teleport_gap_s = 0.0      # 这次瞬移之后到下一次的间隔（按下时随机取，input.humanize.teleport_gap）
        self._teleport_miss_streak = 0  # 12-04 连续未跳变瞬移次数：≥2 次时退避，避免原地连空按 6~10 次
        self._tail_sampler = (HoldSampler({"tail": self.p.teleport_walk_tail_px}, 0.5)
                              if self.p.teleport_walk_tail_px is not None
                              and self.p.teleport_walk_tail_px[2] > self.p.teleport_walk_tail_px[0]
                              else None)
        self._current_tail_px: float | None = None
        self.teleport_stats = {'used': 0, 'jumped': 0}
        # 11-18 实测统计：绳顶出绳走视觉确认 / 视觉中途丢了退回原办法 / 走原办法（小地图）的次数
        self.rope_exit_stats = {'visual': 0, 'visual_fallback': 0, 'minimap': 0}

    def reset_narrow_retries(self) -> None:
        """每次导航开始/结束清空；掉到别的平台再回来时保留本次导航的档位。"""
        self._narrow_retries.clear()
        self._narrow_retry_limits.clear()

    def narrow_retries_remaining(self, edge: Edge) -> int | None:
        completed = self._narrow_retries.get(edge.id)
        return None if completed is None else max(0, self._narrow_retry_limits[edge.id] - completed)

    # ---- 基础 ----
    def _visual(self) -> bool:
        """当前定位是不是人物识别的镜头坐标（11-18）。"""
        pose = self.get_pose()
        return bool(pose is not None and getattr(pose, 'visual', False))

    def _lag_ms(self) -> float:
        return self.p.visual_release_lead_ms if self._visual() else self.p.release_lead_ms

    def _lead(self) -> float:
        """松键前瞻距离：定位滞后 + 发键生效延迟期间以走速移动的距离。"""
        return self.walk_speed * (self._lag_ms() + self.p.input_latency_ms) / 1000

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
                                         ",".join(sorted(self.driver.active)),
                                         int(bool(getattr(pose, 'visual', False))),
                                         None if getattr(pose, 'visual_y', None) is None else round(pose.visual_y, 1)))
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
        """10-31：跳 P22 撞上 P23 右端的墙，按右 6.5s 不动。绳上按方向是正常操作，不算。
        11-08 起移动和技能不再同时按住（走着出手 40ms 内就松方向键，技能后摇做完才按方向键），
        原来为「边走边打施法定身」留的计时宽限已删。"""
        held = tuple(sorted({"left", "right"} & self.driver.active))
        now = self.clock()
        if not self.p.stall_s or not held or pose.rope_id is not None:
            self._stall = None
            return
        if self._stall is None or self._stall[0] != held or abs(pose.x - self._stall[1]) > self.p.stall_px:
            self._stall = (held, pose.x, now)
        elif now - self._stall[2] >= self.p.stall_s:
            self._stall = None
            message = f"按住{'/'.join(held)} {self.p.stall_s:.1f}s 不动（撞墙或卡住）"
            if len(held) == 1:
                # 11-15 ESP32：游戏吞了反方向键的松开（左键卡住），按右键时左右抵消站着不动，
                # 程序一松右键人物就往左走下平台。补按一下反方向让游戏重新认到它已松开。
                other = 'left' if held[0] == 'right' else 'right'
                self._resync_key(other, f'按住 {held[0]} 不动')
            raise MotionAborted(message)

    def _resync_key(self, key: str, why: str) -> bool:
        """疑似游戏卡住 key（吞了它的松开）：补按一次再松开，让游戏重新同步。失败不影响调用方的流程。"""
        down, up = getattr(self.driver, 'key_down', None), getattr(self.driver, 'key_up', None)
        if not getattr(self.p, 'phantom_resync', 1) or down is None or up is None:
            return False
        log.warning('%s，疑似游戏卡住 %s：补按一次重新同步', why, key)
        stats = getattr(self, 'teleport_stats', None)
        if stats is not None:
            stats['phantom_resync'] = stats.get('phantom_resync', 0) + 1
        sleep = getattr(self, '_raw_sleep', None) or time.sleep
        try:
            down(key)
            try:
                sleep(hold_s(self.driver, 'resync_tap', 0.05))
            finally:
                up(key)
        except Exception:                 # 失焦松键等：不影响原来的中止 / 返回
            log.exception('补按 %s 失败', key)
            return False
        return True

    def _key_down(self, key: str) -> None:
        if self.cancel.is_set():
            raise MotionAborted("急停")
        self.driver.key_down(key)

    def _tap(self, key: str, hold_s: float) -> None:
        self._key_down(key)
        try:
            self.sleep(hold_s)
        finally:
            self.driver.key_up(key)

    def _release(self, *keys: str) -> None:
        for k in keys:
            if k in self.driver.active:
                self.driver.key_up(k)

    def wait_landing(self, timeout: float | None = None, exclude: int | None = None,
                     expect: int | None = None, descending_after: float | None = None) -> int | None:
        with self.activity.doing('land_confirm'):
            return self._wait_landing(timeout, exclude, expect, descending_after)

    def _wait_landing(self, timeout: float | None = None, exclude: int | None = None,
                      expect: int | None = None, descending_after: float | None = None) -> int | None:
        """等到同一平台、同一纵向读数持续 land_confirm_ms（且不是 exclude），返回平台 id。
        F28：视觉 ≈25fps 而循环 60Hz，同一帧会被数两次；从 P7 起跳上升/顶点经过 P6 表面高度时
        也会读到 P6。所以按帧时间计时，并要求纵向读数不变（跳跃顶点在一个量化格内最多 ≈0.25s）。
        ``expect``/``descending_after``：已过跳跃顶点（此时刻之后）还读到预期的目标平台，说明正在下落着陆，
        只需持续 land_early_confirm_ms（顶点误读只发生在上升/顶点附近）。"""
        early = self.p.land_early_confirm_ms / 1000
        t0, last, start = self.clock(), None, None
        while self.clock() - t0 < (timeout or self.p.land_timeout):
            pose = self._pose()
            pid = pose.platform_id
            if getattr(pose, 'visual', False):
                # 镜头坐标：脚底贴着平台表面才有 platform_id，顶点不会误读；同一平台连续 visual_land_confirm_ms 即落地
                if pid is not None and pid != exclude:
                    key = (pid, 'visual')
                    if key != last:
                        last, start = key, pose.t
                    elif pose.t - start >= self.p.visual_land_confirm_ms / 1000:
                        return pid
                else:
                    last = None
                self._tick()
                continue
            if pid is not None and pid != exclude:
                key = (pid, round(pose.raw_y))
                if key != last:
                    last, start = key, pose.t
                elif pose.t - start >= self.p.land_confirm_ms / 1000:
                    return pid
                elif (early > 0 and pid == expect and descending_after is not None
                        and start >= descending_after and pose.t - start >= early):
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
        with self.activity.doing('walk'):
            return self._walk_to_x(target, tolerance, bounds, timeout, keep_direction)

    def sample_walk_tail_px(self) -> float | None:
        if self._tail_sampler is not None:
            return self._tail_sampler.ms("tail", self.p.teleport_walk_tail_px[1])
        if self.p.teleport_walk_tail_px is not None:
            return float(self.p.teleport_walk_tail_px[1])
        return None

    def _walk_to_x(self, target: float, tolerance: float | None = None,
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
        self._current_tail_px = self.sample_walk_tail_px()
        try:
            while self.clock() - t0 < limit:
                pose = self._pose()
                x = pose.x
                dx = target - x
                if abs(dx) <= tol:
                    if not keep_direction:
                        self._release("left", "right")
                        self.sleep(hold_s(self.driver, "settle", self.p.settle_ms / 1000))
                    return True
                key, other = ("right", "left") if dx > 0 else ("left", "right")
                self._release(other)
                if abs(dx) > self.p.brake_distance + tol:
                    if self.teleport_allowed(pose, target):
                        self.teleport_toward(pose, target)
                        continue
                    if key not in self.driver.active:
                        self._key_down(key)
                    self._tick()
                else:  # 接近目标：点按，抵消松键滑行
                    if key in self.driver.active:       # 刚从满速松键：先等滑行结束再看还差多少
                        self._release(key)
                        self._wait_still(timeout=0.8)
                        continue
                    self._key_down(key)
                    self.sleep(hold_s(self.driver, "pulse_on", self.p.pulse_on_ms / 1000))
                    self.driver.key_up(key)
                    # F31：定位滞后 ≈100ms，按固定间隔连续点按会用旧读数多按 1~2 下而冲过头
                    self._wait_still(timeout=0.6)
            return False
        finally:
            self._current_tail_px = None
            if not keep_direction:
                self._release("left", "right")

    # ---- 动作边 ----
    def _ground_preflight(self, source, edge=None):
        if before_ground_move(source, edge):
            pose = self._pose()
            if pose.platform_id != source or pose.rope_id is not None:
                raise MotionAborted('清怪后源平台已改变')
            return True
        return False

    def execute(self, edge: Edge) -> EdgeResult:
        with self.activity.doing(f'edge:{edge.action}'):
            return self._execute(edge)

    def _execute(self, edge: Edge) -> EdgeResult:
        self.samples = []
        t0 = self.clock()
        try:
            self._ground_preflight(edge.source, edge)
            handler = {"walk_off": self._walk_off, "down_jump": self._down_jump,
                       "jump": self._jump, "climb_up": self._climb,
                       "climb_jump": self._climb,
                       "climb_down": self._climb, "teleport": self._teleport_step}[edge.action]
            landed, reason = handler(edge)
            ok = landed == edge.target
            knocked = not ok and landed is not None and reached_then_lost(self.samples, edge.target)
            if knocked:
                reason = f"到达 P{edge.target} 后被击退到 P{landed}"
            elif not ok and not reason:
                reason = f"落在 P{landed}，目标 P{edge.target}"
        except (MotionAborted, InputBlocked) as exc:
            landed, ok, reason, knocked = None, False, str(exc), False
        finally:
            getattr(self.driver, 'release_soft', self.driver.release_all)()
        return EdgeResult(ok, edge.id, edge.action, landed, reason,
                          round(self.clock() - t0, 3), self.samples, knocked)

    def _wait_still(self, timeout: float = 1.0) -> float:
        with self.activity.doing('wait_still'):
            return self._wait_still_inner(timeout)

    def _wait_still_inner(self, timeout: float = 1.0) -> float:
        """等到 x 在 still_ms 内变化 < 2px（松键滑行结束），返回停稳后的 x。"""
        t0 = self.clock()
        pose = self._pose()
        ref_x, ref_t = pose.x, pose.t
        while self.clock() - t0 < timeout:
            pose = self._pose()
            visual = getattr(pose, 'visual', False)
            if abs(pose.x - ref_x) >= (self.p.visual_still_px if visual else 2.0):
                ref_x, ref_t = pose.x, pose.t
            elif pose.t - ref_t >= (self.p.visual_still_ms if visual else self.p.still_ms) / 1000:
                break
            self._tick()
        return pose.x
