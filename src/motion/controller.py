"""MotionController：闭环执行单条动作边，并用定位结果验证（设计 05 §4，参数为 M3 实测）。

所有动作在控制台进程内运行（需要低延迟读取定位），只通过 InputDriver 发逻辑键；
取消事件（急停）在每个循环检查，任何退出路径都会松开本动作按下的键。
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from src.input.humanize import hold_s
from src.input.input_driver import InputBlocked, InputDriver
from src.topology.builder import Physics
from src.topology.model import Edge, TopologyGraph
from src.common.activity import Activity
from src.motion.preflight import before_ground_move, landing_threat
from src.motion.step_teleport import StepTeleportParams, end_is_fall


log = logging.getLogger(__name__)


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
    # 宽起跳区间从后方跑过去、按地面加速模型在区间中点附近直接起跳，不再点按对位（0=关闭，退回停稳对位）
    running_takeoff: float = 0
    # 跳跃过了顶点后读到目标平台、纵向读数不变持续这么久即确认落地（0=关闭，只用 land_confirm_ms）
    land_early_confirm_ms: float = 0
    # 起跳方向那一端被墙挡住、目标平台就在墙后：按住方向走到墙边直接跳，不对位（0=关闭）
    wall_takeoff: float = 0
    # 贴墙起跳落地后方向键按到离目标平台墙侧端点这么远再松（0=按规划落点松键）
    wall_land_inset_px: float = 0
    # 起跳前（就要按跳跃键时）落点附近有够得着的怪：先停下清怪再跳（0=关闭）
    landing_clear: float = 0
    landing_clear_px: float = 120     # 落点区间：贴墙起跳从墙侧端点往里这么宽；其他跳跃在规划落点两侧各一半
    # 下跳落点离目标平台两端至少这么远（被怪击退 64–97px 也掉不下去）；0=照旧选离当前位置最近的点
    down_jump_land_margin_px: float = 0
    # 平台内走位用瞬移（快速移动，只用水平）：0=关闭；角色没配 input.keys.teleport 也不用
    teleport: float = 0
    teleport_px: float = 150            # 20 级瞬移距离（11-14 实测 ≈151）
    teleport_fall_margin_px: float = 100  # 朝瞬移方向是跌落边时，瞬移后还要留出一次击飞的距离（10-31 实测 64–97）
    teleport_gap_ms: float = 900        # 两次瞬移按下间隔（11-14 实测 560ms 被吞、≥610 全成功；11-15 用户调到 900）
    teleport_lead_ms: float = 10        # 方向键先于瞬移键（0–20ms 不预走）
    teleport_tap_ms: float = 60
    teleport_confirm_s: float = .35     # 按键后这么久内要看到定位跳变（实测按键→跳变 45–80ms + 定位滞后）
    # 跳变后先等这么久再按方向键：瞬移常直接落到怪旁边，战斗要等下一帧识别才叫停出手；
    # 11-14 复测 43 次短按里 34 次是「瞬移→15ms 后按方向→15–30ms 后被叫停松开」
    teleport_settle_s: float = .1
    # 方向键至少按到瞬移键按下这么久之后才松：避开游戏执行瞬移那一帧（按键→跳变 45–80ms）
    teleport_release_after_s: float = .12
    # 11-26 导航时瞬移上紧挨着的高一级台阶（src/motion/step_teleport.py）；0=关闭。只上一级：
    # 200000000 P71→P69（60px）16/16 成功；200010111 P20 落点要连上两级到 P18 时按了不动（用户实地）
    teleport_step: float = 1
    teleport_step_rise_px: float = 60
    teleport_step_margin_px: float = 15   # 落点离墙两侧至少这么远（瞬移距离读数 144–163）
    teleport_step_cost_s: float = .4
    # 疑似游戏卡住方向键时补按一下重新同步（按住一个方向却不动 → 补按反方向）；0=关闭
    phantom_resync: float = 1
    # 11-18：定位是镜头坐标（Pose.visual，像素级、约 1 帧延迟）时，为小地图精度加的等待缩短到这些值
    visual_land_confirm_ms: float = 60   # 落地确认（小地图要 300ms：跳跃顶点会误读成上层平台，F28）
    visual_still_ms: float = 80          # 停稳判定（小地图 200ms）
    visual_still_px: float = 1.5
    visual_release_lead_ms: float = 40   # 松键前瞻的定位滞后（小地图约 100ms，F31/F35）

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
    knocked_back: bool = False      # 已稳定站上目标平台、随后被打回（不是这条边跳不上）


JUMP_CONFIRM_S = .35     # 按下跳跃键后这么久内纵向读数要升高一格（或离开源平台）：输入延迟 50ms + 定位滞后 ≈100ms
JUMP_RETRIES = 2         # 跳跃键被吞后停稳重跳的次数
JUMP_RETRY_WAIT_S = .15  # 重跳前多等一会儿（放技能硬直 / 被撞僵直还没结束）


class JumpSwallowed(Exception):
    """按了跳跃键人却没离地：10-31 两次在 P20 墙边按着左键 1.9s 没跳起来（刚放完技能的硬直里按键被游戏忽略）。"""


ROPE_GRAB_SETTLE_S = .4  # 斜跳抓绳后最多等这么久读到绳（定位滞后 ≈100ms + 抛物线经过绳 x）
ROPE_STALL_S = 1.5       # 绳上按着↑/↓这么久纵向读数没前进一个量化格：卡住（爬速 ≈100px/s，一格 16px 只要 0.16s）
ROPE_PROGRESS_PX = 12.   # 算作前进的纵向位移（小于量化步长 16，大于抖动）
LANDING_CHECK_PX = 40.   # 贴墙起跳：离墙这么远时检查落点的怪（松键滑行约 11px + 输入延迟 7px，停得在墙前）
KNOCKBACK_HOLD_S = .35   # 目标平台读数连续这么久才算「到达过」；顶点误读最多 ≈0.25s（F28）


def reached_then_lost(samples, target) -> bool:
    """轨迹里目标平台读数是否连续持续 KNOCKBACK_HOLD_S 以上（10-31：P19→P18 落上 P18 后 0.5s 被怪击退回 P19）。"""
    since = None
    for sample in samples:
        t, pid = sample[0], sample[3]
        if pid != target:
            since = None
        elif since is None:
            since = t
        elif t - since >= KNOCKBACK_HOLD_S:
            return True
    return False


class MotionController:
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
                sleep(.05)
            finally:
                up(key)
        except Exception:                 # 失焦松键等：不影响原来的中止 / 返回
            log.exception('补按 %s 失败', key)
            return False
        return True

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
        try:
            while self.clock() - t0 < limit:
                pose = self._pose()
                x = pose.x
                dx = target - x
                if abs(dx) <= tol:
                    if not keep_direction:
                        self._release("left", "right")
                        self.sleep(self.p.settle_ms / 1000)
                    return True
                key, other = ("right", "left") if dx > 0 else ("left", "right")
                self._release(other)
                if abs(dx) > self.p.brake_distance + tol:
                    if self.teleport_allowed(pose, target):
                        self.teleport_toward(pose, target)
                        continue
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
            self.driver.release_all()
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

    # ---- 瞬移（快速移动） ----
    def _end_is_fall(self, platform, end: float) -> bool:
        """平台这一端是不是跌落边：端点处没有向上的墙挡着（向下的墙=悬崖，也算跌落）。"""
        return end_is_fall(self.graph, platform, end)

    def step_teleport_params(self) -> StepTeleportParams | None:
        """能用瞬移上台阶时返回生成边的参数；瞬移关了、没配瞬移键或 teleport_step=0 时 None。"""
        if not (self.p.teleport and self.p.teleport_step
                and 'teleport' in getattr(self.driver, 'keymap', {})):
            return None
        return StepTeleportParams(teleport_px=self.p.teleport_px, max_rise_px=self.p.teleport_step_rise_px,
                                  landing_margin_px=self.p.teleport_step_margin_px,
                                  fall_margin_px=self.p.teleport_fall_margin_px,
                                  edge_margin_px=self.p.edge_margin, cost_s=self.p.teleport_step_cost_s)

    def step_teleport_unsafe(self, edge: Edge, x: float) -> bool:
        """站在 x 要先走一段才进瞬移起点区间，而这段是朝跌落边走、终点离边不到击飞余量：不走这条边。
        200010111 P20 只有最右侧 x 300–310 能瞬移上 P19，右边就是掉 P22 的边——人已经在那儿才用，
        不为了瞬移往边上走（那正是连锁掉落的起点）。"""
        lo, hi = edge.takeoff
        if lo - 2 <= x <= hi + 2:
            return False
        source = self.graph.platforms.get(edge.source)
        if source is None:
            return True
        tx = min(max(x, lo), hi)
        end = source.x_max if tx > x else source.x_min
        return self._end_is_fall(source, end) and abs(end - tx) < self.p.teleport_fall_margin_px

    def _teleport_step(self, edge: Edge):
        """执行瞬移上台阶的边：（必要时）走进起点区间 → 等够瞬移间隔 → 方向+瞬移 → 确认落在目标平台。"""
        lo, hi = edge.takeoff
        pose = self._pose()
        if pose.platform_id != edge.source:
            return pose.platform_id, f'不在瞬移起点平台 P{edge.source}'
        if not lo - 2 <= pose.x <= hi + 2:
            self.walk_to_x(min(max(pose.x, lo), hi), tolerance=max(self.p.min_tolerance, min(8., (hi - lo) / 2)))
            pose = self._pose()
            if pose.platform_id != edge.source:
                return pose.platform_id, '走向瞬移起点时离开了平台'
            if not lo - 5 <= pose.x <= hi + 5:
                return edge.source, f'没走到瞬移起点 {lo:.0f}–{hi:.0f}（x {pose.x:.0f}）'
        gap = self._teleport_gap_s or self.p.teleport_gap_ms / 1000
        while self.clock() - self._last_teleport < gap:
            self._tick()
        pose = self._pose()
        target = sum(edge.landing) / 2
        if not self.teleport_toward(pose, target):
            return self._pose().platform_id, '瞬移未见跳变'
        landed = self.wait_landing(timeout=1.0)
        log.info('瞬移上台阶 P%s→P%s x %.0f 落在 P%s', edge.source, edge.target, pose.x, landed)
        return landed, ''

    def teleport_allowed(self, pose, target: float) -> bool:
        """11-14 用户规则：只用水平瞬移；剩余距离够一次瞬移；朝瞬移方向离跌落边不足
        150 + 一次击飞距离就不用（是墙的一端只留走位边距）；两次间隔 ≥ teleport_gap_ms；只能在地面。"""
        if (not self.p.teleport or 'teleport' not in getattr(self.driver, 'keymap', {})
                or pose.platform_id is None or pose.rope_id is not None
                or self.clock() - self._last_teleport < (self._teleport_gap_s or self.p.teleport_gap_ms / 1000)):
            return False
        platform = self.graph.platforms.get(pose.platform_id)
        if platform is None:
            return False
        dx = target - pose.x
        sign = 1 if dx > 0 else -1
        # 按着方向键时定位落后于实际位置：按帧龄补上这段路，边距判断偏保守
        key = 'right' if sign > 0 else 'left'
        age = max(0., self.clock() - pose.t) if key in self.driver.active else 0.
        x = pose.x + sign * self.walk_speed * age
        if sign * (target - x) < self.p.teleport_px + self.p.walk_tolerance:
            return False
        end = platform.x_max if sign > 0 else platform.x_min
        margin = self.p.teleport_fall_margin_px if self._end_is_fall(platform, end) else self.p.edge_margin
        return sign * (end - x) >= self.p.teleport_px + margin

    def teleport_toward(self, pose, target: float) -> bool:
        """朝 target 瞬移一次：方向键先按 teleport_lead_ms 再点瞬移键，随后松方向键等定位跳变。
        返回是否看到跳变；不论成败都计入间隔（被吞的按键游戏不报错）。调用方需要的话自己再按方向键。"""
        sign = 1 if target > pose.x else -1
        key, other = ('right', 'left') if sign > 0 else ('left', 'right')
        x0 = pose.x
        self._release(other)
        # 瞬移会取消技能后摇（11-14 用户）：不等后摇做完，直接按方向+瞬移
        cancel = getattr(self.driver, 'cancel_movement_hold', None)
        in_recovery = bool(cancel) and self.driver.movement_hold_remaining() > 0
        if in_recovery:
            cancel()
            self.teleport_stats['cancelled_recovery'] = self.teleport_stats.get('cancelled_recovery', 0) + 1
        lead = None
        if key not in self.driver.active:
            self.driver.key_down(key)
            lead = hold_s(self.driver, "teleport_lead", self.p.teleport_lead_ms / 1000)
            self.sleep(lead)
        previous = getattr(self, '_last_teleport', None)
        self._last_teleport = pressed = self.clock()
        # 11-25：连续瞬移的间隔原来都贴着 900ms，改成每次随机（最短不低于 610ms，再快会被吞）
        self._teleport_gap_s = hold_s(self.driver, 'teleport_gap', self.p.teleport_gap_ms / 1000)
        self.teleport_stats['used'] += 1
        jumped = False
        tap = hold_s(self.driver, 'teleport', self.p.teleport_tap_ms / 1000)
        landed_x = None
        try:
            self._tap('teleport', tap)
            t0 = self.clock()
            while self.clock() - t0 < self.p.teleport_confirm_s:
                if self.cancel.is_set():
                    # 11-14 实测 13 次：瞬移键已按，等跳变时战斗叫停（追到怪停步出手）
                    log.info('瞬移 %s P%s x %.0f 等跳变时被打断（累计 %d/%d）', key, pose.platform_id, x0,
                             self.teleport_stats['jumped'], self.teleport_stats['used'])
                p = self._pose_if_fresh()
                if p is not None and sign * (p.x - x0) >= .6 * self.p.teleport_px:
                    self.teleport_stats['jumped'] += 1
                    jumped, landed_x = True, p.x
                    log.info('瞬移 %s P%s x %.0f→%.0f 目标 %.0f%s（累计 %d/%d）', key, pose.platform_id, x0, p.x,
                             target, '，取消后摇' if in_recovery else '',
                             self.teleport_stats['jumped'], self.teleport_stats['used'])
                    break
                self._tick()
        finally:
            # 11-15 ESP32 卡键跌落：方向键和瞬移键同一毫秒松开（按下后 62ms，正是游戏执行瞬移那一帧），
            # 游戏吞了这次方向键松开，人物一直往左走下 P18。方向键按到瞬移键按下 teleport_release_after_s
            # 之后再松——被叫停打断时也一样（用原始 sleep：战斗注入的等待叫停时会抛出，跳过松键）
            try:
                wait = pressed + self.p.teleport_release_after_s - self.clock()
                if wait > 0:
                    self._raw_sleep(wait)
            finally:
                self._release(key)
                # 每次瞬移一行结构化记录（实测核对：连续瞬移间隔、方向键领先、瞬移键按住时长，11-25）
                log.info('瞬移记录 %s', json.dumps({
                    't': round(pressed, 3), 'dir': key, 'platform': pose.platform_id, 'x0': round(x0, 1),
                    'target': round(target, 1), 'jumped': jumped,
                    'x1': None if landed_x is None else round(landed_x, 1),
                    'since_prev_s': None if previous is None else round(pressed - previous, 3),
                    'gap_s': round(self._teleport_gap_s, 3), 'lead_ms': None if lead is None else round(lead * 1000, 1),
                    'tap_ms': round(tap * 1000, 1), 'in_recovery': in_recovery,
                    'interrupted': self.cancel.is_set()}, ensure_ascii=False))
        if not jumped:
            log.info('瞬移 %s P%s x %.0f 未见跳变%s（累计 %d/%d）', key, pose.platform_id, x0,
                     '，后摇中' if in_recovery else '', self.teleport_stats['jumped'], self.teleport_stats['used'])
            # 11-15 ESP32：游戏卡着反方向键，朝右连按 4 次瞬移都没跳，人物反而一路往左走下平台。
            # 方向键松开后看 0.25s：卡着的反方向键会把人物往回带
            start_pose = self._pose_if_fresh()
            moved_back = 0.
            if getattr(self.p, 'phantom_resync', 1) and start_pose is not None:
                t2 = self.clock()
                while self.clock() - t2 < .25:
                    self._raw_sleep(1.0 / self.p.loop_hz)
                    p = self.get_pose()
                    if p is not None and p.ok and p.platform_id is not None:
                        moved_back = max(moved_back, -sign * (p.x - start_pose.x))
            if moved_back >= 15:
                self._resync_key(other, f'瞬移 {key} 没跳反而往回走了 {moved_back:.0f}px')
            return False
        t1 = self.clock()
        while self.clock() - t1 < self.p.teleport_settle_s:
            self._tick()          # 期间战斗叫停（追到怪停步出手）就在这里退出，不再按方向键
        return True

    def _src_bounds(self, edge: Edge) -> tuple[float, float]:
        p = self.graph.platforms[edge.source]
        return (p.x_min, p.x_max)

    def _wall_end(self, edge: Edge) -> float | None:
        """起跳方向那一端被向上的墙挡住、目标平台紧挨在墙后且够得着时，返回该端点 x。

        10-31 用户：P24→P23→P22→P21、P20→P19→P18 都是这样（端点一道约 22px 的墙，下一级高 60px）：
        按住方向走到墙边再跳，一定能上去，不必在中间预留一段按跳跃弧线起跳。"""
        if (not self.p.wall_takeoff or self.phys is None
                or self._wall_takeoff_failed.get((id(self.graph), edge.id), 0) >= 2):
            return None
        src, tgt = self.graph.platforms[edge.source], self.graph.platforms[edge.target]
        right = edge.direction == 'right'
        end = src.x_max if right else src.x_min
        sy = src.surface_y_at(end)
        if sy is None or not any(abs(w.x1 - end) <= 2 and abs(w.x2 - end) <= 2
                                 and min(w.y1, w.y2) <= sy - 20 and max(w.y1, w.y2) >= sy - 2
                                 for w in getattr(self.graph, 'walls', ())):
            return None
        # 目标平台从端点外侧开始（墙后），且高出的量在跳跃高度以内
        near = tgt.x_min if right else tgt.x_max
        ty = tgt.surface_y_at(near + (2 if right else -2))
        if abs(near - end) > 12 or ty is None or not 0 < sy - ty <= .9 * self.phys.jump_height:
            return None
        return end

    def _landing_zone(self, edge: Edge, wall: bool = False) -> tuple[int, float, float]:
        """（目标平台, x_lo, x_hi）：这一跳大概落在哪一段。贴墙起跳落在目标平台紧挨墙的一端。"""
        tgt = self.graph.platforms[edge.target]
        width = self.p.landing_clear_px
        if wall:
            near = tgt.x_max if edge.direction == 'left' else tgt.x_min
            lo, hi = sorted((near, near + (width if edge.direction == 'right' else -width)))
        else:
            lo, hi = edge.landing[0] - width / 2, edge.landing[1] + width / 2
        return edge.target, max(lo, tgt.x_min), min(hi, tgt.x_max)

    def _landing_threat(self, edge: Edge, wall: bool = False) -> bool:
        return bool(self.p.landing_clear) and landing_threat(edge.source, self._landing_zone(edge, wall))

    def _wall_takeoff(self, edge: Edge, end: float) -> str:
        """按住方向走向墙边，预测到达墙边（端点前 min_tolerance 以内）就起跳；方向键保持按住。
        离墙还有 LANDING_CHECK_PX 时看一次落点：有够得着的怪就松键停下（不靠墙挡）清一次怪，
        再从静止走到墙边起跳（每次起跳最多清一次）。
        返回 '' = 此刻起跳；其他 = 本边失败。"""
        sign = 1 if edge.direction == 'right' else -1
        latency, walk = self.p.input_latency_ms / 1000, self.phys.walk_distance
        checked = False
        while True:
            x = self._pose().x
            start = self.clock()
            limit = abs(end - x) / self.walk_speed * 1.6 + 1.
            self.driver.key_down(edge.direction)
            stopped = False
            while self.clock() - start < limit:
                pose = self._pose()
                if pose.platform_id != edge.source or pose.rope_id is not None:
                    self._release(edge.direction)
                    return '走向墙边时离开源平台'
                seen = walk(max(0., pose.t - start - latency))
                predicted = pose.x + sign * (walk(self.clock() - start) - seen)
                if sign * (predicted - end) >= -self.p.min_tolerance:
                    return ''
                if not checked and sign * (predicted - end) >= -LANDING_CHECK_PX:
                    checked = True
                    if self._landing_threat(edge, wall=True):
                        stopped = True
                        break
                self._tick()
            if not stopped:
                return ''       # 读数没到端点却走不动了：已经顶在墙上，照样起跳
            self._release(edge.direction)
            self._wait_still()
            self._ground_preflight(edge.source, edge)

    def _jump(self, edge: Edge):
        key = edge.direction
        wall = self._wall_end(edge)
        if wall is not None:
            if self._pose().platform_id != edge.source:
                return None, "起跳源平台已改变"
            for attempt in range(JUMP_RETRIES + 1):
                self.activity.swap('wall_takeoff')
                reason = self._wall_takeoff(edge, wall)
                if reason:
                    return None, reason
                try:
                    landed = self._takeoff_and_land(edge, running=True, release_x=self._wall_land_x(edge))
                    break
                except JumpSwallowed:
                    if attempt == JUMP_RETRIES:
                        return edge.source, "跳跃键没生效"
                    self._wait_still()               # 顶在墙边停稳，再从墙边重跳
                    self.sleep(JUMP_RETRY_WAIT_S)
            # 可能被怪打断；失败 2 次才改用区间起跳。上去了又被击退不算贴墙起跳失败
            if landed != edge.target and not reached_then_lost(self.samples, edge.target):
                key = (id(self.graph), edge.id)
                self._wall_takeoff_failed[key] = self._wall_takeoff_failed.get(key, 0) + 1
            return landed, ""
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
        running = b-a < self.p.min_tolerance        # 窄窗口助跑起跳（11-18 删了 narrow_jump_runup 对照开关）
        self.activity.swap('takeoff_align')
        aligned = False
        if running:
            reason = self._narrow_jump_approach(edge, a, b)
            if reason:
                return None, reason
        elif self.p.running_takeoff and self.phys is not None:
            outcome = self._running_takeoff(edge, a, b)
            if outcome == '':
                running = True          # 方向键已按住、预测位置在区间中点附近：立即起跳
            elif outcome == 'inside':
                aligned = True          # 已经停在区间内
            elif outcome != 'behind':
                return None, outcome
        if not running and not aligned:
            for _ in range(3):
                # F30：松键后滑行 ≈30px 持续 ≈0.3s；未停稳时读到的 x 会继续变，助跑位移也是满速 16px
                x = self._wait_still()
                if self._ground_preflight(edge.source, edge):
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
        for attempt in range(JUMP_RETRIES + 1):
            try:
                return self._takeoff_and_land(edge, running), ""
            except JumpSwallowed:
                if attempt == JUMP_RETRIES:
                    return edge.source, "跳跃键没生效"
                # 停稳后回到区间里原地重跳（硬直期间人也走不动，通常还在区间内）
                x = self._wait_still()
                if not a <= x <= b:
                    self.walk_to_x((a + b) / 2, tolerance=self.p.min_tolerance)
                    x = self._wait_still()
                    if not a <= x <= b:
                        return edge.source, "跳跃键没生效，重跳时回不到起跳区间"
                self.sleep(JUMP_RETRY_WAIT_S)
                running = False
        return edge.source, "跳跃键没生效"

    def _wall_land_x(self, edge: Edge) -> float | None:
        """贴墙起跳落在目标平台紧挨墙的一端（10-31：P19→P18 落在 106–116，离 P18 右端 14–24px，
        挨一下就被推回 P19）。方向键一直按到离这一端 wall_land_inset_px 再松，被打也不至于掉下去。"""
        inset = self.p.wall_land_inset_px
        if inset <= 0:
            return None
        tgt = self.graph.platforms[edge.target]
        inset = min(inset, (tgt.x_max - tgt.x_min) / 2)
        return tgt.x_max - inset if edge.direction == 'left' else tgt.x_min + inset

    def _takeoff_and_land(self, edge: Edge, running: bool, release_x: float | None = None) -> int | None:
        key = edge.direction
        self.activity.swap('airborne')
        self.driver.key_down(key)
        if not running:
            self.sleep(self.p.pre_run_ms / 1000)
        base = self._pose()
        jumped = self.clock()
        self._tap("jump", hold_s(self.driver, "jump", 0.08))
        if not self._left_ground(edge, base, jumped):
            self._release(key)
            raise JumpSwallowed()
        # 跳跃键生效后过了顶点：之后的帧读到目标平台就是在下落着陆
        apex = (jumped + self.p.input_latency_ms / 1000 + self.phys.jump_apex_time + .05
                if self.phys is not None else None)
        back = self._hold_until_over(key, edge, timeout=edge.cost + 1.5, after=self.p.leave_ms / 1000,
                                     release_x=release_x, back_after=apex, base_raw_y=base.raw_y)
        landed = self.wait_landing(timeout=1.5, exclude=None, expect=edge.target, descending_after=apex)
        # 起跳后最初几帧仍可能读到源平台：确认真正离开再落地。已确认是跳起后又落回源平台的不再空等
        if landed == edge.source and edge.target != edge.source and not back:
            landed = self.wait_landing(timeout=1.0, exclude=edge.source) or landed
        return landed

    def _left_ground(self, edge: Edge, base, since: float) -> bool:
        """按下跳跃键后 JUMP_CONFIRM_S 内纵向读数升高一格，或读到已离开源平台 / 上了绳：跳起来了。"""
        while True:
            pose = self._pose()
            if (pose.rope_id is not None or pose.platform_id != edge.source
                    or (pose.raw_y is not None and base.raw_y is not None
                        and base.raw_y - pose.raw_y >= ROPE_PROGRESS_PX)):
                return True
            if self.clock() - since >= JUMP_CONFIRM_S:
                return False
            self._tick()

    def _running_takeoff(self, edge: Edge, a: float, b: float) -> str:
        """宽起跳区间：从后方按住方向跑过去，按地面加速模型预测「此刻按跳跃键、生效时人在哪」，
        在区间中点附近直接起跳，不再点按对位、反复停稳（10-31 基线：对位占回位用时 41%）。
        空中水平速度与助跑无关（F17），所以跑着起跳的轨迹与原地起跳相同。

        返回 '' = 方向键已按住、此刻起跳；'inside' = 已停在区间内；'behind' = 不在区间后方或助跑没对上，
        交回原来的停稳对位；其他字符串 = 本边失败。
        """
        sign = 1 if edge.direction == 'right' else -1
        entry, safe_end = (a, b) if sign > 0 else (b, a)
        goal = (a + b) / 2
        x0 = self._wait_still()             # 从静止起跑，加速模型才成立
        if self._ground_preflight(edge.source, edge):
            x0 = self._wait_still()
        if a <= x0 <= b:
            return 'inside'
        if sign * (goal - x0) <= 0:
            # 落地点已越过区间（10-31 仿真：P28→P24 落在 229，去 P23 的区间是 184–209）：
            # 满速退回，按滑行模型提前松键停在区间中点，原地起跳；停偏到中点前方再跑过去
            x0 = self._back_up(edge, goal)
            if x0 is None:
                return 'behind'
            if a <= x0 <= b:
                return 'inside'
            if sign * (goal - x0) <= 0:
                return 'behind'
        pose = self._pose()
        if pose.platform_id != edge.source or pose.rope_id is not None:
            return '起跳源平台已改变'
        latency, step = self.p.input_latency_ms / 1000, 1 / self.p.loop_hz
        walk = self.phys.walk_distance
        start = self.clock()
        limit = abs(goal - x0) / self.walk_speed * 1.6 + 1.
        self.driver.key_down(edge.direction)
        while self.clock() - start < limit:
            pose = self._pose()
            if pose.platform_id != edge.source or pose.rope_id is not None:
                self._release(edge.direction)
                return '助跑离开源平台'
            now = self.clock()
            # 游戏里从 start+latency 起才开始走；帧时刻已走 seen，跳跃键此刻按下、生效时共走 now-start
            seen = walk(max(0., pose.t - start - latency))
            predicted = pose.x + sign * (walk(now - start) - seen)
            ahead = pose.x + sign * (walk(now + step - start) - seen)
            if sign * (predicted - safe_end) > 0:
                self._release(edge.direction)
                return 'behind'
            # 已进区间，且下一拍再按不会更靠近中点：就是这一拍
            if sign * (predicted - entry) >= 0 and abs(ahead - goal) >= abs(predicted - goal):
                if self._landing_threat(edge):
                    # 落点有够得着的怪：交回停稳对位，那里停稳后先清怪再原地起跳
                    self._release(edge.direction)
                    return 'behind'
                return ''
            self._tick()
        self._release(edge.direction)
        return 'behind'

    def _back_up(self, edge: Edge, rest: float) -> float | None:
        """背向起跳方向走到 ``rest`` 附近停下，返回停稳后的 x；源平台后方没有余地时返回 None。"""
        src = self.graph.platforms[edge.source]
        if not src.x_min + self.p.edge_margin <= rest <= src.x_max - self.p.edge_margin:
            return None
        x = self._pose().x
        back = 1 if rest > x else -1
        key = 'right' if back > 0 else 'left'
        latency = self.p.input_latency_ms / 1000
        walk = self.phys.walk_distance
        start = self.clock()
        limit = abs(rest - x) / self.walk_speed * 1.6 + 1.
        self.driver.key_down(key)
        try:
            while self.clock() - start < limit:
                pose = self._pose()
                if pose.platform_id != edge.source or pose.rope_id is not None:
                    return None
                now = self.clock()
                # 此刻松键：生效前还会走 walk(now-start) 减去帧里已走的，再按当时速度滑行
                elapsed = now - start
                speed = min(self.walk_speed, self.phys.walk_accel * elapsed)
                stop = (pose.x + back * (walk(elapsed) - walk(max(0., pose.t - start - latency))
                                         + self.phys.stop_distance(speed)))
                if back * (stop - rest) >= 0:
                    break
                self._tick()
        finally:
            self._release(key)
        return self._wait_still()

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
        self._ground_preflight(edge.source, edge)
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

    def _hold_until_over(self, key: str, edge: Edge, timeout: float, after: float,
                         release_x: float | None = None, back_after: float | None = None,
                         base_raw_y: float | None = None) -> bool:
        """沿规划方向飞行，在下降接近目标表面时释放方向输入。

        客户端空中松键仍保留惯性：不能仅凭横坐标就假定会竖直落下。
        此处只结束方向输入，不保证刹停；实际着陆仍由 wait_landing 验证。
        ``release_x``：指定松键位置（贴墙起跳落地后继续往平台里走），默认按规划落点。
        ``back_after`` / ``base_raw_y``：过了跳跃顶点又读回起跳时的高度、站在源平台上 = 没跳上去落回来了，
        立刻松键返回 True（10-31：P20→P19 落回 P20 后还按着左键顶墙 1s，直到超时）。
        """
        tgt = self.graph.platforms[edge.target]
        if release_x is None:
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
                if (back_after is not None and base_raw_y is not None and self.clock() >= back_after
                        and pose.platform_id == edge.source and pose.rope_id is None
                        and pose.raw_y is not None and abs(pose.raw_y - base_raw_y) <= ROPE_PROGRESS_PX / 2):
                    return True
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
                    return False
                last_y = pose.raw_y
                self._tick()
            return False
        finally:
            self._release(key)

    def _walk_off(self, edge: Edge):
        key = edge.direction
        exit_x = edge.takeoff[1] if key == "right" else edge.takeoff[0]
        if not self.walk_to_x(exit_x - (15 if key == "right" else -15), tolerance=10):
            return None, "走不到平台端点"
        if self._ground_preflight(edge.source, edge):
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

    def _down_jump_x(self, edge: Edge, x: float) -> tuple[float, float, float]:
        """下跳点（垂直落下，落点 = 起跳点）和可选区间。

        离目标平台两端都留 down_jump_land_margin_px：10-31 四次 P11→P18 都在区间右端 104–112 起跳，
        落点离 P18 右端只有 18–26px，有一次落地 0.3s 就被怪推出端点掉到 P20（击退实测 64–97px）。
        这一跳就到导航终点时，直接在终点 x 正上方跳（落地就到位，不必再走）。"""
        lo, hi = edge.takeoff[0] + 5, edge.takeoff[1] - 5
        tgt = self.graph.platforms[edge.target]
        m = self.p.down_jump_land_margin_px
        safe_lo, safe_hi = max(lo, tgt.x_min + m), min(hi, tgt.x_max - m)
        if safe_lo > safe_hi:
            safe_lo, safe_hi = lo, hi              # 区间整段都离边太近：照旧
        goal = self.goal_x if edge.target == getattr(self, 'goal_platform', None) else None
        aim = x if goal is None else goal
        return min(max(aim, safe_lo), safe_hi), safe_lo, safe_hi

    def _down_jump(self, edge: Edge):
        x = self._pose().x
        target, lo, hi = self._down_jump_x(edge, x)
        target = self._clear_of_ropes(target, lo, hi, edge.source)
        if not self.walk_to_x(target, tolerance=8):
            return None, "走不到下跳区间"
        if self._ground_preflight(edge.source, edge):
            if not self.walk_to_x(target, tolerance=8):
                return None, '清怪后走不到下跳区间'
        self.driver.key_down("down")
        self.sleep(0.06)
        self._tap("jump", hold_s(self.driver, "down_jump", 0.1))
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
        sign = -1 if key == "up" else 1          # 纵向读数向下为正
        best = stall_since = seen_at = None
        repressed = False
        while self.clock() - t0 < length / self.climb_speed + self.p.climb_timeout:
            # 10-31：爬绳 3 时黄点叠在梯子贴图上认不出，0.5s 后「定位丢失」松开↑，人物挂在梯子上卡死。
            # 已经在绳上，继续按住方向只会到顶出绳/到底落地，所以暂时没有定位也照爬，直到读到平台或超时。
            pose = self._pose_if_fresh()
            if pose is not None and pose.rope_id is None and pose.platform_id is not None:
                if key == "up" and getattr(pose, 'visual', False):
                    # 11-18：镜头坐标下脚底已经贴着平台表面（挂在绳顶时脚底在表面下方），确认已爬上台子：
                    # 不用再多按 rope_exit_ms 的↑、也不用左右试走确认离绳（F27 是小地图量化才分不出来）
                    self._release(key)
                    landed = self.wait_landing(timeout=1.0)
                    if landed is not None and getattr(self.get_pose(), 'visual', False):
                        self.rope_exit_stats['visual'] += 1
                        log.info('绳顶出绳：镜头坐标确认已站上 P%s，不再多按↑、不试走', landed)
                        return landed
                    self.rope_exit_stats['visual_fallback'] += 1
                    log.info('绳顶出绳：镜头坐标中途丢了，按原来的办法补按↑并试走确认')
                    self.driver.key_down(key)          # 视觉中途丢了：按原来的办法补一次
                    break
                break
            now = self.clock()
            if pose is not None and pose.raw_y is not None:
                # 按纵向进展判卡住（设计 05 §4.4）；读不到定位的空档不计时，重新读到时从头算
                if best is None or seen_at is None or now - seen_at > .5:
                    best, stall_since = pose.raw_y, now
                elif sign * (pose.raw_y - best) >= ROPE_PROGRESS_PX:
                    best, stall_since = pose.raw_y, now
                elif now - stall_since >= ROPE_STALL_S:
                    if repressed:
                        self._release(key)
                        raise MotionAborted(f"爬绳 {ROPE_STALL_S:.1f}s 没有进展（重按一次仍不动）")
                    repressed = True              # 先松开重按一次：按键可能没被游戏收到
                    self._release(key)
                    self.sleep(.1)
                    self.driver.key_down(key)
                    stall_since = self.clock()
                seen_at = now
            self._tick()
        if key == "up":
            self.rope_exit_stats['minimap'] += 1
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
        """抓住了这条绳：ROPE_GRAB_SETTLE_S 内读到这条绳，之后连续 duration 秒都在绳上
        （横跳路过的不会这么久停在绳 x）。

        10-31 基线：松方向那一刻定位还滞后在腾空（读到源平台），原来要求第一帧就在绳上，
        抓住了也判没抓住，松开↑挂在绳上空等 2.4s。"""
        t0 = self.clock()
        since = None
        while self.clock() - t0 < ROPE_GRAB_SETTLE_S + duration:
            now = self.clock()
            if self._pose().rope_id == rope.id:
                since = now if since is None else since
                if now - since >= duration:
                    return True
            else:
                since = None
                if now - t0 >= ROPE_GRAB_SETTLE_S:
                    return False
            self._tick()
        return False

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
            if self._ground_preflight(edge.source, edge):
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
            self._tap("jump", hold_s(self.driver, "jump", 0.08))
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
            if self._ground_preflight(edge.source, edge):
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
