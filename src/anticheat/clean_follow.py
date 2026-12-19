"""测谎鼠标「清洗 + 拟人习惯跟随」滤波（mouse_smoothing.mode: clean_follow）。

分两层设计：
1. 清洗层（11-29 保留全部安全机制）：
   - 常速度卡尔曼（白噪声加速度 q，坐标噪声 r）估计位置和速度；
   - 跳变与尖峰过滤（jump_px / jump_confirm / jump_hold_s）；
   - 「拿不准先不跟」（unsure_gate：候选分歧 > unsure_spread_px 或置信度 < unsure_conf 时扣住远点、放大测量噪声）。
2. 跟随层（12-03 基于 20 局真人手玩运动学指纹升级，human_habit=True 默认启用）：
   - 原版高刚度二阶弹簧（follow_w=60）会像磁铁一样连续匀速粘滞，且穿透检测噪声导致 1~2px 原地微抖折返；
   - 新版采用「重叠子动作速度调制 + 选择性自然微停 + 手腕惯性防回抽」模型：
     * 连续推进时叠加随机周期（220~480ms）的平滑钟形子动作速度脉冲，保留波谷滑行速度（调制深度 ~0.62、峰均速比 ~1.58）；
     * 在脉冲收尾且处于安全舒适包络内时，按自然概率进入 65~175ms 短微停（累计占比 ~15~22%），目标拉开立即唤醒；
     * 遇轻微过冲或小幅检测晃动时以“顺滑减速/微停”替代“原地反抽”，大幅降低 >90° 方向反转与微抖折返；
     * 叠加轻微手腕弯弓弧偏与水平/垂直速度各向异性（水平比垂直快 ~11%），且每局 begin_round() 采样不同手感画像。
   - 若配置 human_habit: false，可随时切回原版二阶临界阻尼连续跟随。

内部全用浮点，发送时才取整；全部按时间计算，帧率 30~60Hz 均适用。
"""
from __future__ import annotations

import math
import random

import numpy as np

from src.input.humanize import bounded_point

from .human_mouse import _Glide


def _bounded_lognormal(rng, lo: float, med: float, hi: float, sigma: float = 0.34) -> float:
    if hi <= lo or sigma <= 0:
        return min(max(med, lo), hi)
    eff_med = min(max(med, lo + (hi - lo) * 0.08), lo + (hi - lo) * 0.92)
    for _ in range(8):
        draw = lo + (eff_med - lo) * math.exp(sigma * rng.gauss(0.0, 1.0))
        if draw <= hi:
            return draw
    return hi - (hi - eff_med) * rng.uniform(0.02, 0.35)


def _clip_norm(vec: np.ndarray, max_len: float) -> np.ndarray:
    n = float(np.hypot(vec[0], vec[1]))
    if n <= max_len or n < 1e-9:
        return vec
    return vec * (max_len / n)


