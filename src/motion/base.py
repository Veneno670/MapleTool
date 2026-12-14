"""运动控制共用的参数、结果类型与常量（从 controller.py 拆出，11-27）。"""

from __future__ import annotations

from dataclasses import dataclass, field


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
    teleport_walk_tail_px: tuple[float, float, float] | None = None  # 接近目标只剩最后几步（如 [35,65,115]）时改走路停稳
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
        kwargs = {}
        for k in cls.__dataclass_fields__:
            if k not in c or c[k] is None:
                continue
            v = c[k]
            if k == "teleport_walk_tail_px":
                if isinstance(v, (list, tuple)) and len(v) == 3:
                    kwargs[k] = (float(v[0]), float(v[1]), float(v[2]))
                elif isinstance(v, (int, float)):
                    fv = float(v)
                    kwargs[k] = (fv, fv, fv)
            else:
                kwargs[k] = float(v)
        return cls(**kwargs)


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
