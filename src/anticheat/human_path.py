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
    return (0.16 + 0.11 * math.log2(1.0 + dist / 30.0)) * math.exp(rng.gauss(0.0, 0.15))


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
            k = self.rng.uniform(0.02, 0.06) * dist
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

    def move(self, start: Point, end: Point, cancelled: Callable[[], bool]) -> bool:
        """沿 path 发送绝对坐标；cancelled() 为真立即停下（光标停在已发出的最后一点）。"""
        dev = getattr(self.backend, "device", None)
        has_stream = dev is not None and hasattr(dev, "streaming_idle_mouse")
        if has_stream:
            dev.streaming_idle_mouse = True
        try:
            t0 = self.clock()
            last = None
            for t, x, y in self.path(start, end):
                wait = t0 + t - self.clock()
                if wait > 0:
                    self.sleep(wait)
                if cancelled():
                    return False
                pt = (int(round(x)), int(round(y)))
                if pt != last:
                    self.backend.move(*pt)
                    last = pt
            return True
        finally:
            if has_stream:
                dev.streaming_idle_mouse = False
