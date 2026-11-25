"""鼠标平时的拟人移动（11-25）。

双机时 PC1 读不到 PC2 的光标，只能靠「上一次发给 ESP32 的绝对坐标」知道光标在哪（Esp32Mouse.cursor，
并存盘跨启动保留）。这里做三件事：

1. HumanMover：从已知位置拟人地挪到目标——三次 Bézier 路径（随机向一侧弯），minimum-jerk 速度曲线
   （起步慢、中间快、收尾慢），时长按 Fitts 定律随距离增长并带随机；偶尔略微冲过头再拉回。
2. IdleMouse：平时每隔一段随机时间（偏右的对数正态）把鼠标挪到画面里一个随机点，光标位置始终已知，
   也不再几个小时一动不动。落点避开左上角小地图、底部状态栏和人物附近，不点击。
3. stage()：测谎预告倒计时（约 3 秒）里，先把鼠标挪到画面中央附近（30 局小游戏开局目标都在
   (682, 365)±10px），不正对目标，免得光标挡住图形影响开局识别；小游戏开始后由 MouseFollower
   等一个反应时间再用原来的 Bézier 追踪滑过去。

只在允许控制、游戏在前台、测谎空闲时动；测谎一开始、失焦或急停，当前这段移动立即停下。
"""
from __future__ import annotations

import json
import logging
import math
import random
import threading
import time
from collections.abc import Callable

from src.input.humanize import HoldSampler

log = logging.getLogger(__name__)

Point = tuple[float, float]


def _min_jerk(tau: float) -> float:
    return 10 * tau ** 3 - 15 * tau ** 4 + 6 * tau ** 5


def _bezier(p0, p1, p2, p3, u: float) -> Point:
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
        """Fitts：0.16 + 0.11·log2(1 + 距离/30) 秒，再乘 e^(0.15z)。600px 约 0.65s。"""
        return (0.16 + 0.11 * math.log2(1 + dist / 30.0)) * math.exp(self.rng.gauss(0.0, 0.15))

    def path(self, start: Point, end: Point) -> list[tuple[float, float, float]]:
        """[(相对开始的秒数, x, y)]，最后一点正好是 end。"""
        sx, sy = start
        ex, ey = end
        dx, dy = ex - sx, ey - sy
        dist = math.hypot(dx, dy)
        if dist < 2:
            return [(0.0, ex, ey)]
        ux, uy = dx / dist, dy / dist
        nx, ny = -uy, ux
        bend1 = max(-0.3, min(0.3, self.rng.gauss(0.0, 0.12))) * dist
        bend2 = bend1 * self.rng.uniform(0.3, 0.9) + self.rng.gauss(0.0, 0.04) * dist
        # 偶尔冲过头一点再拉回（距离够长时）
        over = dist > 120 and self.rng.random() < 0.25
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
            x, y = _bezier((sx, sy), p1, p2, (tx, ty), _min_jerk(i / n))
            out.append((total * i / n, x, y))
        if over:
            back = self.rng.uniform(0.08, 0.16)
            m = max(2, int(back * self.hz))
            for i in range(1, m + 1):
                u = _min_jerk(i / m)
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