class CleanFollowFilter:
    """每次 step 计算一个屏幕位置；调度频率由检测循环决定。接口同 HumanPursuitFilter。"""

    GAP_S = 0.25          # 超过这么久没更新：新一轮，重新进场
    MAX_COAST_S = 0.12    # 视觉帧间隙高频插值外推上限（秒）：覆盖 10~30fps 掉帧，视觉真卡死时不盲跑
    ENTRY_PX = 24.0       # 开局/跳变/光标被纠正后离目标超过此值才走滑行（同 human_pursuit）
    RESYNC_PX = 12.0      # 实际光标离内部位置超过此值：以实际光标为准（手动挪过或画面核对纠正过）

    def __init__(self, q: float = 150.0, r: float = 6.0, follow_w: float = 60.0,
                 jump_px: float = 60.0, jump_confirm: int = 3, jump_hold_s: float = 0.15,
                 unsure_spread_px: float = 20.0, unsure_conf: float = 0.5, unsure_r_scale: float = 3.0,
                 unsure_hold_s: float = 0.5, sure_settle_s: float = 0.15, unsure_decay_s: float = 0.6,
                 unsure_gate: bool = True, still_speed: float = 15.0, still_px: float = 3.0,
                 still_release_speed: float = 30.0, still_release_px: float = 5.0,
                 still_moved_s: float = 0.15, still_moved_px: float = 15.0, still_window_s: float = 4.0,
                 human_habit: bool = True, pause_scale: float = 1.0, stroke_tempo: float = 1.0,
                 bow_scale: float = 1.0, rng=None):
        self.q = float(q)
        self.r2 = float(r) ** 2
        self.w = float(follow_w)
        self.jump_px = float(jump_px)
        self.jump_confirm = max(1, int(jump_confirm))
        self.jump_hold_s = float(jump_hold_s)
        self.unsure_spread_px = float(unsure_spread_px)
        self.unsure_conf = float(unsure_conf)
        self.unsure_r_scale = float(unsure_r_scale)
        self.unsure_hold_s = float(unsure_hold_s)
        self.sure_settle_s = float(sure_settle_s)
        self.unsure_decay_s = float(unsure_decay_s)
        self.unsure_gate = bool(unsure_gate)   # False：忽略传进来的把握程度（关掉「拿不准先不跟」）
        self.still_speed = float(still_speed)
        self.still_px = float(still_px)
        self.still_release_speed = float(still_release_speed)
        self.still_release_px = float(still_release_px)
        self.still_moved_s = float(still_moved_s)
        self.still_moved_px = float(still_moved_px)
        self.still_window_s = float(still_window_s)
        # 12-03 真人手动习惯层参数（默认启用；False 回退到原二阶弹簧连续跟随）
        self.human_habit = bool(human_habit)
        self.base_pause_scale = max(0.0, float(pause_scale))
        self.base_stroke_tempo = max(0.4, float(stroke_tempo))
        self.base_bow_scale = max(0.0, float(bow_scale))

        self._anchor: np.ndarray | None = None     # 本局首次冻住时的目标位置（倒计时位置）
        self._round_t0: float | None = None        # 本局开始时刻（begin_round 传入）
        self.rng = rng if rng is not None else random
        # 本轮统计（结束时写日志）：认定跳变次数、丢弃的尖峰点数、因拿不准先不认的帧数
        self.jumps = self.dropped = self.held = 0
        self.shape_moved = False               # 本轮图形是否已经动过（动过即倒计时结束，不再冻结）
        self._sample_round_profile()
        self.reset()

    def _sample_round_profile(self) -> None:
        """每局采样一组轻微不同的手感画像（停顿倾向、子动作节拍、手腕微弧偏置、纵轴略慢系数）。"""
        self._round_pause = self.base_pause_scale * self.rng.uniform(0.70, 1.35)
        self._round_tempo = self.base_stroke_tempo * self.rng.uniform(0.86, 1.16)
        self._round_bow_bias = bounded_point(0.038, -0.05, 0.09, rng=self.rng, sigma_ratio=0.40) * self.base_bow_scale
        self._round_vert_scale = self.rng.uniform(0.88, 0.94)  # 垂直比水平慢 ~10%
        self._round_lead_s = self.rng.uniform(0.025, 0.055)

    def reset(self) -> None:
        self.p: np.ndarray | None = None       # 清洗后的目标位置（屏幕坐标）
        self.v = np.zeros(2)                   # 清洗后的目标速度（px/s）
        self.P = (0.0, 0.0, 0.0)               # 卡尔曼协方差 P00/P01/P11（两轴相同）
        self.out: np.ndarray | None = None     # 输出位置（浮点）
        self.ov = np.zeros(2)                  # 输出速度
        self.last_time: float | None = None
        self._last_obs_time: float | None = None
        self.glide: _Glide | None = None
        self.pending: list[tuple[float, np.ndarray]] = []
        self.sure_since: float | None = None   # 跟踪器从何时起一直有把握（传了把握程度时才用）
        self.holding = False                   # 静止保持中：光标完全不动
        self._fast_s = 0.0                     # 目标速度连续超过放开门限的时长
        self._unsure_now = False               # 本帧跟踪器是否拿不准（冻结只在坐标可信时进入）
        self._reset_habit_state()

    def _reset_habit_state(self) -> None:
        self._ref_smooth: np.ndarray | None = None   # 低通后的柔顺参考点（滤掉卡尔曼残余 3~4Hz 晃动）
        self._pulse_t0 = 0.0
        self._pulse_dur = 0.30
        self._pulse_peak = 1.45
        self._pulse_floor = 0.35
        self._pulse_bow = 0.0
        self._pulse_active = False
        self._pause_active = False
        self._pause_t0 = 0.0
        self._pause_until = 0.0
        self._pause_wake_dist = 20.0
        self._reverse_hold_s = 0.0
        self._last_move_dir: np.ndarray | None = None

    def summary(self) -> dict:
        return {"jumps": self.jumps, "dropped": self.dropped, "held": self.held}

    def reset_stats(self) -> None:
        self.jumps = self.dropped = self.held = 0

    def begin_round(self, now: float | None = None) -> None:
        """新一局小游戏：清统计，重新启用倒计时静止保持，并采样新的单局手感画像。"""
        self.reset_stats()
        self.shape_moved = False
        self._anchor = None
        self._round_t0 = None if now is None else float(now)
        self._sample_round_profile()
        self._reset_habit_state()

    def is_unsure(self, uncertainty) -> bool:
        """uncertainty = (候选分歧 px, 置信度)，任一项可为 None；整个为 None 表示没有这项信息。"""
        if uncertainty is None:
            return False
        spread, conf = uncertainty
        return ((spread is not None and spread > self.unsure_spread_px)
                or (conf is not None and conf < self.unsure_conf))

    # ---------- 清洗 ----------
    def _seed(self, z: np.ndarray) -> None:
        self.p = z.copy()
        self.v = np.zeros(2)
        self.P = (self.r2, 0.0, 1e4)

    def _predict(self, dt: float) -> None:
        P00, P01, P11 = self.P
        self.p = self.p + self.v * dt
        self.P = (P00 + dt * (2 * P01 + dt * P11) + self.q * dt ** 3 / 3,
                  P01 + dt * P11 + self.q * dt ** 2 / 2,
                  P11 + self.q * dt)

    def _update(self, z: np.ndarray, r_scale: float = 1.0) -> None:
        P00, P01, P11 = self.P
        s = P00 + self.r2 * r_scale * r_scale
        k0, k1 = P00 / s, P01 / s
        e = z - self.p
        self.p = self.p + k0 * e
        self.v = self.v + k1 * e
        self.P = ((1 - k0) * P00, (1 - k0) * P01, P11 - k1 * P01)

    def _clean(self, z: np.ndarray, now: float, dt: float, uncertainty=None) -> bool:
        """吃一个坐标；返回 True 表示认定目标换了位置（已重置到新位置）。"""
        self._predict(dt)
        gated = uncertainty is not None         # 传了把握程度：启用「拿不准先不跟」
        unsure = self.is_unsure(uncertainty)
        self._unsure_now = unsure
        if not unsure:
            self.sure_since = now if self.sure_since is None else self.sure_since
        else:
            self.sure_since = None
        if self.jump_px > 0 and math.dist(z, self.p) > self.jump_px:
            self.pending.append((now, z))
            waited = now - self.pending[0][0]
            if gated and waited < self.unsure_hold_s and (
                    unsure or now - self.sure_since < self.sure_settle_s):
                # 拿不准（或刚恢复把握还没稳住）：远处的新坐标先不认，沿原路径滑行，速度慢慢衰减
                self.v = self.v * math.exp(-dt / self.unsure_decay_s)
                self.held += 1
                return False
            recent = [q for _, q in self.pending[-self.jump_confirm:]]
            settled = (len(recent) >= self.jump_confirm
                       and max(math.dist(a, recent[-1]) for a in recent) < self.jump_px / 2)
            if settled or waited >= (self.unsure_hold_s if gated else self.jump_hold_s):
                self._seed(z)
                self.pending = []
                self.jumps += 1
                return True
            return False                       # 先不信，按预测往前推
        if self.pending:                       # 回到预测附近：之前那几个远点是尖峰（或认错后跟回来了）
            self.dropped += len(self.pending)
            self.pending = []
        self._update(z, self.unsure_r_scale if unsure else 1.0)
        return False

    # ---------- 跟随 ----------
    def _follow_spring(self, dt: float) -> None:
        """原版二阶临界阻尼 + 速度前馈（精确离散）。"""
        ref, rv, w = self.p, self.v, self.w
        e = self.out - (ref - rv * dt)         # 参考点本步按 rv 匀速走过来
        ev = self.ov - rv
        dec = math.exp(-w * dt)
        temp = ev + w * e
        e = (e + temp * dt) * dec
        ev = (ev - w * temp * dt) * dec
        self.out = ref + e
        self.ov = ev + rv

    def _start_pulse(self, now: float) -> None:
        """启动一个新的子动作速度调制周期（宽带周期 150~440ms，贴合真人 2.27Hz 宽频节奏）。"""
        self._pulse_active = True
        self._pulse_t0 = now
        # 对数正态宽周期分布：让能量自然铺开在 1.5~6Hz，贴合真人 3.9Hz 频谱重心
        self._pulse_dur = _bounded_lognormal(self.rng, 0.14, 0.25 * self._round_tempo, 0.45, sigma=0.34)
        self._pulse_floor = self.rng.uniform(0.34, 0.52)
        self._pulse_peak = self.rng.uniform(1.36, 1.74)
        if self.base_bow_scale > 0.0:
            self._pulse_bow = bounded_point(self._round_bow_bias, -0.28, 0.28, rng=self.rng, sigma_ratio=0.45)
        else:
            self._pulse_bow = 0.0

    def _enter_pause(self, now: float, *, quick: bool = False) -> None:
        """进入短微停态：光标完全停手不吐微抖像素，等目标拉开舒适区或计时到点再推进。"""
        self._pause_active = True
        self._pause_t0 = now
        self.ov = np.zeros(2)
        self._reverse_hold_s = 0.0
        if quick:
            dur = _bounded_lognormal(self.rng, 0.050, 0.066, 0.098, sigma=0.34)
            wake = self.rng.uniform(14.0, 19.0)
        else:
            dur = _bounded_lognormal(self.rng, 0.056, 0.088 * self._round_pause, 0.175, sigma=0.34)
            wake = max(11.0, min(20.0, self.rng.uniform(12.5, 17.5) * (0.82 + 0.18 * self._round_pause)))
        self._pause_until = now + dur
        self._pause_wake_dist = wake

    def _follow_habit(self, dt: float, now: float) -> None:
        """真人手动习惯跟随：柔和参考点 + 重叠子动作脉冲 + 选择性短微停 + 防微抖反冲。"""
        # 1) 对清洗后的目标做轻度 30ms 一阶柔顺滤波（抑制检测器高频毛刺，同时保持低滞后）
        lead = np.zeros(2) if self._unsure_now else _clip_norm(self.v * self._round_lead_s, 10.0)
        raw_ref = self.p + lead
        if self._ref_smooth is None:
            self._ref_smooth = raw_ref.copy()
        else:
            a_ref = 1.0 - math.exp(-dt / 0.030)
            self._ref_smooth = self._ref_smooth + a_ref * (raw_ref - self._ref_smooth)

        err = self._ref_smooth - self.out
        dist = float(np.hypot(err[0], err[1]))
        dist_true = math.dist(self.out, self.p)
        spd_t = float(np.hypot(self.v[0], self.v[1]))

        # 2) 微停态处理（对应真人活跃期 ~15~20% 的 >=60ms 短暂停顿，单次 p50 ~95ms）
        if self._pause_active:
            elapsed_p = now - self._pause_t0
            if dist_true >= 23.0:
                self._pause_active = False
                self._start_pulse(now)
            elif elapsed_p >= 0.055 and dist_true >= self._pause_wake_dist:
                self._pause_active = False
                self._start_pulse(now)
            elif now >= self._pause_until:
                if dist_true >= 3.0 or (spd_t >= 20.0 and dist_true >= 2.0):
                    self._pause_active = False
                    self._start_pulse(now)
                else:
                    # 目标基本停在准星下：继续安心静止，不发 1px 颤动
                    self.ov = np.zeros(2)
                    return
            else:
                self.ov = np.zeros(2)
                return

        # 3) 脉冲周期管理：一个子动作周期结束时，决定“平滑叠接下一笔”还是“短暂微停”
        if not self._pulse_active:
            self._start_pulse(now)
        tau = (now - self._pulse_t0) / max(1e-3, self._pulse_dur)
        if tau >= 1.0:
            # 只有当前处于安全距离内，且按本局停顿倾向命中概率时才微停；否则自然无缝接下一笔脉冲
            p_pause = max(0.0, min(0.75, 0.44 * self._round_pause))
            if self._round_pause > 0.01 and dist_true < 16.5 and self.rng.random() < p_pause:
                self._enter_pause(now, quick=False)
                return
            self._start_pulse(now)
            tau = 0.0

        # 4) 钟形子动作速度包络（波谷保留 floor≈0.42，波峰 peak≈1.55 → 调制深度 ~0.62）
        bell = math.sin(math.pi * max(0.0, min(1.0, tau))) ** 1.35
        pulse_gain = self._pulse_floor + (self._pulse_peak - self._pulse_floor) * bell

        # 5) 离得较远时自动弱化波谷降速，保证急转与快速机动段紧跟不掉出安全圈
        if dist_true > 19.0:
            urgency = min(1.0, (dist_true - 19.0) / 14.0)
            pulse_gain = pulse_gain * (1.0 - urgency) + max(1.18, pulse_gain) * urgency

        # 静态极近死区：目标停下且误差 < 2.2px 时平滑收停，杜绝原地 1px 抖抽
        if spd_t < 15.0 and dist_true < 2.2:
            self.ov = self.ov * math.exp(-dt / 0.030)
            if float(np.hypot(self.ov[0], self.ov[1])) < 6.0:
                self.ov = np.zeros(2)
                return
            self.out = self.out + self.ov * dt
            return

        # 组合基础追踪期望速度（比例增益 7.2/s + 0.85*v 前馈，稳态贴近且保留脉冲节奏）
        base_vel = 7.2 * err + 0.85 * self.v
        # 叠加轻微手腕弯弓（垂直于推进方向、随钟形波自然起落，急追时衰减）
        b_spd = float(np.hypot(base_vel[0], base_vel[1]))
        if b_spd > 25.0 and dist > 5.0 and self._pulse_bow != 0.0:
            u_dir = base_vel / b_spd
            nrm = np.array([-u_dir[1], u_dir[0]], dtype=np.float64)
            arc_scale = self._pulse_bow * math.sin(math.pi * max(0.0, min(1.0, tau))) * min(1.0, dist / 20.0)
            if dist_true > 26.0:
                arc_scale *= max(0.0, 1.0 - (dist_true - 26.0) / 16.0)
            base_vel = base_vel + (b_spd * arc_scale) * nrm

        des_vel = base_vel * pulse_gain
        # 轻微手腕各向异性（水平快、垂直约慢 10%）
        des_vel[1] *= self._round_vert_scale

        # 限速保护（防瞬时爆冲，正常追踪最高 ~380px/s，急追允许更高）
        max_spd = 380.0 if dist_true < 30.0 else 640.0
        des_vel = _clip_norm(des_vel, max_spd)

        # 6) 防原地微抖反冲：若期望速度突然与当前运动方向夹角 >95° 且距离不远，先减速/短停确认再转出
        cur_spd = float(np.hypot(self.ov[0], self.ov[1]))
        des_spd = float(np.hypot(des_vel[0], des_vel[1]))
        if cur_spd > 22.0 and des_spd > 10.0:
            cos_turn = float(np.dot(self.ov, des_vel)) / (cur_spd * des_spd)
            if cos_turn < -0.15 and dist_true < 22.0:
                self._reverse_hold_s += dt
                if self._reverse_hold_s < 0.050:
                    self.ov = self.ov * math.exp(-dt / 0.022)
                    if float(np.hypot(self.ov[0], self.ov[1])) < 14.0 and self._round_pause > 0.01:
                        self._enter_pause(now, quick=True)
                        return
                    self.out = self.out + self.ov * dt
                    return
            else:
                self._reverse_hold_s = 0.0
        else:
            self._reverse_hold_s = 0.0

        # 7) 手腕物理惯性平滑（时间常数 ~28ms：保留 2~6Hz 人手节奏，滤掉高频锯齿抖动）
        a_vel = 1.0 - math.exp(-dt / 0.028)
        self.ov = self.ov + a_vel * (des_vel - self.ov)

        step_vec = self.ov * dt
        step_len = float(np.hypot(step_vec[0], step_vec[1]))
        ov_spd = float(np.hypot(self.ov[0], self.ov[1]))
        if step_len > 1e-6:
            s_dir = step_vec / step_len
            if (self._last_move_dir is not None and ov_spd < 90.0
                    and float(np.dot(s_dir, self._last_move_dir)) < -0.25 and dist_true < 12.0):
                self.ov = self.ov * 0.5
                return
            self._last_move_dir = s_dir

        self.out = self.out + step_vec

    def _follow(self, dt: float, now: float) -> None:
        if self.still_px > 0 and not self.shape_moved:
            speed = math.hypot(*self.v)
            dist = math.dist(self.out, self.p)
            # 图形真的开始移动（小游戏开始）：速度持续超过门限，或离开倒计时位置较远 → 本局不再冻结
            self._fast_s = self._fast_s + dt if speed > self.still_release_speed else 0.0
            if self._fast_s >= self.still_moved_s or (
                    self._anchor is not None and math.dist(self.p, self._anchor) > self.still_moved_px):
                self.shape_moved = True
                self.holding = False
                self._reset_habit_state()
            elif self.holding:
                if speed <= self.still_release_speed and dist <= self.still_release_px:
                    return                     # 倒计时，目标没动：一个像素都不发
                self.holding = False           # 解冻、照常跟随；只是小幅挪动的话，停稳后还会再冻住
                self._reset_habit_state()
            elif (speed < self.still_speed and dist < self.still_px
                  and math.hypot(*self.ov) < self.still_speed
                  and not self.pending and not self._unsure_now):
                # 只在坐标稳定可信时冻结：跟踪器拿不准、或有远点正被扣着待确认时不冻
                self.holding = True
                self.ov = np.zeros(2)
                self._reset_habit_state()
                if self._anchor is None:
                    self._anchor = self.p.copy()
                return

        if self.human_habit and (self.shape_moved or self.still_px <= 0):
            self._follow_habit(dt, now)
        else:
            self._follow_spring(dt)

    def _advance_glide(self, dt: float, now: float) -> None:
        self.holding = False               # 滑行中光标在动：不算冻住（滑完到了目标上，停稳了会再冻住）
        pos, done = self.glide.point(self.p, now)
        end_vel = (pos - self.out) / dt
        if done:
            self.ov = np.zeros(2) if not self.shape_moved else (0.55 * self.v + 0.25 * _clip_norm(end_vel, 220.0))
        else:
            self.ov = end_vel
        self.out = pos
        if done:
            self.glide = None
            self._reset_habit_state()

    def _sync_cursor(self, cursor) -> bool:
        if cursor is None:
            return False
        c = np.asarray(cursor, dtype=np.float64)
        if self.out is None or math.dist(c, self.out) > self.RESYNC_PX:
            moved_away = self.out is not None
            self.out = c
            self.ov = np.zeros(2)
            self.glide = None
            self._reset_habit_state()
            return moved_away
        return False

    def advance(self, current_time: float, cursor=None) -> tuple[float, float] | None:
        """视觉帧之间按高频时钟推进平滑器（不注入陈旧观测，仅按卡尔曼半群外推目标并推进跟随层）。
        返回屏幕浮点坐标；尚未收到首帧观测或视觉超过 MAX_COAST_S 未更新时返回 None。"""
        if self.p is None or self.out is None or self.last_time is None or self._last_obs_time is None:
            return None
        now = float(current_time)
        if now <= self.last_time:
            return None
        if now - self._last_obs_time > self.MAX_COAST_S or now - self.last_time > self.GAP_S:
            return None
        dt = max(1e-4, min(0.05, now - self.last_time))
        self.last_time = now
        if (not self.shape_moved and self._round_t0 is not None
                and now - self._round_t0 >= self.still_window_s):
            self.shape_moved = True
            self.holding = False
        self._predict(dt)
        if self._unsure_now and self.pending:
            self.v = self.v * math.exp(-dt / self.unsure_decay_s)
        moved_away = self._sync_cursor(cursor)
        if moved_away and math.dist(self.p, self.out) > self.ENTRY_PX:
            self.glide = _Glide(self.out, self.p, now, dt, self.rng)
            self._reset_habit_state()
        if self.glide is not None:
            self._advance_glide(dt, now)
            return self._finish()
        self._follow(dt, now)
        return self._finish()

    def step(self, target_screen_point, current_time: float, cursor=None,
             uncertainty=None) -> tuple[float, float]:
        """target_screen_point：跟踪器目标（屏幕坐标）；cursor：实际光标（双机为上次发出的点），读不到时为 None；
        uncertainty：跟踪器的 (候选分歧 px, 置信度)，传了才启用「拿不准先不跟」。"""
        now = float(current_time)
        if self.last_time is not None:
            if now <= self.last_time and (self._last_obs_time is None or now <= self._last_obs_time):
                return self._finish()
            if now - self.last_time > self.GAP_S:
                self.reset()
        fresh = self.last_time is None
        dt = 0.016 if fresh else max(1e-4, min(0.1, max(0.0, now - self.last_time)))
        self.last_time = max(now, self.last_time) if self.last_time is not None else now
        self._last_obs_time = now
        z = np.asarray(target_screen_point, dtype=np.float64)
        if not self.unsure_gate:
            uncertainty = None
        if (not self.shape_moved and self._round_t0 is not None
                and now - self._round_t0 >= self.still_window_s):
            self.shape_moved = True            # 倒计时冻结的时间上限到了：本局不再冻结
            self.holding = False
        jumped = False
        if self.p is None:
            self._seed(z)
        else:
            jumped = self._clean(z, now, dt, uncertainty)
        moved_away = self._sync_cursor(cursor)
        if self.out is None:
            self.out = self.p.copy()           # 读不到光标：从目标开始（同 human_pursuit）
        if (fresh or jumped or moved_away) and math.dist(self.p, self.out) > self.ENTRY_PX:
            self.glide = _Glide(self.out, self.p, now, dt, self.rng)
            self._reset_habit_state()
        if self.glide is not None:
            self._advance_glide(dt, now)
            return self._finish()
        self._follow(dt, now)
        return self._finish()

    def _finish(self) -> tuple[float, float]:
        return float(self.out[0]), float(self.out[1])
