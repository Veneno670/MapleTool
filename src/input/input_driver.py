"""前台 SendInput 扫描码输入（D1）。上层只用逻辑键名；所有按键经过门控，失焦或急停即释放。"""

from __future__ import annotations

import ctypes
import logging
import threading
import time
from collections.abc import Callable
from ctypes import wintypes

from src.input.scancodes import lookup

log = logging.getLogger(__name__)

INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008
ULONG_PTR = ctypes.c_size_t


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


class SendInputBackend:
    """``gap_ms`` / ``repeat`` 仅用于 11-08 卡方向键验证实验，平时都关闭。

    - ``gap_ms``：让相邻两次「改变按键状态」的输入至少间隔这么久，模拟 ESP32 每个 USB 报告约 1ms 的节奏；
      对未按下键补发的松开（release_all）不计入、不等待。
    - ``repeat``：(延迟秒, 间隔秒)，模拟 Windows 只给硬件键盘做的自动重复：最后按下的那个键按住超过延迟后，
      每隔一段时间补发一次「按下」；它一松开就停，其他仍按着的键不会接着重复（与硬件键盘一致）。
    """

    def __init__(self, gap_ms: float = 0.0, clock: Callable[[], float] = time.perf_counter,
                 send_input=None, repeat: tuple[float, float] | None = None, autostart: bool = True):
        if send_input is None:
            send_input = ctypes.WinDLL("user32", use_last_error=True).SendInput
            send_input.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
            send_input.restype = wintypes.UINT
        self._send = send_input
        self.gap_s = max(0.0, float(gap_ms)) / 1000.0
        self._clock = clock
        self._last_change: float | None = None
        self.down: set[str] = set()        # 已按下未松开的物理键名（按键核对用）
        self.audit = None
        self.repeat = (float(repeat[0]), float(repeat[1])) if repeat else None
        self.repeats = 0                   # 已补发的自动重复次数
        self._repeat_key: tuple[str, str] | None = None   # (键名, 配置里的物理键)
        self._repeat_due = 0.0
        self._cond = threading.Condition(threading.RLock())
        self._closed = False
        self._thread = None
        if self.repeat and autostart:
            self._thread = threading.Thread(target=self._repeat_loop, name="SendInputRepeat", daemon=True)
            self._thread.start()

    def _inject(self, physical: str, down: bool) -> None:
        scan, extended = lookup(physical)
        flags = KEYEVENTF_SCANCODE | (0 if down else KEYEVENTF_KEYUP)
        if extended:
            flags |= KEYEVENTF_EXTENDEDKEY
        inp = INPUT(type=INPUT_KEYBOARD)
        inp.ki = KEYBDINPUT(0, scan, flags, 0, 0)
        if self._send(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) != 1:
            raise ctypes.WinError(ctypes.get_last_error())

    def send(self, physical: str, down: bool) -> None:
        lookup(physical)
        name = str(physical).strip().upper()
        with self._cond:
            changes = (name not in self.down) if down else (name in self.down)
            if self.gap_s and changes and self._last_change is not None:
                until = self._last_change + self.gap_s
                while self._clock() < until:      # 间隔只有 1~2ms，sleep 精度不够，自旋等待
                    time.sleep(0)
            self._inject(physical, down)
            if changes:
                self._last_change = self._clock()
            if down:
                self.down.add(name)
            else:
                self.down.discard(name)
            if self.repeat and changes:
                if down:
                    self._repeat_key = (name, physical)
                    self._repeat_due = self._clock() + self.repeat[0]
                elif self._repeat_key and self._repeat_key[0] == name:
                    self._repeat_key = None
                self._cond.notify_all()

    def _repeat_step(self, now: float) -> float | None:
        """到点就补发一次重复；返回距下一次还要等多久（None = 没有键在重复）。"""
        with self._cond:
            if self._repeat_key is None:
                return None
            if now < self._repeat_due:
                return self._repeat_due - now
            self._inject(self._repeat_key[1], True)
            self.repeats += 1
            self._repeat_due = max(self._repeat_due + self.repeat[1], now + self.repeat[1] / 2)
            return self._repeat_due - now

    def _repeat_loop(self) -> None:
        # 没有键在重复时用条件变量等 send() 唤醒；有键时用 time.sleep 定时（Windows 上是高精度定时器，
        # 条件变量的超时只有约 15ms 精度，会让重复间隔在 31/46ms 间跳）。
        while True:
            with self._cond:
                if self._closed:
                    return
                try:
                    wait = self._repeat_step(self._clock())
                except OSError:
                    log.exception("模拟自动重复发送失败")
                    self._repeat_key, wait = None, None
                if wait is None:
                    self._cond.wait()
                    continue
            time.sleep(min(wait, 0.05))

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._repeat_key = None
            self._cond.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            log.info("模拟自动重复：本次运行共补发 %d 次按下", self.repeats)


