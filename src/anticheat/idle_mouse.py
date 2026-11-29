"""鼠标平时的拟人移动（11-25）。

双机时 PC1 读不到 PC2 的光标，只能靠「上一次发给 ESP32 的坐标」知道光标在哪（Esp32Mouse.cursor，
并存盘跨启动保留），再用 CursorCheck（cursor_check.py）在采集画面里核对。IdleMouse 做两件事：

1. 平时每隔一段随机时间（偏右的对数正态）把鼠标挪到画面里一个随机点（HumanMover，见 human_path.py），
   光标位置始终已知，也不再几个小时一动不动。落点避开左上角小地图、底部状态栏和人物附近，不点击。
2. stage()：测谎预告倒计时（约 3 秒）里，先把鼠标挪到画面中央附近（30 局小游戏开局目标都在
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

from .cursor_check import CursorCheck
from .human_path import HumanMover, Point

log = logging.getLogger(__name__)


class IdleMouse(threading.Thread):
    """平时定时挪鼠标（只在双机时开）+ 测谎预告期间预先就位（两种模式都可用）。"""

    def __init__(self, backend, hwnd: Callable[[], int], allowed: Callable[[], bool],
                 busy: Callable[[], bool], following: Callable[[], bool],
                 player_screen: Callable[[], Point | None], cfg: dict | None = None,
                 wander: bool = True, rng: random.Random | None = None,
                 clock: Callable[[], float] = time.perf_counter, check: CursorCheck | None = None,
                 patrolling: Callable[[], bool] | None = None):
        super().__init__(daemon=True, name="IdleMouse")
        cfg = cfg or {}
        self.backend, self.hwnd = backend, hwnd
        self.allowed, self.busy, self.following = allowed, busy, following
        # 平时挪动只在巡逻中做：停了巡逻 / 还没开始时用户可能在手动操作（11-27 停巡逻 13 秒后挪了 474px）。
        # 测谎预告不受限（不巡逻时测谎也照样自动解）
        self.patrolling = patrolling or (lambda: True)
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
        self.moves = self.jumps = self.homes = 0
        self.check = check
        self.home_cooldown_s = float(cfg.get("home_cooldown_s", 120))
        self._last_home = -1e9
        self._blocked_since: float | None = None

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
        if start is None and getattr(self.backend, "locate", None) is not None:
            # 双机不知道光标在哪：先在采集画面里找到它、记下来，再照常走 Bézier 路径（11-26）
            found = self.backend.locate(None)
            if found is not None:
                log.info("鼠标位置未知，在采集画面里找到光标 %s", found)
                resync = getattr(self.backend, "resync", None)
                if resync is not None:
                    resync(found)
                start = found
        began = self.clock()
        ok = False
        try:
            if start is None:
                # 第一次用、还不知道光标在哪：只能直接放过去；之后每次都从已知位置平滑移动
                # （相对坐标鼠标会先在采集画面里找光标，找不到就不动）
                self.backend.move(*pt)
                self.jumps += 1
                ok = self.backend.cursor() is not None if hasattr(self.backend, "cursor") else True
                log.info("鼠标位置未知，%s %s（%s）", "直接放到" if ok else "没能移到", pt, why)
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

    # ---- 归位（11-27）----
    def home(self, why: str, force: bool = False) -> bool:
        """整屏都找不到光标（被人挪到游戏窗口外、变成普通箭头等）：把它推到 PC2 屏幕左上角，之后的相对
        移动从 (0, 0) 算。路径按人的速度（Fitts 时长 + minimum-jerk），每步只往左上走（贴边后停在角上）；
        总位移比屏幕大 200px，从哪里出发都能到角上。只有双机相对鼠标才做；调用方持有 self._lock。"""
        begin = getattr(self.backend, "begin_home", None)
        now = self.clock()
        if begin is None or (not force and now - self._last_home < self.home_cooldown_s):
            return False
        if not begin():
            return False
        self._last_home = now
        w, h = self.backend.screen_px()
        start = (w + 200.0, h + 200.0)
        done = False
        t0 = self.clock()
        try:
            px, py = int(start[0]), int(start[1])
            for t, x, y in self.mover.path(start, (0.0, 0.0), overshoot=False):
                wait = t0 + t - self.clock()
                if wait > 0:
                    self.mover.sleep(wait)
                if self._stop.is_set():
                    return False
                nx, ny = int(round(x)), int(round(y))
                self.backend.nudge(min(0, nx - px), min(0, ny - py))
                px, py = min(px, nx), min(py, ny)
            done = True
        finally:
            self.backend.end_home((0, 0) if done else None)
            self.homes += 1
            log.info("光标归位 %s", json.dumps({"why": why, "ok": done, "seconds": round(self.clock() - t0, 3),
                                                "misses": None if self.check is None else self.check.misses},
                                               ensure_ascii=False))
        return done

    def _recheck_before_move(self, why: str, force_home: bool = False) -> None:
        """挪鼠标前：暂停/失焦恢复后先核对一次；整屏找不到、或连续几次都没找到，就归位。调用方持有 self._lock。"""
        check = self.check
        if check is None:
            return
        rec = check.check(why) if check.suspect else None
        if check.lost or (rec is not None and rec["seen"] is None):
            if self.home(f"{why}：整屏找不到光标", force=force_home):
                check.misses = 0
                check.suspect = False

    # ---- 平时 ----
    def _wander_allowed(self) -> bool:
        return bool(self.allowed() and self.patrolling())

    def wander_once(self) -> bool:
        with self._lock:
            self._recheck_before_move("恢复后")
            hwnd = self.hwnd()
            current = self._client_of(hwnd, self.backend.cursor() if hasattr(self.backend, "cursor") else None)
            target = self.pick(current)
            ok = self._go(target, lambda: self._stop.is_set() or not self._wander_allowed() or self.busy(), "平时")
            if ok and self.check is not None:
                # 画面经 PC2 显示、采集卡再到这边约 0.1 秒：只用挪完 0.15 秒之后的帧
                self.check.check("平时", after=self.clock() + 0.15, timeout=1.0)
            return ok

    def run(self) -> None:
        if not self.wander:
            return
        next_at = self.clock() + self.rng.uniform(5.0, 15.0)
        while not self._stop.wait(0.5):
            if self._note_resume():
                next_at = min(next_at, self.clock() + self.rng.uniform(1.5, 4.0))
            if self.clock() < next_at:
                continue
            if not self._wander_allowed() or self.busy():
                next_at = self.clock() + self.rng.uniform(2.0, 5.0)
                continue
            try:
                self.wander_once()
            except Exception:
                log.exception("平时移动鼠标失败")
            next_at = self.clock() + self._interval.seconds("idle", 90.0)

    def _note_resume(self) -> bool:
        """不允许控制（F9 暂停、游戏不在前台、采集画面断开）持续 ≥1 秒后又恢复：这期间光标可能被人挪过，
        标记为可疑，返回 True（调用方把下一次挪动提前，挪之前先核对）。"""
        now = self.clock()
        if not self._wander_allowed():
            if self._blocked_since is None:
                self._blocked_since = now
            return False
        since, self._blocked_since = self._blocked_since, None
        if since is None or now - since < 1.0 or self.check is None:
            return False
        self.check.suspect = True
        log.info("控制恢复（停了 %.0f 秒）：光标可能被挪过，下次挪鼠标前先核对", now - since)
        return True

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
            log.info("测谎预告：没有挪鼠标（%s）", "小游戏已开始" if self.following()
                     else "没开允许控制、F9 暂停中或游戏不在前台" if not self.allowed() else "正在退出")
            return False
        with self._lock:
            if self.check is not None:
                # 挪之前先核对：位置错了就纠正，整屏找不到就先归位，免得测谎跟随整体偏掉（11-27）
                self.check.suspect = True
                self._recheck_before_move("测谎预告", force_home=True)
            if cancelled():
                return False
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
