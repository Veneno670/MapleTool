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
                 keyboard_active: Callable[[], bool] | None = None,
                 movement_active: Callable[[], bool] | None = None,
                 wave_left: Callable[[], float | None] | None = None,
                 long_break: Callable[[], dict | None] | None = None):
        super().__init__(daemon=True, name="IdleMouse")
        cfg = cfg or {}
        self.backend, self.hwnd = backend, hwnd
        self.allowed, self.busy, self.following = allowed, busy, following
        # 12-04 防三只手：keyboard_busy 控制起手门控，movement_active 控制右手方向/瞬移键按下立刻硬停，
        # keyboard_active 控制仅左手技能键按下时温和减速收尾（12-18 避免 20ms 原地急刹且不引入三只手）
        self.keyboard_busy = keyboard_busy or (lambda: False)
        self.keyboard_active = keyboard_active or self.keyboard_busy
        self.movement_active = movement_active or self.keyboard_active
        self.wave_left = wave_left or (lambda: None)
        self.long_break = long_break or (lambda: None)
        # 平时挪动只在巡逻中做：停了巡逻 / 还没开始时用户可能在手动操作（11-27 停巡逻 13 秒后挪了 474px）。
        # 测谎预告不受限（不巡逻时测谎也照样自动解）
        self.patrolling = patrolling or (lambda: True)
        self.player_screen = player_screen
        self.rng = rng or random.Random()
        self.clock = clock
        move_hz = max(30.0, float(cfg.get("move_hz", 120.0)))
        self.mover = HumanMover(backend, self.rng, hz=move_hz, clock=clock)
        self.wander = bool(wander)
        lo, med, hi = (float(v) * 1000 for v in cfg.get("interval_s", (20, 90, 360)))
        self._interval = HoldSampler({"idle": (lo, med, hi), "retry": (1500.0, 3000.0, 7000.0),
                                      "resume": (1500.0, 2600.0, 5000.0),
                                      "first": (8000.0, 22000.0, 65000.0)}, 0.5, self.rng)
        lb_delay = cfg.get("long_break_delay_s", (1.5, 3.2, 5.5))
        lb_triple = (tuple(float(v) * 1000.0 for v in lb_delay)
                     if isinstance(lb_delay, (list, tuple)) and len(lb_delay) == 3
                     else (1500.0, 3200.0, 5500.0))
        self._mouse_sampler = HoldSampler({"home_dwell": (50.0, 82.0, 155.0),
                                           "micro_step": (26.0, 42.0, 62.0),
                                           "two_step_pause": (200.0, 420.0, 800.0),
                                           "two_step_hop": (55.0, 120.0, 230.0),
                                           "long_break_delay": lb_triple},
                                          0.5, self.rng)
        self.region = [float(v) for v in cfg.get("region", (300, 140, 1300, 620))]
        self.avoid_player_px = float(cfg.get("avoid_player_px", 200))
        # 距下一波刷怪不足 avoid_wave_s 时不启动平时挪鼠，避免刚动 20ms 就撞上刷怪急停
        self.avoid_wave_s = float(cfg.get("avoid_wave_s", 1.6))
        # 长休息期间以概率随机触发一次轻鼠标动作（非必须，单次长休息最多一次）
        self.long_break_action_prob = max(0.0, min(1.0, float(cfg.get("long_break_action_prob", 0.45))))
        self.long_break_min_left_s = float(cfg.get("long_break_min_left_s", 2.2))
        default_actions = {"move": 0.45, "circle": 0.15, "wiggle": 0.15, "two_step": 0.15, "micro": 0.10}
        raw_actions = cfg.get("actions") if isinstance(cfg.get("actions"), dict) else {}
        self.action_weights = {
            name: max(0.0, float(raw_actions.get(name, weight)))
            for name, weight in default_actions.items()
        }
        if sum(self.action_weights.values()) <= 0:
            self.action_weights = dict(default_actions)
        self._long_break_seen: float | None = None
        self._long_break_trigger_at: float | None = None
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
        self._halt = threading.Event()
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

    def _point_in_region(self, pt: Point, margin: float = 4.0) -> bool:
        x1, y1, x2, y2 = self.region
        return (x1 + margin) <= pt[0] <= (x2 - margin) and (y1 + margin) <= pt[1] <= (y2 - margin)

    def _far_from_player(self, pt: Point, player: Point | None, scale: float = 1.0, pad: float = 2.0) -> bool:
        if player is None:
            return True
        return math.hypot(pt[0] - player[0], pt[1] - (player[1] - 40.0)) >= (self.avoid_player_px * scale + pad)

    def _client_path_safe(self, pts: list[tuple[float, float, float]], player: Point | None) -> bool:
        """相对坐标鼠标安全底线：整条路径留在安全区内（防贴屏幕边漂移），不挡人物，无大跳步。"""
        if not pts:
            return False
        for _, x, y in pts:
            if not self._point_in_region((x, y), margin=4.0):
                return False
            if not self._far_from_player((x, y), player, scale=0.75, pad=0.0):
                return False
        if not self._far_from_player((pts[-1][1], pts[-1][2]), player, scale=1.0, pad=2.0):
            return False
        for a, b in zip(pts, pts[1:]):
            if math.hypot(b[1] - a[1], b[2] - a[2]) >= 60.0:
                return False
        return True

    def _choose_action(self, pool: tuple[str, ...] | None = None) -> str:
        items = [(k, w) for k, w in self.action_weights.items()
                 if w > 0 and (pool is None or k in pool)]
        if not items:
            return pool[0] if pool else "move"
        total = sum(w for _, w in items)
        r = self.rng.uniform(0.0, total)
        acc = 0.0
        for name, w in items:
            acc += w
            if r <= acc:
                return name
        return items[-1][0]

    def _pick_nearby(self, anchor: Point, player: Point | None,
                     lo_dist: float, hi_dist: float, sampler_name: str, default_dist: float) -> Point | None:
        for _ in range(36):
            ang = self.rng.uniform(0.0, 2.0 * math.pi)
            dist = max(lo_dist, min(hi_dist, self._mouse_sampler.ms(sampler_name, default_dist)))
            cand = (anchor[0] + dist * math.cos(ang), anchor[1] + dist * math.sin(ang))
            if self._point_in_region(cand, margin=4.0) and self._far_from_player(cand, player, scale=1.0, pad=2.0):
                return cand
        return None

    def _build_local_path(self, action: str, current: Point,
                          player: Point | None) -> tuple[str, list[tuple[float, float, float]]] | None:
        """在当前光标附近构造圈/轻晃/微调轨迹（客户区坐标）；放不下安全区时返回 None 交由上层回退普通移动。"""
        if not self._point_in_region(current, margin=8.0):
            return None
        if action == "circle":
            for _ in range(12):
                rx = bounded_point(40.0, 22.0, 64.0, rng=self.rng)
                ry = bounded_point(34.0, 18.0, 54.0, rng=self.rng)
                turns = bounded_point(1.25, 0.85, 2.05, rng=self.rng)
                clockwise = self.rng.random() < 0.5
                tilt = self.rng.uniform(0.0, math.pi)
                pts = self.mover.circle_path(current, rx=rx, ry=ry, turns=turns,
                                             clockwise=clockwise, tilt=tilt)
                if self._client_path_safe(pts, player):
                    return "circle", pts
            return None
        if action == "wiggle":
            for _ in range(12):
                # 偏水平或微斜向轻晃，更贴近手腕自然摆动习惯
                angle = self.rng.gauss(0.0, 0.45) if self.rng.random() < 0.75 else self.rng.uniform(0.0, math.pi)
                amp = bounded_point(68.0, 34.0, 115.0, rng=self.rng)
                cycles = 2 if self.rng.random() < 0.65 else 3
                pts = self.mover.wiggle_path(current, angle=angle, amplitude=amp, cycles=cycles)
                if self._client_path_safe(pts, player):
                    return "wiggle", pts
            return None
        if action == "micro":
            target = self._pick_nearby(current, player, 24.0, 62.0, "micro_step", 42.0)
            if target is not None:
                pts = self.mover.path(current, target, overshoot=False)
                if self._client_path_safe(pts, player):
                    return "micro", pts
            return None
        return None

    def _sleep_interruptible(self, seconds: float, hard_cancel: Callable[[], bool],
                             soft_cancel: Callable[[], bool] | None) -> bool:
        """两段式移动中间停顿：按小步切片睡眠，随时响应按键/测谎打断。返回 True 表示完整等完。"""
        end_t = self.clock() + max(0.0, float(seconds))
        while True:
            if hard_cancel() or (soft_cancel is not None and soft_cancel()):
                return False
            rem = end_t - self.clock()
            if rem <= 0:
                return True
            self.mover.sleep(min(0.02, rem))

    def _resolve_start(self) -> Point | None:
        start = self.backend.cursor() if hasattr(self.backend, "cursor") else None
        if start is None and getattr(self.backend, "locate", None) is not None:
            # 双机不知道光标在哪：先在采集画面里找到它、记下来，再照常走平滑路径（11-26）
            found = self.backend.locate(None)
            if found is not None:
                log.info("鼠标位置未知，在采集画面里找到光标 %s", found)
                resync = getattr(self.backend, "resync", None)
                if resync is not None:
                    resync(found)
                start = found
        return start

    def _log_move(self, *, why: str, action: str, began: float, start: Point | None,
                  end_screen: Point, ok: bool, jumped: bool, path_dist: float | None = None) -> None:
        end_t = self.clock()
        dist = path_dist
        if dist is None and start is not None:
            dist = math.hypot(end_screen[0] - start[0], end_screen[1] - start[1])
        log.info("鼠标移动记录 %s", json.dumps({
            'why': why, 'action': action, 't': round(end_t, 3),
            'start': None if start is None else [int(v) for v in start],
            'end': [int(round(end_screen[0])), int(round(end_screen[1]))],
            'dist': None if dist is None else round(dist, 1),
            'seconds': round(end_t - began, 3), 'ok': bool(ok), 'jumped': bool(jumped)}, ensure_ascii=False))

    def _go(self, client: Point, cancelled: Callable[[], bool], why: str,
            soft_cancelled: Callable[[], bool] | None = None, action: str = "move") -> bool:
        hwnd = self.hwnd()
        pt = self.backend.client_to_screen(hwnd, int(round(client[0])), int(round(client[1])))
        if pt is None:
            return False
        start = self._resolve_start()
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
                ok = self.mover.move(start, pt, cancelled, soft_cancelled=soft_cancelled)
                self.moves += 1
        finally:
            flush = getattr(self.backend, "flush", None)
            if flush is not None:
                flush()
            self._log_move(why=why, action=action, began=began, start=start, end_screen=pt,
                           ok=ok, jumped=(start is None))
        return ok

    def _go_client_path(self, client_pts: list[tuple[float, float, float]],
                        cancelled: Callable[[], bool], why: str, action: str,
                        soft_cancelled: Callable[[], bool] | None = None) -> bool:
        hwnd = self.hwnd()
        origin = self.backend.client_to_screen(hwnd, 0, 0)
        if origin is None:
            return False
        start = self._resolve_start()
        if start is None:
            return False
        ox, oy = float(origin[0]), float(origin[1])
        screen_pts = [(t, x + ox, y + oy) for t, x, y in client_pts]
        path_dist = 0.0
        prev = (float(start[0]), float(start[1]))
        for _, sx, sy in screen_pts:
            path_dist += math.hypot(sx - prev[0], sy - prev[1])
            prev = (sx, sy)
        began = self.clock()
        ok = False
        try:
            ok = self.mover.follow_path(start, screen_pts, cancelled, soft_cancelled=soft_cancelled)
            self.moves += 1
        finally:
            flush = getattr(self.backend, "flush", None)
            if flush is not None:
                flush()
            end_pt = self.backend.cursor() if hasattr(self.backend, "cursor") else None
            if end_pt is None:
                end_pt = (screen_pts[-1][1], screen_pts[-1][2])
            self._log_move(why=why, action=action, began=began, start=start, end_screen=end_pt,
                           ok=ok, jumped=False, path_dist=path_dist)
        return ok

    def _go_two_step(self, first_client: Point, second_client: Point,
                     cancelled: Callable[[], bool], why: str,
                     soft_cancelled: Callable[[], bool] | None = None) -> bool:
        hwnd = self.hwnd()
        pt1 = self.backend.client_to_screen(hwnd, int(round(first_client[0])), int(round(first_client[1])))
        pt2 = self.backend.client_to_screen(hwnd, int(round(second_client[0])), int(round(second_client[1])))
        if pt1 is None or pt2 is None:
            return False
        start = self._resolve_start()
        if start is None:
            return self._go(first_client, cancelled, why, soft_cancelled=soft_cancelled, action="move")
        began = self.clock()
        ok = False
        try:
            ok1 = self.mover.move(start, pt1, cancelled, soft_cancelled=soft_cancelled)
            self.moves += 1
            if ok1:
                pause_s = self._mouse_sampler.seconds("two_step_pause", 0.42)
                if self._sleep_interruptible(pause_s, cancelled, soft_cancelled):
                    cur = self.backend.cursor() if hasattr(self.backend, "cursor") else pt1
                    ok = self.mover.move(cur or pt1, pt2, cancelled, soft_cancelled=soft_cancelled)
        finally:
            flush = getattr(self.backend, "flush", None)
            if flush is not None:
                flush()
            end_pt = self.backend.cursor() if hasattr(self.backend, "cursor") else None
            if end_pt is None:
                end_pt = pt2 if ok else pt1
            path_dist = math.hypot(pt1[0] - start[0], pt1[1] - start[1]) + math.hypot(pt2[0] - pt1[0], pt2[1] - pt1[1])
            self._log_move(why=why, action="two_step", began=began, start=start, end_screen=end_pt,
                           ok=ok, jumped=False, path_dist=path_dist)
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
        abort = lambda: self._halt.is_set() or self.following() or not self.allowed() or (cancelled is not None and cancelled())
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

    def _wave_imminent(self) -> bool:
        if self.avoid_wave_s <= 0:
            return False
        left = self.wave_left()
        return left is not None and 0.0 <= float(left) < self.avoid_wave_s

    def wander_once(self, *, why: str = "平时", action_pool: tuple[str, ...] | None = None,
                    ignore_wave: bool = False) -> bool:
        if not self._wander_allowed() or self.busy() or self.keyboard_busy():
            return False
        if not ignore_wave and self._wave_imminent():
            return False
        with self._lock:
            hard_cancel = lambda: (self._halt.is_set() or not self._wander_allowed()
                                   or self.busy() or self.movement_active())
            soft_cancel = lambda: self.keyboard_active()
            self._recheck_before_move("恢复后", cancelled=lambda: hard_cancel() or soft_cancel())
            if hard_cancel() or soft_cancel() or self.keyboard_busy():
                return False
            if not ignore_wave and self._wave_imminent():
                return False
            hwnd = self.hwnd()
            start_screen = self._resolve_start()
            current = self._client_of(hwnd, start_screen)
            player = self.player_screen()
            action = self._choose_action(action_pool)
            ok = False
            if current is not None and action in ("circle", "wiggle", "micro"):
                built = self._build_local_path(action, current, player)
                if built is not None:
                    kind, pts = built
                    ok = self._go_client_path(pts, hard_cancel, why, kind, soft_cancelled=soft_cancel)
                elif action_pool is not None:
                    # 长休息轻动作放不下安全区时，回退成柔和移回安全区
                    target = self.pick(current)
                    ok = self._go(target, hard_cancel, why, soft_cancelled=soft_cancel, action="move")
                else:
                    target = self.pick(current)
                    ok = self._go(target, hard_cancel, why, soft_cancelled=soft_cancel, action="move")
            elif current is not None and action == "two_step":
                first = self.pick(current)
                second = self._pick_nearby(first, player, 55.0, 230.0, "two_step_hop", 120.0)
                if second is not None:
                    ok = self._go_two_step(first, second, hard_cancel, why, soft_cancelled=soft_cancel)
                else:
                    ok = self._go(first, hard_cancel, why, soft_cancelled=soft_cancel, action="move")
            else:
                target = self.pick(current)
                ok = self._go(target, hard_cancel, why, soft_cancelled=soft_cancel, action="move")
            if ok and self.check is not None:
                # 画面经 PC2 显示、采集卡再到这边约 0.1 秒：只用挪完 0.15 秒之后的帧
                self.check.check(why, after=self.clock() + 0.15, timeout=1.0)
            return ok

    def maybe_long_break_fidget(self, now: float | None = None) -> bool:
        """长休息期间按概率顺手做一次轻动作（画圈/轻晃/微调）；每次长休息最多掷一次骰子、最多触发一次。"""
        if self.long_break_action_prob <= 0:
            return False
        t = self.clock() if now is None else float(now)
        lb = self.long_break()
        if not isinstance(lb, dict) or lb.get("tier") != "long":
            self._long_break_trigger_at = None
            return False
        started = float(lb["started"])
        until = float(lb["until"])
        if self._long_break_seen != started:
            self._long_break_seen = started
            if self.rng.random() < self.long_break_action_prob:
                delay = self._mouse_sampler.seconds("long_break_delay", 3.2)
                self._long_break_trigger_at = started + delay
            else:
                self._long_break_trigger_at = None
        trig = self._long_break_trigger_at
        if trig is None or t < trig:
            return False
        self._long_break_trigger_at = None
        if (until - t) < self.long_break_min_left_s:
            return False
        return self.wander_once(why="长休息", action_pool=("circle", "wiggle", "micro"), ignore_wave=True)

    def run(self) -> None:
        if not self.wander:
            return
        next_at = self.clock() + self._interval.seconds("first", 22.0)
        while True:
            wait_s = min(0.4, max(0.02, next_at - self.clock()))
            if self._halt.wait(wait_s):
                return
            if self._note_resume():
                next_at = min(next_at, self.clock() + self._interval.seconds("resume", 2.6))
            try:
                if self.maybe_long_break_fidget():
                    next_at = max(next_at, self.clock() + self._interval.seconds("idle", 90.0))
                    continue
            except Exception:
                log.exception("长休息期间顺手移动鼠标失败")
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
        r_lo, r_hi = float(self.stage_radius[0]), float(self.stage_radius[-1])
        r = bounded_point((r_lo + r_hi) * 0.5, r_lo, r_hi, rng=self.rng, sigma_ratio=0.45)
        a = self.rng.uniform(0, 2 * math.pi)
        return self.stage_center[0] + r * math.cos(a), self.stage_center[1] + r * math.sin(a)

    def stage(self) -> bool:
        """预告倒计时期间调用（阻塞约 1~2 秒，调用方放到单独线程）：看一眼预告再把鼠标挪到中央附近。
        小游戏一开始（MouseFollower 接管）、失焦或急停就停下。"""
        if not self.stage_enabled:
            return False
        wait_s = (self._stage_delay_sampler.seconds("stage", 0.55)
                  if self._stage_delay_sampler is not None else self.rng.uniform(self.stage_delay[0], self.stage_delay[-1]))
        if self._halt.wait(wait_s):
            return False
        cancelled = lambda: self._halt.is_set() or not self.allowed() or self.following()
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
        self._halt.set()
