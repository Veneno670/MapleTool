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
    def __init__(self):
        self._send = ctypes.WinDLL("user32", use_last_error=True).SendInput
        self._send.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        self._send.restype = wintypes.UINT

    def send(self, physical: str, down: bool) -> None:
        scan, extended = lookup(physical)
        flags = KEYEVENTF_SCANCODE | (0 if down else KEYEVENTF_KEYUP)
        if extended:
            flags |= KEYEVENTF_EXTENDEDKEY
        inp = INPUT(type=INPUT_KEYBOARD)
        inp.ki = KEYBDINPUT(0, scan, flags, 0, 0)
        if self._send(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) != 1:
            raise ctypes.WinError(ctypes.get_last_error())


class InputBlocked(RuntimeError):
    pass


# 键事件监听：(逻辑键, 是否按下, perf_counter 时间戳)
KeyListener = Callable[[str, bool, float], None]


class InputDriver:
    def __init__(self, keymap: dict[str, str], backend, gate: Callable[[], bool]):
        self.keymap = {k: str(v) for k, v in keymap.items()}
        for physical in self.keymap.values():
            lookup(physical)  # 启动时校验配置
        self.backend = backend
        self.gate = gate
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

    def key_down(self, key: str) -> None:
        with self._lock:
            physical = self.physical(key)
            if not self.gate():
                self.release_all()
                raise InputBlocked("游戏窗口不在前台或输入已被禁用")
            if key in self.active:
                return
            self.backend.send(physical, True)
            self.active.add(key)
            if key in ("left", "right"):
                self.facing = key
        self._emit(key, True)

    def key_up(self, key: str) -> None:
        with self._lock:
            physical = self.physical(key)
            self.backend.send(physical, False)  # 松键不经过门控
            self.active.discard(key)
        self._emit(key, False)

    def release_all(self) -> None:
        """全局急停边界：松开记录中的全部按键，并对所有已配置键补发一次 KEYUP。"""
        with self._lock:
            keys = set(self.active) | set(self.keymap)
            for key in keys:
                try:
                    self.backend.send(self.keymap[key], False)
                except OSError:
                    log.exception("release %s failed", key)
            released = set(self.active)
            self.active.clear()
        for key in released:
            self._emit(key, False)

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
