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
