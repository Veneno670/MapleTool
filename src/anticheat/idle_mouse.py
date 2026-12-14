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

from src.input.humanize import HoldSampler, bounded_point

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
                 patrolling: Callable[[], bool] | None = None,
                 keyboard_busy: Callable[[], bool] | None = None,
                 keyboard_active: Callable[[], bool] | None = None):
        super().__init__(daemon=True, name="IdleMouse")
        cfg = cfg or {}
        self.backend, self.hwnd = backend, hwnd
        self.allowed, self.busy, self.following = allowed, busy, following
        # 12-04 防三只手：keyboard_busy 控制起手门控（方向键刚松开不久不挪鼠标），keyboard_active 控制挪动中途有移动键即停手
        self.keyboard_busy = keyboard_busy or (lambda: False)
        self.keyboard_active = keyboard_active or self.keyboard_busy
        # 平时挪动只在巡逻中做：停了巡逻 / 还没开始时用户可能在手动操作（11-27 停巡逻 13 秒后挪了 474px）。
        # 测谎预告不受限（不巡逻时测谎也照样自动解）
        self.patrolling = patrolling or (lambda: True)
        self.player_screen = player_screen
        self.rng = rng or random.Random()
        self.clock = clock
        self.mover = HumanMover(backend, self.rng, clock=clock)
        self.wander = bool(wander)
        lo, med, hi = (float(v) * 1000 for v in cfg.get("interval_s", (20, 90, 360)))
        self._interval = HoldSampler({"idle": (lo, med, hi), "retry": (1500.0, 3000.0, 7000.0),
                                      "resume": (1500.0, 2600.0, 5000.0)}, 0.5, self.rng)
        self._mouse_sampler = HoldSampler({"home_dwell": (50.0, 82.0, 155.0), "micro_step": (35.0, 68.0, 135.0)},
                                          0.5, self.rng)
        self.region = [float(v) for v in cfg.get("region", (300, 140, 1300, 620))]
        self.avoid_player_px = float(cfg.get("avoid_player_px", 200))
        # 每次运行生成 2~3 个自然的「停放舒适区」中心（偏右/中右常见停鼠习惯），打破 5 小时画出的精确均匀矩形
        x1, y1, x2, y2 = self.region
        w, h = x2 - x1, y2 - y1
        self._rest_centers = [
            (x1 + w * self.rng.uniform(0.55, 0.88), y1 + h * self.rng.uniform(0.25, 0.78)),
            (x1 + w * self.rng.uniform(0.15, 0.50), y1 + h * self.rng.uniform(0.20, 0.80)),
            (x1 + w * self.rng.uniform(0.30, 0.85), y1 + h * self.rng.uniform(0.45, 0.85)),
        ]
        st = cfg.get("stage") or {}
        self.stage_enabled = bool(st.get("enabled", True))
        self.stage_center = [float(v) for v in st.get("center", (682, 365))]
        self.stage_radius = [float(v) for v in st.get("radius_px", (60, 140))]
        self.stage_delay = [float(v) for v in st.get("delay_s", (0.3, 0.9))]
        self.stage_skip_within_px = float(st.get("skip_within_px", 220.0))
        self.stage_skip_prob = float(st.get("skip_prob", 0.35))
        self._stage_delay_sampler = None
        if len(self.stage_delay) == 3 and self.stage_delay[2] > self.stage_delay[0]:
            self._stage_delay_sampler = HoldSampler(
                {"stage": tuple(v * 1000.0 for v in self.stage_delay)}, 0.5, self.rng)
        elif len(self.stage_delay) == 2 and self.stage_delay[1] > self.stage_delay[0]:
            slo, shi = self.stage_delay
            smed = slo + (shi - slo) * 0.42
            self._stage_delay_sampler = HoldSampler(
                {"stage": (slo * 1000.0, smed * 1000.0, shi * 1000.0)}, 0.5, self.rng)
        self._stop = threading.Event()
        self._lock = threading.Lock()     # 同一时刻只有一段移动
        self.moves = self.jumps = self.homes = 0
        self.check = check
        self.home_cooldown_s = float(cfg.get("home_cooldown_s", 120))
        self._last_home = -1e9
        self._blocked_since: float | None = None
        self.stage_verified_at: float = -1e9

    # ---- 落点 ----
    def pick(self, current_client: Point | None) -> Point:
        """选下一次平时停鼠落点：混合自然停放舒适区高斯团 + 偶尔小幅手腕微移（35~130px），避开人物并留在 region 内。"""
        x1, y1, x2, y2 = self.region
        w, h = x2 - x1, y2 - y1
        player = self.player_screen()
        micro = current_client is not None and self.rng.random() < 0.25
        min_step = 35.0 if micro else 90.0
        best = None
        for _ in range(40):
            if micro and current_client is not None:
                ang = self.rng.uniform(0.0, 2.0 * math.pi)
                dist = self._mouse_sampler.ms("micro_step", 68.0)
                px = current_client[0] + dist * math.cos(ang)
                py = current_client[1] + dist * math.sin(ang)
                if not (x1 < px < x2 and y1 < py < y2):
                    continue
                p = (px, py)
            elif self.rng.random() < 0.78:
                cx, cy = self.rng.choice(self._rest_centers)
                px = bounded_point(cx, x1, x2, rng=self.rng, sigma_ratio=0.32)
                py = bounded_point(cy, y1, y2, rng=self.rng, sigma_ratio=0.36)
                p = (px, py)
            else:
                p = (self.rng.uniform(x1, x2), self.rng.uniform(y1, y2))
            if player is not None and math.hypot(p[0] - player[0], p[1] - (player[1] - 40)) < self.avoid_player_px:
                continue
            if current_client is not None and math.hypot(p[0] - current_client[0], p[1] - current_client[1]) < min_step:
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
    def home(self, why: str, force: bool = False, cancelled: Callable[[], bool] | None = None) -> bool:
        """整屏都找不到光标（被人挪到游戏窗口外、变成普通箭头等）：把它推到 PC2 屏幕左上角，之后的相对
        移动从 (0, 0) 算。路径按人的速度（Fitts 时长 + minimum-jerk），每步只往左上走（贴边后停在角上）；
        总位移比屏幕大 200px，从哪里出发都能到角上。测谎小游戏一旦开始（following）立即中止并释放 _homing。"""
        begin = getattr(self.backend, "begin_home", None)
        now = self.clock()
        if begin is None or (not force and now - self._last_home < self.home_cooldown_s):
            return False
        if not begin():
            return False
        self._last_home = now
        w, h = self.backend.screen_px()
        # H7：双轴分别叠加 ≥200px 的随机超程余量，避免每次归位总位移都钉死在 w+200 / h+200
        start = (w + self.rng.uniform(200.0, 360.0), h + self.rng.uniform(200.0, 320.0))
        done = False
        t0 = self.clock()
        abort = lambda: self._stop.is_set() or self.following() or not self.allowed() or (cancelled is not None and cancelled())
        dev = getattr(self.backend, "device", None)
        has_stream = dev is not None and hasattr(dev, "streaming_idle_mouse")
        if has_stream:
            dev.streaming_idle_mouse = True
        try:
            px, py = int(start[0]), int(start[1])
            for t, x, y in self.mover.path(start, (0.0, 0.0), overshoot=False):
                wait = t0 + t - self.clock()
                if wait > 0:
                    self.mover.sleep(wait)
                if abort():
                    return False
                nx, ny = int(round(x)), int(round(y))
                self.backend.nudge(min(0, nx - px), min(0, ny - py))
                px, py = min(px, nx), min(py, ny)
            if abort():
                return False
            # 到达角落后略停顿再拉回画面，消除 0ms 机械折返（H7）
            self.mover.sleep(self._mouse_sampler.seconds("home_dwell", 0.082))
            done = not abort()
        finally:
            if has_stream:
                dev.streaming_idle_mouse = False
            self.backend.end_home((0, 0) if done else None)
            self.homes += 1
            log.info("光标归位 %s", json.dumps({"why": why, "ok": done, "seconds": round(self.clock() - t0, 3),
                                                "misses": None if self.check is None else self.check.misses},
                                               ensure_ascii=False))
        return done

    def _recheck_before_move(self, why: str, force_home: bool = False,
                             cancelled: Callable[[], bool] | None = None) -> bool:
        """挪鼠标前：暂停/失焦恢复后先核对一次；整屏找不到、或连续几次都没找到，就归位。返回光标是否已确认对齐。"""
        check = self.check
        if check is None:
            return False
        rec = check.check(why) if check.suspect else None
        if check.lost or (rec is not None and rec["seen"] is None):
            if self.home(f"{why}：整屏找不到光标", force=force_home, cancelled=cancelled):
                check.misses = 0
                check.suspect = False
                return True
            return False
        return rec is not None and rec.get("seen") is not None and not check.suspect

    # ---- 平时 ----
    def _wander_allowed(self) -> bool:
        return bool(self.allowed() and self.patrolling())

    def wander_once(self) -> bool:
        if not self._wander_allowed() or self.busy() or self.keyboard_busy():
            return False
        with self._lock:
            cancel_wander = lambda: (self._stop.is_set() or not self._wander_allowed()
                                     or self.busy() or self.keyboard_active())
            self._recheck_before_move("恢复后", cancelled=cancel_wander)
            if cancel_wander() or self.keyboard_busy():
                return False
            hwnd = self.hwnd()
            current = self._client_of(hwnd, self.backend.cursor() if hasattr(self.backend, "cursor") else None)
            target = self.pick(current)
            ok = self._go(target, cancel_wander, "平时")
            if ok and self.check is not None:
                # 画面经 PC2 显示、采集卡再到这边约 0.1 秒：只用挪完 0.15 秒之后的帧
                self.check.check("平时", after=self.clock() + 0.15, timeout=1.0)
            return ok

    def run(self) -> None:
        if not self.wander:
            return
        next_at = self.clock() + self._interval.seconds("retry", 8.0) + self.rng.uniform(2.0, 8.0)
        while not self._stop.wait(0.5):
            if self._note_resume():
                next_at = min(next_at, self.clock() + self._interval.seconds("resume", 2.6))
            if self.clock() < next_at:
                continue
            if not self._wander_allowed() or self.busy() or self.keyboard_busy():
                next_at = self.clock() + self._interval.seconds("retry", 3.0)
                continue
            try:
                moved = self.wander_once()
            except Exception:
                moved = False
                log.exception("平时移动鼠标失败")
            next_at = self.clock() + (self._interval.seconds("idle", 90.0) if moved
                                      else self._interval.seconds("retry", 3.0))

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
        wait_s = (self._stage_delay_sampler.seconds("stage", 0.55)
                  if self._stage_delay_sampler is not None else self.rng.uniform(self.stage_delay[0], self.stage_delay[-1]))
        if self._stop.wait(wait_s):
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
                if self._recheck_before_move("测谎预告", force_home=True, cancelled=cancelled):
                    self.stage_verified_at = self.clock()
            if cancelled():
                return False
            # 12-04：光标已经在中央附近（且离目标中心 >45px 不挡图）时有概率直接不动，避免每次 100% 条件反射挪入固定圆环
            current = self._client_of(self.hwnd(), self.backend.cursor() if hasattr(self.backend, "cursor") else None)
            if current is not None and self.stage_skip_prob > 0:
                d_center = math.hypot(current[0] - self.stage_center[0], current[1] - self.stage_center[1])
                if 45.0 <= d_center <= self.stage_skip_within_px and self.rng.random() < self.stage_skip_prob:
                    log.info("测谎预告：光标已在中央附近（%.0fpx），本次不预挪", d_center)
                    return False
            ok = self._go(self.stage_target(), cancelled, "测谎预告")
            if ok and self.check is not None and not self.check.suspect and self.check.misses == 0:
                self.stage_verified_at = self.clock()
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
