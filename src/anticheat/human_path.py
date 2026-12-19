"""拟人鼠标路径的共用公式（11-25 平时挪鼠标、11-26 测谎开局滑行共用）。

- 时长按 Fitts 定律随距离增长并带随机：0.16 + 0.11·log2(1 + 距离/30) 秒，再乘 e^(0.15z)，600px 约 0.65s；
- 进度走 minimum-jerk（起步慢、中间快、收尾慢）；
- 三次 Bézier，两个控制点在 30%/75% 处随机往同一侧弯。

HumanMover：从已知位置拟人地挪到目标并逐点发送绝对坐标（平时挪鼠标、测谎预告就位、归位都用它）。
"""
from __future__ import annotations

import math
import random
import time
from collections.abc import Callable

from src.input.humanize import HoldSampler, bounded_offset, bounded_point

Point = tuple[float, float]


def min_jerk(tau: float) -> float:
    return 10.0 * tau ** 3 - 15.0 * tau ** 4 + 6.0 * tau ** 5


def fitts_seconds(dist: float, rng) -> float:
    base = 0.16 + 0.11 * math.log2(1.0 + dist / 30.0)
    mult = None
    for _ in range(8):
        draw = math.exp(rng.gauss(0.0, 0.15))
        if 0.72 <= draw <= 1.48:
            mult = draw
            break
    if mult is None:
        mult = bounded_point(1.0, 0.72, 1.48, rng=rng)
    return base * mult


def bends(rng) -> tuple[float, float]:
    """两个控制点相对距离的侧向偏移比例（同号居多：路径整体往一侧弯）。"""
    bend1 = max(-0.3, min(0.3, rng.gauss(0.0, 0.12)))
    return bend1, bend1 * rng.uniform(0.3, 0.9) + rng.gauss(0.0, 0.04)


def bezier(p0, p1, p2, p3, u: float) -> Point:
    a, b, c, d = (1 - u) ** 3, 3 * (1 - u) ** 2 * u, 3 * (1 - u) * u ** 2, u ** 3
    return (a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0],
            a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1])


