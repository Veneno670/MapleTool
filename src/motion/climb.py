"""绳索：抓绳、爬上/斜爬/爬下与到达平台判定。

从 controller.py 拆出（11-27）：MotionController 继承这个 mixin，用到它的 driver/graph/p/_pose 等成员。
"""

from __future__ import annotations

import logging

from src.input.humanize import hold_s
from src.topology.model import Edge
from src.motion.base import MotionAborted, ROPE_GRAB_SETTLE_S, ROPE_STALL_S, ROPE_PROGRESS_PX

log = logging.getLogger("src.motion.controller")


class ClimbMixin:
    def _climb(self, edge: Edge):
        rope = next(r for r in self.graph.ropes if r.id == edge.rope_id)
        if edge.action == "climb_jump":
            return self._climb_jump(edge, rope)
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
                    self._key_down(key)          # 视觉中途丢了：按原来的办法补一次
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
                    self.sleep(hold_s(self.driver, "rope_repress", 0.1))
                    self._key_down(key)
                    stall_since = self.clock()
                seen_at = now
            self._tick()
        if key == "up":
            self.rope_exit_stats['minimap'] += 1
            # F27：挂在绳最上一格与站在平台上，小地图读数完全相同（量化 16）。
            # 读到平台后继续按住↑，确保真正爬出绳顶
            self.sleep(hold_s(self.driver, "rope_exit", self.p.rope_exit_ms / 1000))
        self._release(key)
        landed = self.wait_landing(timeout=1.5)
        if key == "up" and landed is not None and not self._can_walk():
            self._key_down("up")                  # 仍挂在绳上：再爬一次
            self.sleep(hold_s(self.driver, "rope_exit", self.p.rope_exit_ms / 1000))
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
            self._key_down(key)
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
            self.sleep(hold_s(self.driver, "settle", self.p.settle_ms / 1000))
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

    def _try_direct_grab(self, edge: Edge, rope) -> bool:
        """人已经站在绳/锁链正下方（|x - rope.x| ≤ 14px）时，直接按 ↑ + 跳 原地抓绳，避免先倒走 85px 再折返。"""
        pose = self._pose()
        if pose.platform_id != edge.source or pose.rope_id is not None or abs(pose.x - rope.x) > 14.0:
            return False
        if self._ground_preflight(edge.source, edge):
            pose = self._pose()
            if pose.platform_id != edge.source or pose.rope_id is not None or abs(pose.x - rope.x) > 14.0:
                return False
        self._key_down("up")
        lead_up = hold_s(self.driver, "rope_up_lead", 0.0)
        if lead_up > 0:
            self.sleep(lead_up)
        self._tap("jump", hold_s(self.driver, "jump", 0.08))
        if self._on_rope_steady(rope, 0.25):
            return True
        self._release("up")
        self.wait_landing(timeout=1.0)
        return False

    def _climb_up(self, edge: Edge, rope):
        """F24：斜跳抓绳——助跑后按住↑+跳，抛物线穿过绳 x 时抓住。已在绳正下方时优先尝试原地跳抓。
        极窄平台：依次缩短助跑间隔，次数耗尽后返回失败。"""
        if self._try_direct_grab(edge, rope):
            return self._hold_until_platform("up", rope, edge.target), ""
        return self._climb_up_grab_and_finish(edge, rope, finish=lambda: (self._hold_until_platform("up", rope, edge.target), ""))

    def _climb_jump(self, edge: Edge, rope):
        """悬空锁链（uf=0，如 211042200）：抓绳 → 爬近锁链顶端 → 松开↑、按方向+跳 侧跳上相邻平台。"""
        if self._pose().rope_id == rope.id or self._try_direct_grab(edge, rope):
            return self._finish_climb_jump(edge, rope)
        return self._climb_up_grab_and_finish(edge, rope, finish=lambda: self._finish_climb_jump(edge, rope))

    def _finish_climb_jump(self, edge: Edge, rope):
        length = abs(rope.y2 - rope.y1)
        t0 = self.clock()
        best = stall_since = seen_at = None
        top_y = rope.y1 + 20.0
        self._key_down("up")
        try:
            while self.clock() - t0 < length / self.climb_speed + self.p.climb_timeout:
                pose = self._pose_if_fresh()
                if pose is not None:
                    if pose.rope_id is None and pose.platform_id == edge.target:
                        return edge.target, ""
                    y = getattr(pose, "visual_y", None) if getattr(pose, "visual", False) else pose.raw_y
                    if y is not None and y <= top_y:
                        break
                    now = self.clock()
                    if pose.raw_y is not None:
                        if best is None or seen_at is None or now - seen_at > 0.5:
                            best, stall_since = pose.raw_y, now
                        elif best - pose.raw_y >= ROPE_PROGRESS_PX:
                            best, stall_since = pose.raw_y, now
                        elif now - stall_since >= 0.45 and pose.raw_y <= rope.y1 + 40.0:
                            break   # uf=0 锁链到顶不会出绳，纵向读数停在顶端附近即可侧跳
                        elif now - stall_since >= ROPE_STALL_S:
                            raise MotionAborted("悬空锁链上爬卡住")
                        seen_at = now
                self._tick()
        finally:
            self._release("up")
        dir_gap = hold_s(self.driver, "rope_dir_gap", 0.0)
        if dir_gap > 0:
            self.sleep(dir_gap)
        # 侧跳离绳必须先松↑，按住目标侧方向键 + 跳跃键，飞过落点区间后确认着陆
        side = edge.direction
        if side not in ("left", "right"):
            return None, f"非法侧跳方向 {side!r}"
        self._key_down(side)
        try:
            lead = hold_s(self.driver, "teleport_lead", 0.02)
            if lead > 0:
                self.sleep(lead)
            self._tap("jump", hold_s(self.driver, "rope_side_jump", 0.085))
            self._hold_until_over(side, edge, timeout=edge.cost + 1.5, after=0.05)
        finally:
            self._release(side)
        landed = self.wait_landing(timeout=1.5, expect=edge.target)
        return landed, ""

    def _climb_up_grab_and_finish(self, edge: Edge, rope, finish):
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
            return self._climb_up_diagonal(edge, rope, starts, self.p.rope_run_ms, finish=finish)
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
                                                        attempt_start=offset, retry_base=base,
                                                        finish=finish)
                if landed != edge.source or reason != "多次斜跳仍未抓住绳梯":
                    return landed, reason
            return edge.source, "斜跳抓绳重试已耗尽"
        return edge.source, "没有安全的斜跳起点"

    def _climb_up_diagonal(self, edge: Edge, rope, starts: dict, run_ms: float,
                           cross_bounds: tuple[float, float] | None = None,
                           attempt_start: int = 0, retry_base: int | None = None,
                           finish=None):
        """每档 climb_attempts 次；重试前重新站到安全起点并确认仍在源平台。"""
        if finish is None:
            finish = lambda: (self._hold_until_platform("up", rope, edge.target), "")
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
            self._key_down(key)
            base_run_s = max(0.05, self.p.rope_run_ms / 1000)
            sampled_run_s = hold_s(self.driver, "rope_run", base_run_s)
            run_s = sampled_run_s if run_ms == self.p.rope_run_ms else (run_ms / 1000) * (sampled_run_s / base_run_s)
            self.sleep(run_s)
            if self.cancel.is_set():
                raise MotionAborted("急停")
            self._key_down("up")
            lead_up = hold_s(self.driver, "rope_up_lead", 0.0)
            if lead_up > 0:
                self.sleep(lead_up)
            self._tap("jump", hold_s(self.driver, "jump", 0.08))
            cross_s = hold_s(self.driver, "rope_cross", self.p.rope_cross_ms / 1000)
            if cross_bounds is None:
                self.sleep(cross_s)
            else:
                # 极窄平台不能照搬 500ms 横移：抓绳失败时会越过另一端并掉下。
                # 沿用定位滞后提前量，在安全区边缘前松方向，保持↑尝试抓绳。
                t0 = self.clock()
                sign = -side
                lead = self._lead()
                while self.clock() - t0 < cross_s:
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
                    or (edge.action != "climb_jump" and self._pose().platform_id == edge.target)):
                return finish()
            self._release("up")
            landed = self.wait_landing()
            if landed == edge.target and edge.action != "climb_jump":
                # 平台读数也可能在松键等待期间才出现，不能直接报到位。
                self._key_down("up")
                return finish()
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
                self._tap("right" if step > 0 else "left", hold_s(self.driver, "pulse_on", self.p.pulse_on_ms / 1000))
                self.sleep(hold_s(self.driver, "settle", self.p.settle_ms / 1000))
                pos += step
            if self._pose().platform_id != edge.source:
                return self._pose().platform_id, "试抓时离开了平台"
            self._key_down("down")
            probe_s = hold_s(self.driver, "climb_down_probe", 0.35)
            t0 = self.clock()
            while self.clock() - t0 < probe_s:
                if self._pose().rope_id == rope.id:
                    return self._hold_until_platform("down", rope, edge.target), ""
                self._tick()
            self._release("down")
            dir_gap = hold_s(self.driver, "rope_dir_gap", 0.0)
            if dir_gap > 0:
                self.sleep(dir_gap)
        return edge.source, "多次对准仍未抓住绳梯"
