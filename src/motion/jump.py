"""跳跃类动作边：贴墙/助跑起跳、窄平台跳、下跳与落地判定。

从 controller.py 拆出（11-27）：MotionController 继承这个 mixin，用到它的 driver/graph/p/_pose 等成员。
"""

from __future__ import annotations

import logging

from src.input.humanize import hold_s
from src.topology.model import Edge
from src.motion.base import (JUMP_CONFIRM_S, JUMP_RETRIES, JUMP_RETRY_WAIT_S, LANDING_CHECK_PX,
                              ROPE_PROGRESS_PX, JumpSwallowed, reached_then_lost)
from src.motion.preflight import landing_threat

log = logging.getLogger("src.motion.controller")


class JumpMixin:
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
            self._key_down(edge.direction)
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
                    self.sleep(hold_s(self.driver, "jump_retry_wait", JUMP_RETRY_WAIT_S))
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
                self.sleep(hold_s(self.driver, "jump_retry_wait", JUMP_RETRY_WAIT_S))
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
        self._key_down(key)
        if not running:
            self.sleep(hold_s(self.driver, "pre_run", self.p.pre_run_ms / 1000))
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
        self._key_down(edge.direction)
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
        self._key_down(key)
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
        self._key_down(edge.direction)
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
        self._key_down(key)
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
        self._key_down("down")
        self.sleep(hold_s(self.driver, "down_jump_lead", 0.06))
        self._tap("jump", hold_s(self.driver, "down_jump", 0.1))
        self.sleep(hold_s(self.driver, "down_jump_hold", 0.25))
        self._release("down")
        return self.wait_landing(timeout=edge.cost + 1.5, exclude=edge.source), ""