class IdleMouse(threading.Thread):
    """平时定时挪鼠标（只在双机时开）+ 测谎预告期间预先就位（两种模式都可用）。"""

    def __init__(self, backend, hwnd: Callable[[], int], allowed: Callable[[], bool],
                 busy: Callable[[], bool], following: Callable[[], bool],
                 player_screen: Callable[[], Point | None], cfg: dict | None = None,
                 wander: bool = True, rng: random.Random | None = None,
                 clock: Callable[[], float] = time.perf_counter):
        super().__init__(daemon=True, name="IdleMouse")
        cfg = cfg or {}
        self.backend, self.hwnd = backend, hwnd
        self.allowed, self.busy, self.following = allowed, busy, following
        self.player_screen = player_screen
        self.rng = rng or random.Random()
        self.clock = clock
        self.mover = HumanMover(backend, self.rng, clock=clock)
        self.wander = bool(wander)
        lo, med, hi = (float(v) * 1000 for v in cfg.get("interval_s", (20, 90, 360)))
        self._interval = HoldSampler({"idle": (lo, med, hi)}, 0.5, self.rng)
        self.region = [float(v) for v in cfg.get("region", (300, 140, 1300, 620))]
        self.avoid_player_px = float(cfg.get("avoid_player_px", 200))
        st = cfg.get("stage") or {}
        self.stage_enabled = bool(st.get("enabled", True))
        self.stage_center = [float(v) for v in st.get("center", (682, 365))]
        self.stage_radius = [float(v) for v in st.get("radius_px", (60, 140))]
        self.stage_delay = [float(v) for v in st.get("delay_s", (0.3, 0.9))]
        self._stop = threading.Event()
        self._lock = threading.Lock()     # 同一时刻只有一段移动
        self.moves = self.jumps = 0

    # ---- 落点 ----
    def pick(self, current_client: Point | None) -> Point:
        x1, y1, x2, y2 = self.region
        player = self.player_screen()
        best = None
        for _ in range(30):
            p = (self.rng.uniform(x1, x2), self.rng.uniform(y1, y2))
            if player is not None and math.hypot(p[0] - player[0], p[1] - (player[1] - 40)) < self.avoid_player_px:
                continue
            if current_client is not None and math.hypot(p[0] - current_client[0], p[1] - current_client[1]) < 120:
                continue
            best = p
            break
        return best or (self.rng.uniform(x1, x2), self.rng.uniform(y1, y2))

    def _client_of(self, hwnd: int, screen: Point | None) -> Point | None:
        if screen is None:
            return None
        origin = self.backend.client_to_screen(hwnd, 0, 0)
        return None if origin is None else (screen[0] - origin[0], screen[1] - origin[1])

    def _go(self, client: Point, cancelled: Callable[[], bool], why: str) -> bool:
        hwnd = self.hwnd()
        pt = self.backend.client_to_screen(hwnd, int(round(client[0])), int(round(client[1])))
        if pt is None:
            return False
        start = self.backend.cursor() if hasattr(self.backend, "cursor") else None
        began = self.clock()
        ok = False
        try:
            if start is None:
                # 第一次用、还不知道光标在哪：只能直接放过去；之后每次都从已知位置平滑移动
                self.backend.move(*pt)
                self.jumps += 1
                log.info("鼠标位置未知，直接放到 %s（%s）", pt, why)
                ok = True
            else:
                ok = self.mover.move(start, pt, cancelled)
                self.moves += 1
        finally:
            flush = getattr(self.backend, "flush", None)
            if flush is not None:
                flush()
            # 每次移动一行结构化记录（实测核对：落点、距离、用时、是否被打断，11-25）
            log.info("鼠标移动记录 %s", json.dumps({
                'why': why, 'start': None if start is None else [int(v) for v in start], 'end': [int(v) for v in pt],
                'dist': None if start is None else round(math.hypot(pt[0] - start[0], pt[1] - start[1]), 1),
                'seconds': round(self.clock() - began, 3), 'ok': bool(ok), 'jumped': start is None}, ensure_ascii=False))
        return ok

    # ---- 平时 ----
    def wander_once(self) -> bool:
        with self._lock:
            hwnd = self.hwnd()
            current = self._client_of(hwnd, self.backend.cursor() if hasattr(self.backend, "cursor") else None)
            target = self.pick(current)
            return self._go(target, lambda: self._stop.is_set() or not self.allowed() or self.busy(), "平时")

    def run(self) -> None:
        if not self.wander:
            return
        next_at = self.clock() + self.rng.uniform(5.0, 15.0)
        while not self._stop.wait(0.5):
            if self.clock() < next_at:
                continue
            if not self.allowed() or self.busy():
                next_at = self.clock() + self.rng.uniform(2.0, 5.0)
                continue
            try:
                self.wander_once()
            except Exception:
                log.exception("平时移动鼠标失败")
            next_at = self.clock() + self._interval.seconds("idle", 90.0)

    # ---- 测谎预告 ----
    def stage_target(self) -> Point:
        r = self.rng.uniform(*self.stage_radius)
        a = self.rng.uniform(0, 2 * math.pi)
        return self.stage_center[0] + r * math.cos(a), self.stage_center[1] + r * math.sin(a)

    def stage(self) -> bool:
        """预告倒计时期间调用（阻塞约 1~2 秒，调用方放到单独线程）：看一眼预告再把鼠标挪到中央附近。
        小游戏一开始（MouseFollower 接管）、失焦或急停就停下。"""
        if not self.stage_enabled:
            return False
        if self._stop.wait(self.rng.uniform(*self.stage_delay)):
            return False
        cancelled = lambda: self._stop.is_set() or not self.allowed() or self.following()
        if cancelled():
            return False
        with self._lock:
            ok = self._go(self.stage_target(), cancelled, "测谎预告")
        log.info("测谎预告：鼠标%s挪到画面中央附近", "已" if ok else "没来得及")
        return ok

    def stage_async(self) -> None:
        threading.Thread(target=self._stage_safe, name="LieMouseStage", daemon=True).start()

    def _stage_safe(self) -> None:
        try:
            self.stage()
        except Exception:
            log.exception("测谎预告期间移动鼠标失败")

    def stop(self) -> None:
        self._stop.set()
