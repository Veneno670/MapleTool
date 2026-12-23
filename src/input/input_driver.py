"""硬件键鼠逻辑驱动：上层只用逻辑键名，统一经门控、动作互斥与拟人化按住时长采样后发往 ESP32。"""

from __future__ import annotations

import logging
import random
import threading
import time
from collections.abc import Callable

from src.input.hid_usage import usage

log = logging.getLogger(__name__)


class InputBlocked(RuntimeError):
    pass


KeyListener = Callable[[str, bool, float], None]
MOVEMENT_KEYS = frozenset({"left", "right", "up", "down", "jump", "teleport"})


class InputDriver:
    def __init__(self, keymap: dict[str, str], backend, gate: Callable[[], bool], exclusive: bool = False,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.perf_counter,
                 overlap_s: float = 0.0, max_overlap_s: float = 0.15):
        self.keymap = {k: str(v) for k, v in keymap.items()}
        for physical in self.keymap.values():
            usage(physical)
        self.backend = backend
        self.gate = gate
        self.exclusive = bool(exclusive)
        self._sleep, self._clock = sleep, clock
        self._move_ready_at = 0.0
        self.teleport_ready_at = 0.0
        self.reverse_teleport_ready_at = 0.0
        self.cast_ready_at = 0.0
        self.last_cast_release_at = None
        self.last_teleport_at = None
        self._move_up_at = None
        self.last_movement_at = float("-inf")
        self.last_activity_at = float("-inf")   # 任意逻辑键最近一次按下/松开时刻（IdleMouse 全键防三只手门控）
        self.action_gap_s = 0.03
        self._action_down_at = None
        self._overlap_token = 0
        self._overlap_timer: threading.Timer | None = None
        self.overlap_s, self.max_overlap_s = float(overlap_s), float(max_overlap_s)
        self.overlaps = 0
        self.min_direction_hold_s = 0.03
        self._down_at: dict[str, float] = {}
        self.short_holds = 0
        self.holds = None
        self._lock = threading.RLock()
        self.active: set[str] = set()
        self.facing = "right"
        self.facing_changed_at = 0.0
        self.visual_facing: str | None = None
        self.visual_facing_at = 0.0
        self.last_dir_key: str | None = None
        self.last_dir_up_at: float | None = None
        self._dir_rev_cache: tuple[float, float] | None = None
        self._listeners: list[KeyListener] = []

    def add_listener(self, fn: KeyListener) -> None:
        self._listeners.append(fn)

    def _emit(self, key: str, down: bool) -> None:
        ts = time.perf_counter()
        for fn in self._listeners:
            try:
                fn(key, down, ts)
            except Exception:
                log.exception("key listener failed")

    def physical(self, key: str) -> str:
        if key not in self.keymap:
            raise KeyError(f"未配置的逻辑键: {key}")
        return self.keymap[key]

    def hold_movement_until(self, t: float) -> None:
        with self._lock:
            self._move_ready_at = max(self._move_ready_at, float(t))

    def movement_hold_remaining(self) -> float:
        return max(0., self._move_ready_at - self._clock()) if self.exclusive else 0.

    def cancel_movement_hold(self) -> None:
        with self._lock:
            self._move_ready_at = 0.0

    def effective_facing(self) -> str | None:
        """人物当前朝向：优先采信晚于上次换向按键加滞后余量的画面确认朝向，否则用按键朝向。"""
        vis = self.visual_facing
        if vis in ("left", "right") and self.visual_facing_at >= self.facing_changed_at + 0.35:
            return vis
        return self.facing if self.facing in ("left", "right") else None

    def movement_ready_at(self, key: str) -> float:
        """按移动键前需等待的最早截止时刻（施法收招锁移动 + 反向换向间隙）；无需等待返回 0.0。"""
        if not self.exclusive or key not in MOVEMENT_KEYS or key in self.active:
            return 0.0
        now = self._clock()
        deadline = min(self._move_ready_at, now + 1.0)
        if (key in ("left", "right") and self.holds is not None
                and "direction_reverse_gap" in self.holds.ranges
                and self.last_dir_up_at is not None
                and self.last_dir_key is not None and self.last_dir_key != key):
            if self._dir_rev_cache is None or self._dir_rev_cache[0] != self.last_dir_up_at:
                self._dir_rev_cache = (self.last_dir_up_at, self.holds.seconds("direction_reverse_gap", 0.082))
            deadline = max(deadline, min(self.last_dir_up_at + self._dir_rev_cache[1], now + 1.0))
        return deadline if deadline > now else 0.0

    def _wait_movement_ready(self, key: str, cancel=None) -> bool:
        if not self.exclusive or key in self.active:
            return not (cancel is not None and cancel.is_set())
        if key not in MOVEMENT_KEYS:
            if self._move_up_at is not None and not (self.active & MOVEMENT_KEYS):
                gap = (self.holds.seconds("action_gap", self.action_gap_s)
                       if self.holds is not None else self.action_gap_s)
                wait = self._move_up_at + gap - self._clock()
                if wait > 0:
                    self._sleep(min(wait, gap))
            return True
        deadline = self.movement_ready_at(key)
        if deadline <= 0.0:
            return not (cancel is not None and cancel.is_set())
        while True:
            if cancel is not None and cancel.is_set():
                return False
            wait = deadline - self._clock()
            if wait <= 0:
                return True
            if cancel is not None:
                step = min(wait, 0.01)
                if self._sleep is time.sleep and hasattr(cancel, "wait"):
                    cancel.wait(step)
                else:
                    self._sleep(step)
            else:
                self._sleep(wait)
                return True

    def _force_release(self, keys: set[str], why: str) -> None:
        self.overlaps += 1
        log.warning("按键互斥：%s，强制松开 %s（第 %d 次）", why, "/".join(sorted(keys)), self.overlaps)
        now = self._clock()
        for other in sorted(keys):
            self.backend.send(self.keymap[other], False)
            self.active.discard(other)
            self.last_activity_at = now
            if other in MOVEMENT_KEYS:
                self._move_up_at = now
                self.last_movement_at = now
                if other in ("left", "right"):
                    self.last_dir_key = other
                    self.last_dir_up_at = now
            self._emit(other, False)

    def _cancel_overlap_timer(self) -> None:
        self._overlap_token += 1
        timer = self._overlap_timer
        self._overlap_timer = None
        if timer is not None:
            timer.cancel()

    def _on_overlap_timer(self, token: int) -> None:
        with self._lock:
            if token != self._overlap_token or self._action_down_at is None:
                return
            self._overlap_timer = None
            moving = self.active & MOVEMENT_KEYS
            if not moving or not (self.active - MOVEMENT_KEYS):
                self._action_down_at = None
                return
            self._action_down_at = None
            self._force_release(moving, f"技能键按下 {self.max_overlap_s * 1000:.0f}ms 后方向键还按着")

    def _before_down(self, key: str) -> None:
        if not self.exclusive:
            return
        if key in MOVEMENT_KEYS:
            actions = {k for k in self.active if k not in MOVEMENT_KEYS}
            if actions:
                self._force_release(actions, f"按 {key} 时技能还按着")
            return
        if self.active & MOVEMENT_KEYS:
            self._action_down_at = self._clock()
            self._cancel_overlap_timer()
            if self.max_overlap_s > 0:
                token = self._overlap_token
                timer = threading.Timer(self.max_overlap_s, self._on_overlap_timer, args=(token,))
                timer.daemon = True
                self._overlap_timer = timer
                timer.start()

    def check_overlap_watchdog(self) -> None:
        """FocusGuard 周期兜底检查重叠超限。"""
        if not self.exclusive or self._action_down_at is None:
            return
        with self._lock:
            since = self._action_down_at
            if since is None:
                return
            moving = self.active & MOVEMENT_KEYS
            if not moving or not (self.active - MOVEMENT_KEYS):
                self._action_down_at = None
                self._cancel_overlap_timer()
                return
            if self._clock() - since >= self.max_overlap_s:
                self._action_down_at = None
                self._cancel_overlap_timer()
                self._force_release(moving, f"技能键按下 {self.max_overlap_s * 1000:.0f}ms 后方向键还按着")

    def _overlap_wait(self, key: str) -> float:
        if not self.exclusive or key not in MOVEMENT_KEYS or key not in self.active:
            return 0.0
        since = self._action_down_at
        if since is None or not (self.active - MOVEMENT_KEYS):
            return 0.0
        return since + self.overlap_s - self._clock()

    def key_down(self, key: str, cancel=None) -> None:
        self.physical(key)
        if cancel is not None and cancel.is_set():
            return
        if not self._wait_movement_ready(key, cancel):
            return
        with self._lock:
            if cancel is not None and cancel.is_set():
                return
            physical = self.physical(key)
            if not self.gate():
                self.release_all()
                raise InputBlocked("游戏画面不在前台或输入已被禁用")
            if key in self.active:
                return
            self._before_down(key)
            self.backend.send(physical, True)
            self.active.add(key)
            now = self._clock()
            self._down_at[key] = now
            self.last_activity_at = now
            if key in MOVEMENT_KEYS:
                self.last_movement_at = now
            if key in ("left", "right"):
                if key != self.facing:
                    self.facing_changed_at = now
                self.facing = key
        self._emit(key, True)

    def _min_hold(self, key: str) -> None:
        if key not in ("left", "right", "up", "down") or not self.min_direction_hold_s:
            return
        with self._lock:
            since = self._down_at.get(key) if key in self.active else None
        if since is None:
            return
        held = self._clock() - since
        if held < self.min_direction_hold_s:
            target = self.min_direction_hold_s
            if self.holds is not None:
                target = max(target, self.holds.seconds("min_direction", target))
            with self._lock:
                self.short_holds += 1
            log.debug("方向键 %s 只按了 %.1fms 就要松开，补足到 %.0fms", key, held * 1000, target * 1000)
            wait = since + target - self._clock()
            if wait > 0:
                self._sleep(wait)

    def key_up(self, key: str) -> None:
        physical = self.physical(key)
        self._min_hold(key)
        while True:
            with self._lock:
                wait = self._overlap_wait(key)
                if wait <= 0:
                    self.backend.send(physical, False)
                    if key in self.active:
                        now = self._clock()
                        self.last_activity_at = now
                        if key in MOVEMENT_KEYS:
                            self._move_up_at = now
                            self.last_movement_at = now
                            if key in ("left", "right"):
                                self.last_dir_key = key
                                self.last_dir_up_at = now
                    self.active.discard(key)
                    if not (self.active & MOVEMENT_KEYS) or not (self.active - MOVEMENT_KEYS):
                        self._action_down_at = None
                        self._cancel_overlap_timer()
                    break
            self._sleep(min(wait, max(0.002, self.overlap_s)))
        self._emit(key, False)

    def release_all(self) -> None:
        with self._lock:
            bulk = getattr(self.backend, "release_all", None)
            try:
                if bulk:
                    bulk()
                else:
                    for key in set(self.active) | set(self.keymap):
                        self.backend.send(self.keymap[key], False)
            except OSError:
                log.exception("release all failed")
            released = set(self.active)
            if released:
                now = self._clock()
                self.last_activity_at = now
                if released & MOVEMENT_KEYS:
                    self._move_up_at = now
                    self.last_movement_at = now
                dirs = released & {"left", "right"}
                if dirs:
                    self.last_dir_key = next(iter(dirs)) if len(dirs) == 1 else None
                    self.last_dir_up_at = now
            self.active.clear()
            self._action_down_at = None
            self._cancel_overlap_timer()
        for key in released:
            self._emit(key, False)

    def release_soft(self) -> None:
        with self._lock:
            keys = list(self.active)
        if not keys:
            return
        if len(keys) > 1:
            rng = self.holds.rng if self.holds is not None and hasattr(self.holds, "rng") else random
            rng.shuffle(keys)
        for idx, key in enumerate(keys):
            if idx > 0:
                gap = (self.holds.seconds("release_stagger", 0.014)
                       if self.holds is not None else 0.014)
                if gap > 0:
                    self._sleep(gap)
            self._min_hold(key)
            emitted = False
            with self._lock:
                if key in self.active:
                    try:
                        self.backend.send(self.keymap[key], False)
                    except OSError:
                        log.exception("release key %s failed", key)
                    now = self._clock()
                    self.last_activity_at = now
                    if key in MOVEMENT_KEYS:
                        self._move_up_at = now
                        self.last_movement_at = now
                        if key in ("left", "right"):
                            self.last_dir_key = key
                            self.last_dir_up_at = now
                    self.active.discard(key)
                    if not (self.active & MOVEMENT_KEYS) or not (self.active - MOVEMENT_KEYS):
                        self._action_down_at = None
                        self._cancel_overlap_timer()
                    emitted = True
            if emitted:
                self._emit(key, False)

    def log_stats(self) -> None:
        with self._lock:
            parts = [f"按键互斥兜底松键 {self.overlaps} 次", f"方向键过短点按补足 {self.short_holds} 次"]
        log.info("按键统计（本次运行）：%s", "；".join(parts))
        holds = getattr(self, 'holds', None)
        if holds is not None and hasattr(holds, 'summary'):
            import json
            log.info("点按时长统计（本次运行，毫秒）：%s", json.dumps(holds.summary(), ensure_ascii=False))

    def tap(self, key: str, hold_s: float | None = None, *, cancel=None) -> None:
        if hold_s is None:
            if self.holds is not None:
                bucket = key if key in self.holds.ranges else "tap"
                hold_s = self.holds.seconds(bucket, 0.055)
            else:
                hold_s = 0.055
        self.key_down(key, cancel=cancel)
        try:
            if hold_s > 0:
                self._sleep(hold_s)
        finally:
            self.key_up(key)


class FocusGuard(threading.Thread):
    """游戏画面丢失或重叠超限时立即安全释放按键。"""

    def __init__(self, driver: InputDriver, is_foreground: Callable[[], bool], poll_s: float):
        super().__init__(daemon=True, name="FocusGuard")
        self.driver = driver
        self.is_foreground = is_foreground
        self.poll_s = poll_s
        self._halt = threading.Event()

    def run(self) -> None:
        while not self._halt.wait(self.poll_s):
            try:
                self.driver.check_overlap_watchdog()
                if self.driver.active and not self.is_foreground():
                    log.warning("采集画面中断或窗口遮挡，释放全部按键 %s", sorted(self.driver.active))
                    self.driver.release_all()
            except Exception:
                log.exception("焦点保护线程检查异常")
                if self.driver.active:
                    try:
                        self.driver.release_all()
                    except Exception:
                        log.exception("焦点保护异常释放按键失败")

    def stop(self) -> None:
        self._halt.set()