class InputBlocked(RuntimeError):
    pass


# 键事件监听：(逻辑键, 是否按下, perf_counter 时间戳)
KeyListener = Callable[[str, bool, float], None]


# 移动类逻辑键：方向、跳跃、瞬移。其余（攻击、技能）是动作键。
MOVEMENT_KEYS = frozenset({"left", "right", "up", "down", "jump", "teleport"})


class OverlapStats:
    """多键同时按住的统计（11-08）：每种组合的次数、平均和最长时长，定期写一行日志。

    「异常」：技能键和移动键同时按住超过 ``abnormal_s``（走着出手正常几毫秒内就松方向键），或带技能键的三键及以上。
    只有移动键的组合（方向+跳跃、下+跳、跳上绳的 方向+上+跳）是跳台、下跳、抓绳的正常操作，不算
    （11-09 跌落回位时 jump+left+up 被误报）。"""

    def __init__(self, clock: Callable[[], float], report_s: float = 600.0, abnormal_s: float = 0.08,
                 warn_limit: int = 20):
        self.clock, self.report_s, self.abnormal_s, self.warn_limit = clock, float(report_s), float(abnormal_s), warn_limit
        self._combo: frozenset[str] = frozenset()
        self._since = 0.0
        self.window: dict[frozenset, list] = {}
        self.total: dict[frozenset, list] = {}
        self.abnormal = self.window_abnormal = 0
        self._report_at = clock() + self.report_s

    def is_abnormal(self, combo: frozenset, seconds: float) -> bool:
        action = bool(combo - MOVEMENT_KEYS)
        mixed = action and bool(combo & MOVEMENT_KEYS)
        return action and (len(combo) >= 3 or (mixed and seconds > self.abnormal_s))

    def update(self, active: set[str]) -> None:
        """持锁调用：按键集合变化后调用一次。"""
        now = self.clock()
        combo = frozenset(active)
        if combo == self._combo:
            return
        if len(self._combo) >= 2:
            seconds = max(0.0, now - self._since)
            for table in (self.window, self.total):
                entry = table.setdefault(self._combo, [0, 0.0, 0.0])
                entry[0] += 1
                entry[1] += seconds
                entry[2] = max(entry[2], seconds)
            if self.is_abnormal(self._combo, seconds):
                self.abnormal += 1
                self.window_abnormal += 1
                if self.abnormal <= self.warn_limit:
                    log.warning("按键重叠异常：%s 同时按住 %.0fms（第 %d 次）", "+".join(sorted(self._combo)),
                                seconds * 1000, self.abnormal)
        self._combo, self._since = combo, now
        if now >= self._report_at:
            self.report("近 %.0f 分钟" % (self.report_s / 60), self.window, self.window_abnormal)
            self.window, self.window_abnormal = {}, 0
            self._report_at = now + self.report_s

    @staticmethod
    def describe(table: dict) -> str:
        if not table:
            return "无"
        rows = sorted(table.items(), key=lambda kv: -kv[1][0])
        return "；".join(f"{'+'.join(sorted(k))} {n} 次 平均 {total / n * 1000:.0f}ms 最长 {peak * 1000:.0f}ms"
                        for k, (n, total, peak) in rows)

    def report(self, label: str, table: dict, abnormal: int) -> None:
        note = getattr(self, "note", None)
        log.info("按键重叠统计（%s）：%s；异常 %d 次%s", label, self.describe(table), abnormal,
                 note() if note else "")


