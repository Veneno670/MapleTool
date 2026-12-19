"""瞬移：水平瞬移、跨一级台阶瞬移与瞬移许可。

从 controller.py 拆出（11-27）：MotionController 继承这个 mixin，用到它的 driver/graph/p/_pose 等成员。
"""

from __future__ import annotations

import json
import logging

from src.input.humanize import hold_s
from src.topology.model import Edge
from src.motion.step_teleport import StepTeleportParams, end_is_fall

log = logging.getLogger("src.motion.controller")


class TeleportMixin:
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
        tail = getattr(self, '_current_tail_px', None)
        tail_px = self.p.walk_tolerance if tail is None else max(self.p.walk_tolerance, float(tail))
        if sign * (target - x) < self.p.teleport_px + tail_px:
            return False
        end = platform.x_max if sign > 0 else platform.x_min
        margin = self.p.teleport_fall_margin_px if self._end_is_fall(platform, end) else self.p.edge_margin
        return sign * (end - x) >= self.p.teleport_px + margin

    def _effective_facing(self) -> str | None:
        """人物当前朝向：优先采信晚于上次换向按键加滞后余量的画面确认朝向，否则用按键朝向。"""
        key_facing = getattr(self.driver, 'facing', None)
        vis_facing = getattr(self.driver, 'visual_facing', None)
        vis_at = float(getattr(self.driver, 'visual_facing_at', 0.) or 0.)
        changed_at = float(getattr(self.driver, 'facing_changed_at', 0.) or 0.)
        if vis_facing in ('left', 'right') and vis_at >= changed_at + 0.35:
            return vis_facing
        return key_facing if key_facing in ('left', 'right') else None

    def _sample_tp_hold(self, base_name: str, reverse_name: str, default_s: float, reverse: bool) -> float:
        sampler = getattr(self.driver, 'holds', None)
        if reverse and sampler is not None and reverse_name in sampler.ranges:
            return sampler.seconds(reverse_name, default_s)
        return hold_s(self.driver, base_name, default_s)

    def teleport_toward(self, pose, target: float, *, not_before: float = 0.) -> bool:
        """朝 target 瞬移一次：方向键先按提前量再点瞬移键，随后延续按住方向键再松。
        面向与瞬移方向相反时使用更长且偏右分布的反向提前量与松键延迟，避免瞬移后朝向未转过来。
        返回是否看到跳变；不论成败都计入间隔（被吞的按键游戏不报错）。调用方需要的话自己再按方向键。"""
        not_before = max(float(not_before or 0.), float(getattr(self.driver, 'teleport_ready_at', 0.) or 0.))
        sign = 1 if target > pose.x else -1
        key, other = ('right', 'left') if sign > 0 else ('left', 'right')
        x0 = pose.x
        prev_facing = self._effective_facing()
        already_held = key in self.driver.active
        reverse = (not already_held) and prev_facing in ('left', 'right') and prev_facing != key
        if reverse:
            not_before = max(not_before, float(getattr(self.driver, 'reverse_teleport_ready_at', 0.) or 0.))
        self._release(other)
        lead = None
        if not already_held:
            lead = self._sample_tp_hold("teleport_lead", "teleport_reverse_lead",
                                        self.p.teleport_lead_ms / 1000, reverse)
        # 提前量算进施法完→瞬移间隔；先等再按方向，避免等待期间角色提前走出去。
        wait = not_before - self.clock() - (lead or 0.)
        if wait > 0:
            self.sleep(wait)
            # 等待期间可能被怪击退靠近悬崖或离开平台：发键前复核最新位姿与跌落边距
            fresh = self._pose_if_fresh()
            if fresh is not None:
                pose = fresh
                x0 = pose.x
                if pose.platform_id is None or pose.rope_id is not None:
                    self._release(key)
                    return False
                platform = self.graph.platforms.get(pose.platform_id)
                if platform is not None:
                    end = platform.x_max if sign > 0 else platform.x_min
                    margin = self.p.teleport_fall_margin_px if self._end_is_fall(platform, end) else self.p.edge_margin
                    if sign * (end - x0) < self.p.teleport_px + margin:
                        self._release(key)
                        return False
        # 瞬移会取消技能后摇（11-14 用户）：不等后摇做完，直接按方向+瞬移
        cancel = getattr(self.driver, 'cancel_movement_hold', None)
        in_recovery = bool(cancel) and self.driver.movement_hold_remaining() > 0
        if in_recovery:
            cancel()
            self.teleport_stats['cancelled_recovery'] = self.teleport_stats.get('cancelled_recovery', 0) + 1
        if lead is not None:
            self._key_down(key)
            self.sleep(lead)
        previous = getattr(self, '_last_teleport', None)
        self._last_teleport = pressed = self.clock()
        self.driver.last_teleport_at = pressed
        cast_gap = hold_s(self.driver, 'teleport_to_cast', 0.0)
        if cast_gap > 0:
            self.driver.cast_ready_at = max(float(getattr(self.driver, 'cast_ready_at', 0.) or 0.), pressed + cast_gap)
        last_rel = getattr(self.driver, 'last_cast_release_at', None)
        since_cast_rel = None if last_rel is None else round(pressed - float(last_rel), 3)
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
            # 11-15/12-04/12-18 方向键按到瞬移键按下 release_after 之后再松（反向瞬移适当拉长以覆盖落地转身）
            release_after = self._sample_tp_hold(
                'teleport_release_after', 'teleport_reverse_release_after',
                self.p.teleport_release_after_s, reverse)
            try:
                wait = pressed + release_after - self.clock()
                if wait > 0:
                    self._raw_sleep(wait)
            finally:
                self._release(key)
                # 12-04：被战斗叫停时 _tick 提前抛出，此时刚等完 release_after，零耗时补看一次定位以免误记 jumped=false
                if not jumped:
                    p = self._pose_if_fresh()
                    if p is not None and sign * (p.x - x0) >= .6 * self.p.teleport_px:
                        self.teleport_stats['jumped'] += 1
                        jumped, landed_x = True, p.x
                # 每次瞬移一行结构化记录（实测核对：连续瞬移间隔、同/反向领先、松键延后、瞬移键按住时长、距上次施法松键间隔）
                log.info('瞬移记录 %s', json.dumps({
                    't': round(pressed, 3), 'dir': key, 'prev_facing': prev_facing, 'reverse': reverse,
                    'platform': pose.platform_id, 'x0': round(x0, 1),
                    'target': round(target, 1), 'jumped': jumped,
                    'x1': None if landed_x is None else round(landed_x, 1),
                    'since_prev_s': None if previous is None else round(pressed - previous, 3),
                    'since_cast_release_s': since_cast_rel,
                    'gap_s': round(self._teleport_gap_s, 3), 'lead_ms': None if lead is None else round(lead * 1000, 1),
                    'tap_ms': round(tap * 1000, 1), 'release_after_ms': round(release_after * 1000, 1),
                    'in_recovery': in_recovery,
                    'interrupted': self.cancel.is_set()}, ensure_ascii=False))
        if not jumped:
            if not self.cancel.is_set():
                streak = getattr(self, '_teleport_miss_streak', 0) + 1
                self._teleport_miss_streak = streak
                if streak >= 2:
                    backoff = hold_s(self.driver, 'teleport_miss_backoff', max(self._teleport_gap_s * 1.5, 1.5))
                    self._teleport_gap_s = max(self._teleport_gap_s, backoff)
            log.info('瞬移 %s P%s x %.0f 未见跳变%s（累计 %d/%d）', key, pose.platform_id, x0,
                     '，后摇中' if in_recovery else '', self.teleport_stats['jumped'], self.teleport_stats['used'])
            # 11-15 ESP32：游戏卡着反方向键，朝右连按 4 次瞬移都没跳，人物反而一路往左走下平台。
            # 方向键松开后观察偏右随机时长（默认 ~265ms）：卡着的反方向键会把人物往回带
            start_pose = self._pose_if_fresh()
            moved_back = 0.
            if getattr(self.p, 'phantom_resync', 1) and start_pose is not None:
                probe_s = hold_s(self.driver, 'teleport_miss_probe', 0.25)
                t2 = self.clock()
                while self.clock() - t2 < probe_s:
                    self._raw_sleep(1.0 / self.p.loop_hz)
                    p = self.get_pose()
                    if p is not None and p.ok and p.platform_id is not None:
                        moved_back = max(moved_back, -sign * (p.x - start_pose.x))
            if moved_back >= 15:
                self._resync_key(other, f'瞬移 {key} 没跳反而往回走了 {moved_back:.0f}px')
            return False
        self._teleport_miss_streak = 0
        settle_s = hold_s(self.driver, 'teleport_settle', self.p.teleport_settle_s)
        t1 = self.clock()
        while self.clock() - t1 < settle_s:
            self._tick()          # 期间战斗叫停（追到怪停步出手）就在这里退出，不再按方向键
        return True
