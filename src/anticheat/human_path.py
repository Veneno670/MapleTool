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
        p1 = (sx + 0.3 * dx + bend1 * nx, sy + 0.3 * dy + bend1 * ny)
        p2 = (sx + 0.75 * dx + bend2 * nx, sy + 0.75 * dy + bend2 * ny)
        total = self.duration(dist)
        n = max(2, int(total * self.hz))
        out = []
        for i in range(1, n + 1):
            x, y = bezier((sx, sy), p1, p2, (tx, ty), min_jerk(i / n))
            out.append((total * i / n, x, y))
        if over:
            back = self.rng.uniform(0.08, 0.16)
            m = max(2, int(back * self.hz))
            for i in range(1, m + 1):
                u = min_jerk(i / m)
                out.append((total + back * i / m, tx + (ex - tx) * u, ty + (ey - ty) * u))
        out[-1] = (out[-1][0], ex, ey)
        return out

    def move(self, start: Point, end: Point, cancelled: Callable[[], bool]) -> bool:
        """沿 path 发送绝对坐标；cancelled() 为真立即停下（光标停在已发出的最后一点）。"""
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