class HumanMover:
    def __init__(self, backend, rng: random.Random | None = None, hz: float = 60.0,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.perf_counter):
        self.backend = backend
        self.rng = rng or random.Random()
        self.hz = float(hz)
        self.sleep, self.clock = sleep, clock
        self._overshoot_sampler = HoldSampler({"dwell": (18.0, 30.0, 62.0), "back": (85.0, 118.0, 185.0)},
                                              0.5, self.rng)

    def duration(self, dist: float) -> float:
        return fitts_seconds(dist, self.rng)

    def path(self, start: Point, end: Point, overshoot: bool = True) -> list[tuple[float, float, float]]:
        """[(相对开始的秒数, x, y)]，最后一点正好是 end。overshoot=False：不冲过头（归位用）。"""
        sx, sy = start
        ex, ey = end
        dx, dy = ex - sx, ey - sy
        dist = math.hypot(dx, dy)
        if dist < 2:
            return [(0.0, ex, ey)]
        ux, uy = dx / dist, dy / dist
        nx, ny = -uy, ux
        bend1, bend2 = (b * dist for b in bends(self.rng))
        # 偶尔冲过头一点再拉回（距离够长时）
        over = overshoot and dist > 120 and self.rng.random() < 0.25
        tx, ty = ex, ey
        if over:
            k = bounded_point(0.036, 0.018, 0.062, self.rng) * dist
            tx, ty = ex + ux * k + nx * self.rng.gauss(0, 2), ey + uy * k + ny * self.rng.gauss(0, 2)
        t1 = bounded_point(0.30, 0.22, 0.38, self.rng)
        t2 = bounded_point(0.75, 0.66, 0.84, self.rng)
        p1 = (sx + t1 * dx + bend1 * nx, sy + t1 * dy + bend1 * ny)
        p2 = (sx + t2 * dx + bend2 * nx, sy + t2 * dy + bend2 * ny)
        total = self.duration(dist)
        n = max(2, int(total * self.hz))
        out = []
        for i in range(1, n + 1):
            x, y = bezier((sx, sy), p1, p2, (tx, ty), min_jerk(i / n))
            out.append((total * i / n, x, y))
        if over:
            dwell = self._overshoot_sampler.seconds("dwell", 0.030)
            back = self._overshoot_sampler.seconds("back", 0.118)
            pdx, pdy = ex - tx, ey - ty
            pdist = math.hypot(pdx, pdy)
            if pdist >= 1.0:
                pnx, pny = -pdy / pdist, pdx / pdist
                arc = bounded_offset(self.rng, 0.20) * pdist
            else:
                pnx, pny, arc = 0.0, 0.0, 0.0
            q1 = (tx + 0.32 * pdx + arc * pnx, ty + 0.32 * pdy + arc * pny)
            q2 = (tx + 0.72 * pdx + arc * 0.5 * pnx, ty + 0.72 * pdy + arc * 0.5 * pny)
            m = max(2, int(back * self.hz))
            for i in range(1, m + 1):
                u = min_jerk(i / m)
                qx, qy = bezier((tx, ty), q1, q2, (ex, ey), u)
                out.append((total + dwell + back * i / m, qx, qy))
        out[-1] = (out[-1][0], ex, ey)
        return out

    def circle_path(self, start: Point, *, rx: float, ry: float, turns: float = 1.25,
                    clockwise: bool = True, tilt: float = 0.0,
                    duration: float | None = None) -> list[tuple[float, float, float]]:
        """手绘感不规则小圈路径：精确从 start 起步，起步慢/中间快/收尾慢，带轻微手腕扁率与漂移。"""
        sx, sy = float(start[0]), float(start[1])
        rx, ry = max(8.0, float(rx)), max(8.0, float(ry))
        turns = max(0.5, float(turns))
        sign = 1.0 if clockwise else -1.0
        theta0 = self.rng.uniform(0.0, 2.0 * math.pi)
        ct, st = math.cos(tilt), math.sin(tilt)
        # 反推出圆心，保证 angle=theta0 时严格落在 start
        lx0, ly0 = rx * math.cos(theta0), ry * math.sin(theta0)
        cx = sx - (lx0 * ct - ly0 * st)
        cy = sy - (lx0 * st + ly0 * ct)
        # 轻微低频手绘起伏（仅在中间段生效，起点为 0）与轻微圆心漂移
        w2 = self.rng.uniform(0.03, 0.08)
        w3 = self.rng.uniform(0.02, 0.06)
        p2 = self.rng.uniform(0.0, 2.0 * math.pi)
        p3 = self.rng.uniform(0.0, 2.0 * math.pi)
        drift_x = self.rng.gauss(0.0, 5.0)
        drift_y = self.rng.gauss(0.0, 5.0)
        # 估算椭圆周长并映射为自然手腕甩圈时长
        perim = math.pi * (3.0 * (rx + ry) - math.sqrt(max(1.0, (3.0 * rx + ry) * (rx + 3.0 * ry))))
        arc_len = perim * turns
        if duration is None:
            speed = bounded_point(500.0, 320.0, 760.0, rng=self.rng)
            duration = max(0.45, min(1.85, arc_len / speed))
        total = float(duration)
        n = max(12, int(total * self.hz))
        out = []
        for i in range(1, n + 1):
            tau = i / n
            u = min_jerk(tau)
            ang = theta0 + sign * 2.0 * math.pi * turns * u
            env = math.sin(math.pi * min(1.0, max(0.0, u)))
            r_mod = 1.0 + env * (w2 * math.sin(2.0 * (ang - theta0) + p2)
                                 + w3 * math.cos(3.0 * (ang - theta0) + p3))
            lx = rx * r_mod * math.cos(ang)
            ly = ry * r_mod * math.sin(ang)
            x = cx + drift_x * u + (lx * ct - ly * st)
            y = cy + drift_y * u + (lx * st + ly * ct)
            out.append((total * tau, x, y))
        return out

    def wiggle_path(self, start: Point, *, angle: float, amplitude: float, cycles: int = 2,
                    duration: float | None = None) -> list[tuple[float, float, float]]:
        """手搭鼠标无意识小幅来回轻晃：沿随机方向往返 2~3 次，带轻微手腕弧摆与非对称收尾。"""
        sx, sy = float(start[0]), float(start[1])
        amp = max(14.0, float(amplitude))
        cycles = max(2, min(4, int(cycles)))
        ux, uy = math.cos(angle), math.sin(angle)
        nx, ny = -uy, ux
        # 生成往返折返点序列（每次幅度自然略有差异，终点不必回到原像素）
        waypoints: list[Point] = [(sx, sy)]
        direction = 1.0 if self.rng.random() < 0.5 else -1.0
        half_strokes = cycles * 2
        for k in range(half_strokes):
            scale = bounded_point(0.82 if k == half_strokes - 1 else 1.0, 0.55, 1.15, rng=self.rng)
            if k == 0:
                offset = direction * amp * 0.55 * scale
            elif k == half_strokes - 1:
                offset = direction * amp * bounded_point(0.18, -0.25, 0.45, rng=self.rng)
            else:
                offset = direction * amp * 0.5 * scale
            lateral = self.rng.gauss(0.0, amp * 0.08)
            waypoints.append((sx + ux * offset + nx * lateral, sy + uy * offset + ny * lateral))
            direction = -direction
        # 每段折返用微弧平滑拼接，总时长按各段距离自然分配
        seg_dists = [max(4.0, math.hypot(b[0] - a[0], b[1] - a[1])) for a, b in zip(waypoints, waypoints[1:])]
        total_dist = sum(seg_dists)
        if duration is None:
            speed = bounded_point(360.0, 220.0, 560.0, rng=self.rng)
            duration = max(0.45, min(1.55, total_dist / speed))
        total = float(duration)
        out: list[tuple[float, float, float]] = []
        t_acc = 0.0
        for (ax, ay), (bx, by), d in zip(waypoints, waypoints[1:], seg_dists):
            seg_t = total * (d / total_dist)
            n = max(4, int(round(seg_t * self.hz)))
            dx, dy = bx - ax, by - ay
            snx, sny = -dy / d, dx / d
            bow = bounded_offset(self.rng, 0.14) * d
            p1 = (ax + 0.33 * dx + bow * snx, ay + 0.33 * dy + bow * sny)
            p2 = (ax + 0.67 * dx + bow * 0.8 * snx, ay + 0.67 * dy + bow * 0.8 * sny)
            for i in range(1, n + 1):
                tau = i / n
                px, py = bezier((ax, ay), p1, p2, (bx, by), min_jerk(tau))
                out.append((t_acc + seg_t * tau, px, py))
            t_acc += seg_t
        return out

    def follow_path(self, start: Point, points: list[tuple[float, float, float]],
                    cancelled: Callable[[], bool],
                    *, soft_cancelled: Callable[[], bool] | None = None) -> bool:
        """沿已生成的 [(t, x, y)] 逐点发送坐标；cancelled() 硬停，soft_cancelled() 温和 3 步减速收尾。"""
        if not points:
            return True
        dev = getattr(self.backend, "device", None)
        has_stream = dev is not None and hasattr(dev, "streaming_idle_mouse")
        if has_stream:
            dev.streaming_idle_mouse = True
        try:
            t0 = self.clock()
            last = None
            prev_xy = (float(start[0]), float(start[1]))
            cur_xy = prev_xy
            step_dt = 1.0 / max(1.0, self.hz)
            for t, x, y in points:
                wait = t0 + t - self.clock()
                if wait > 0:
                    self.sleep(wait)
                if cancelled():
                    return False
                if soft_cancelled is not None and soft_cancelled():
                    vx, vy = cur_xy[0] - prev_xy[0], cur_xy[1] - prev_xy[1]
                    if math.hypot(vx, vy) >= 0.5:
                        cx, cy = cur_xy
                        if self.hz <= 75.0:
                            decays = (0.55, 0.25, 0.08)
                        else:
                            n_coast = max(3, min(8, int(round(0.050 * self.hz))))
                            decays = tuple(math.exp(-k * step_dt / 0.018) for k in range(1, n_coast + 1))
                        for decay in decays:
                            self.sleep(step_dt)
                            if cancelled():
                                return False
                            cx += vx * decay
                            cy += vy * decay
                            pt = (int(round(cx)), int(round(cy)))
                            if pt != last:
                                self.backend.move(*pt)
                                last = pt
                    return False
                pt = (int(round(x)), int(round(y)))
                prev_xy, cur_xy = cur_xy, (float(x), float(y))
                if pt != last:
                    self.backend.move(*pt)
                    last = pt
            return True
        finally:
            if has_stream:
                dev.streaming_idle_mouse = False

    def move(self, start: Point, end: Point, cancelled: Callable[[], bool],
             *, soft_cancelled: Callable[[], bool] | None = None) -> bool:
        """沿 path 发送绝对坐标；cancelled() 为真立即停下（测谎/急停/右手方向键）。
        soft_cancelled() 为真时（仅左手按攻击键等非紧急打断），沿当前切向速度做 3 步约 50ms 的自然减速收尾，
        避免刚动 20ms 就原地急刹；收尾期间一旦触发 cancelled() 仍立即停下。"""
        return self.follow_path(start, self.path(start, end), cancelled, soft_cancelled=soft_cancelled)