class InputDriver:
    """``exclusive``（11-08 用户要求，按手动习惯）：移动键和动作键不长时间同时按住。

    - 走着按下技能键是允许的（出手更快），方向键随即松开（用户 11-08：按下技能的一瞬间松开最好）；
      ``overlap_s`` > 0 时方向键至少按到技能键按下这么久之后才松（配置 combat.walk_cast_release_ms，默认 0）；
      超过 ``max_overlap_s`` 两种键还同时按着，就由驱动强制松开移动键并告警（战斗逻辑本应已经停步）。
    - 按移动键时还按着动作键：先松开动作键并告警（战斗逻辑本应先松技能再走）。
    - 施法有后摇：动作键松开后，由施法方用 ``hold_movement_until`` 告诉驱动这次动作什么时候做完，
      之前按移动键会先等到那一刻（不持锁等，急停 / 失焦松键不受影响）。
    方向+跳跃这类移动键之间的组合不受限制（跳台、下跳本来就要同时按）。"""

    def __init__(self, keymap: dict[str, str], backend, gate: Callable[[], bool], exclusive: bool = False,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.perf_counter,
                 overlap_s: float = 0.0, max_overlap_s: float = 0.15):
        self.keymap = {k: str(v) for k, v in keymap.items()}
        for physical in self.keymap.values():
            lookup(physical)  # 启动时校验配置
        self.backend = backend
        self.gate = gate
        self.exclusive = bool(exclusive)
        self._sleep, self._clock = sleep, clock
        self._move_ready_at = 0.0
        self._move_up_at = None       # 最近一次松开移动键的时刻（先松再按：技能键至少隔 action_gap_s 再按）
        self.action_gap_s = 0.03
        self._action_down_at = None   # 走着按下技能键的时刻（overlap_s > 0 时方向键至少再按这么久才松）
        self.overlap_s, self.max_overlap_s = float(overlap_s), float(max_overlap_s)
        self.overlaps = 0          # 兜底松键的次数（理应一直是 0）
        self.overlap_stats = OverlapStats(clock)
        self.overlap_stats.note = self._guard_note
        # 松方向键避开 Windows 自动重复（11-09）：repeat_monitor 是 key_audit.RawKeyboardMonitor（只 ESP32 时有）
        self.repeat_monitor = None
        self.repeat_guard_s = 0.007
        self.repeat_safe_s = 0.026      # 重复间隔最短约 29ms，减去发键到达约 2ms 和余量
        self.repeat_wait_max_s = 0.05
        self.guarded = 0
        self.guard_wait_s = 0.0
        # 左右键最短按住时长（11-12）：施法后摇期间挂起的走路按键在动作已取消后才按下、随即松开，
        # 形成 0ms 点按；游戏认了按下、漏了松开，人物一直往那边走直到掉下平台。
        # 不足这个时长的松键先补足再松；30ms 与最短的主动点按（facing_tap_ms）一致。
        self.min_direction_hold_s = 0.03
        self._down_at: dict[str, float] = {}
        self.short_holds = 0
        self._lock = threading.RLock()
        self.active: set[str] = set()
        self.facing = "right"      # D9：朝向 = 最后一次按下的左右键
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
        """施法后摇：t（perf_counter 时刻）之前不按移动键。"""
        with self._lock:
            self._move_ready_at = max(self._move_ready_at, float(t))

    def movement_hold_remaining(self) -> float:
        """施法后摇还要等多久才允许按移动键（秒）。"""
        return max(0., self._move_ready_at - self._clock()) if self.exclusive else 0.

    def cancel_movement_hold(self) -> None:
        """瞬移会取消技能后摇（11-14 用户）：马上要按方向+瞬移时解除等待。"""
        with self._lock:
            self._move_ready_at = 0.0

    def _wait_movement_ready(self, key: str) -> None:
        if not self.exclusive or key in self.active:
            return
        if key not in MOVEMENT_KEYS:
            # 先松再按（11-09）：刚松开方向键就按技能时，至少隔 action_gap_s，两个键不挤在同一两毫秒里
            if self._move_up_at is not None and not (self.active & MOVEMENT_KEYS):
                wait = self._move_up_at + self.action_gap_s - self._clock()
                if wait > 0:
                    self._sleep(min(wait, self.action_gap_s))
            return
        wait = self._move_ready_at - self._clock()
        if wait > 0:
            self._sleep(min(wait, 1.0))

    def _force_release(self, keys: set[str], why: str) -> None:
        self.overlaps += 1
        log.warning("按键互斥：%s，强制松开 %s（第 %d 次；战斗逻辑本应已处理，这里是兜底）",
                    why, "/".join(sorted(keys)), self.overlaps)
        for other in sorted(keys):
            self.backend.send(self.keymap[other], False)
            self.active.discard(other)
            self.overlap_stats.update(self.active)
            self._emit(other, False)

    def _before_down(self, key: str) -> None:
        """持锁调用：按下前处理与另一类键的冲突。"""
        if not self.exclusive:
            return
        if key in MOVEMENT_KEYS:
            actions = {k for k in self.active if k not in MOVEMENT_KEYS}
            if actions:
                self._force_release(actions, f"按 {key} 时技能还按着")
            return
        if self.active & MOVEMENT_KEYS:
            # 走着出手：允许，记下时刻；超时还没停步就强制松开方向键
            self._action_down_at = self._clock()
            timer = threading.Timer(self.max_overlap_s, self._overlap_watchdog, args=(self._action_down_at,))
            timer.daemon = True
            timer.start()

    def _overlap_watchdog(self, since: float) -> None:
        with self._lock:
            moving = self.active & MOVEMENT_KEYS
            if self._action_down_at != since or not moving or not (self.active - MOVEMENT_KEYS):
                return
            self._force_release(moving, f"技能键按下 {self.max_overlap_s * 1000:.0f}ms 后方向键还按着")

    def _overlap_wait(self, key: str) -> float:
        """持锁调用：走着出手后松方向键，至少要等到技能键按下 overlap_s 之后；返回还要等多久。
        11-08 实测：先判断再取锁，行走线程判断时技能还没按下，取到锁时技能刚按下，方向键 1ms 内就松了
        （84 次重叠全是 0~1ms），所以判断和发送必须在同一把锁里。"""
        if not self.exclusive or key not in MOVEMENT_KEYS or key not in self.active:
            return 0.0
        since = self._action_down_at
        if since is None or not (self.active - MOVEMENT_KEYS):
            return 0.0
        return since + self.overlap_s - self._clock()

    def key_down(self, key: str) -> None:
        self.physical(key)
        self._wait_movement_ready(key)
        with self._lock:
            physical = self.physical(key)
            if not self.gate():
                self.release_all()
                raise InputBlocked("游戏窗口不在前台或输入已被禁用")
            if key in self.active:
                return
            self._before_down(key)
            self.backend.send(physical, True)
            self.active.add(key)
            self._down_at[key] = self._clock()
            self.overlap_stats.update(self.active)
            if key in ("left", "right"):
                self.facing = key
        self._emit(key, True)

    def _repeat_guard(self, key: str, physical: str) -> None:
        """11-09 实测 ESP32 下真卡键 3 次，都是方向键在自动重复、松键刚好落在一次重复之后 0.2~4.4ms
        （09:39、17:39、20:08）。Windows 收到了松开，游戏没认。所以松方向键前看一眼最近一次重复：
        - 刚重复过不到 repeat_guard_s：等到满 repeat_guard_s 再松；
        - 离上次重复已超过 repeat_safe_s：下一次重复随时会来（间隔 29~45ms），等它来了、再过 repeat_guard_s 才松。
        最多等 repeat_wait_max_s；不在重复（按住不到半秒）或没有 Raw Input 监视时不等。"""
        monitor = self.repeat_monitor
        if (monitor is None or not self.repeat_guard_s or key not in MOVEMENT_KEYS
                or key not in self.active):
            return
        start = self._clock()
        while True:
            last = monitor.last_repeat(physical)
            now = self._clock()
            if last is None or now-last > 0.08:
                break                                   # 没在自动重复
            since = now-last
            if self.repeat_guard_s <= since <= self.repeat_safe_s or now-start >= self.repeat_wait_max_s:
                break
            self._sleep(0.001)
        waited = self._clock()-start
        if waited > 0.0005:
            with self._lock:
                self.guarded += 1
                self.guard_wait_s += waited

    def _guard_note(self) -> str:
        with self._lock:
            note = ""
            if self.guarded:
                note += f"；松键避开自动重复 {self.guarded} 次，平均等 {self.guard_wait_s/self.guarded*1000:.1f}ms"
            if self.short_holds:
                note += f"；方向键过短点按补足 {self.short_holds} 次"
            return note

    def _min_hold(self, key: str) -> None:
        """左右键按下不足 min_direction_hold_s 就要松：不持锁补足剩余时长。"""
        if key not in ("left", "right") or not self.min_direction_hold_s:
            return
        with self._lock:
            since = self._down_at.get(key) if key in self.active else None
        if since is None:
            return
        wait = since + self.min_direction_hold_s - self._clock()
        if wait > 0:
            with self._lock:
                self.short_holds += 1
            log.info("方向键 %s 只按了 %.1fms 就要松开，补足到 %.0fms",
                     key, (self.min_direction_hold_s - wait) * 1000, self.min_direction_hold_s * 1000)
            self._sleep(wait)

    def key_up(self, key: str) -> None:
        physical = self.physical(key)
        self._min_hold(key)
        self._repeat_guard(key, physical)
        while True:
            with self._lock:
                wait = self._overlap_wait(key)
                if wait <= 0:
                    self.backend.send(physical, False)  # 松键不经过门控
                    if key in MOVEMENT_KEYS and key in self.active:
                        self._move_up_at = self._clock()
                    self.active.discard(key)
                    self.overlap_stats.update(self.active)
                    break
            self._sleep(min(wait, self.overlap_s))    # 不持锁等，急停 / 失焦松键不受影响
        self._emit(key, False)

    def release_all(self) -> None:
        """全局急停边界：松开记录中的全部按键，并对所有已配置键补发一次 KEYUP。"""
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
            if released & MOVEMENT_KEYS:
                self._move_up_at = self._clock()
            self.active.clear()
            self.overlap_stats.update(self.active)
        for key in released:
            self._emit(key, False)

    def log_overlaps(self) -> None:
        """收工时写一行本次运行的累计重叠统计。"""
        with self._lock:
            stats = self.overlap_stats
            stats.report("本次运行累计", stats.total, stats.abnormal)

    def tap(self, key: str, hold_s: float = 0.05) -> None:
        self.key_down(key)
        try:
            time.sleep(hold_s)
        finally:
            self.key_up(key)


class FocusGuard(threading.Thread):
    """游戏失焦（或窗口消失）时立即释放全部按键。"""

    def __init__(self, driver: InputDriver, is_foreground: Callable[[], bool], poll_s: float):
        super().__init__(daemon=True, name="FocusGuard")
        self.driver = driver
        self.is_foreground = is_foreground
        self.poll_s = poll_s
        self._stop = threading.Event()

    def run(self) -> None:
        while not self._stop.wait(self.poll_s):
            if self.driver.active and not self.is_foreground():
                log.warning("游戏失焦，释放全部按键 %s", sorted(self.driver.active))
                self.driver.release_all()

    def stop(self) -> None:
        self._stop.set()
