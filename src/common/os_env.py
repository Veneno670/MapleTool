"""进程级系统环境辅助（管理员检查、高 DPI 感知、高精度定时与防后台节流）；惰性加载 ctypes，不碰任何游戏窗口句柄。"""
from __future__ import annotations

import atexit
import logging
import sys
import threading

log = logging.getLogger(__name__)

_PROCESS_POWER_THROTTLING = 4
_POWER_THROTTLING_VERSION = 1
_THROTTLE_EXECUTION_SPEED = 0x1
_THROTTLE_IGNORE_TIMER_RESOLUTION = 0x4
_TIMERR_NOERROR = 0

_guard_lock = threading.Lock()
_timer_refs = 0
_throttle_refs = 0
_throttle_applied_mask = 0
_atexit_registered = False


def enable_dpi_awareness() -> bool:
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        return bool(user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)))
    except Exception:
        return False


def is_admin() -> bool:
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _set_timer_period(enable: bool, period_ms: int = 1) -> bool:
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        winmm = ctypes.WinDLL("winmm", use_last_error=False)
        fn = winmm.timeBeginPeriod if enable else winmm.timeEndPeriod
        fn.argtypes = [ctypes.c_uint]
        fn.restype = ctypes.c_uint
        return int(fn(int(period_ms))) == _TIMERR_NOERROR
    except Exception:
        return False


def _set_power_throttling(control_mask: int, state_mask: int) -> bool:
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        class _State(ctypes.Structure):
            _fields_ = [
                ("Version", ctypes.c_ulong),
                ("ControlMask", ctypes.c_ulong),
                ("StateMask", ctypes.c_ulong),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.SetProcessInformation.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_ulong,
        ]
        kernel32.SetProcessInformation.restype = ctypes.c_int
        state = _State(_POWER_THROTTLING_VERSION, int(control_mask), int(state_mask))
        return bool(
            kernel32.SetProcessInformation(
                kernel32.GetCurrentProcess(),
                _PROCESS_POWER_THROTTLING,
                ctypes.byref(state),
                ctypes.sizeof(state),
            )
        )
    except Exception:
        return False


def _apply_disable_throttling() -> int:
    """尝试同时关闭后台 CPU 降频与后台定时精度放粗；旧系统不认 0x4 时自动退回仅关闭 CPU 降频。"""
    both = _THROTTLE_EXECUTION_SPEED | _THROTTLE_IGNORE_TIMER_RESOLUTION
    if _set_power_throttling(both, 0):
        return both
    if _set_power_throttling(_THROTTLE_EXECUTION_SPEED, 0):
        return _THROTTLE_EXECUTION_SPEED
    return 0


def _cleanup_on_exit() -> None:
    global _timer_refs, _throttle_refs, _throttle_applied_mask
    with _guard_lock:
        if _timer_refs > 0:
            _set_timer_period(False, 1)
            _timer_refs = 0
        if _throttle_refs > 0 and _throttle_applied_mask:
            _set_power_throttling(0, 0)
            _throttle_refs = 0
            _throttle_applied_mask = 0


class ProcessPerformanceGuard:
    """进程级高精度定时与防后台电源节流守卫：仅作用于当前进程，退出时自动配对释放。"""

    def __init__(self, *, timer_fn=_set_timer_period, throttle_fn=_apply_disable_throttling,
                 restore_throttle_fn=lambda: _set_power_throttling(0, 0)):
        self._timer_fn = timer_fn
        self._throttle_fn = throttle_fn
        self._restore_throttle_fn = restore_throttle_fn
        self._active = False
        self._held_timer = False
        self._held_throttle = False
        self._applied_mask = 0

    @property
    def active(self) -> bool:
        return self._active

    def status(self) -> dict[str, bool]:
        return {
            "active": self._active,
            "timer_1ms": self._held_timer,
            "power_throttling_disabled": bool(self._applied_mask & _THROTTLE_EXECUTION_SPEED),
            "timer_resolution_protected": bool(self._applied_mask & _THROTTLE_IGNORE_TIMER_RESOLUTION),
        }

    def acquire(self) -> dict[str, bool]:
        global _timer_refs, _throttle_refs, _throttle_applied_mask, _atexit_registered
        with _guard_lock:
            if self._active:
                return self.status()
            use_global = (self._timer_fn is _set_timer_period and self._throttle_fn is _apply_disable_throttling)
            if use_global and not _atexit_registered:
                atexit.register(_cleanup_on_exit)
                _atexit_registered = True

            if use_global:
                if _timer_refs == 0:
                    if self._timer_fn(True, 1):
                        _timer_refs = 1
                        self._held_timer = True
                else:
                    _timer_refs += 1
                    self._held_timer = True
                if _throttle_refs == 0:
                    mask = int(self._throttle_fn() or 0)
                    if mask:
                        _throttle_refs = 1
                        _throttle_applied_mask = mask
                        self._held_throttle = True
                        self._applied_mask = mask
                else:
                    _throttle_refs += 1
                    self._held_throttle = True
                    self._applied_mask = _throttle_applied_mask
            else:
                self._held_timer = bool(self._timer_fn(True, 1))
                mask = int(self._throttle_fn() or 0)
                self._held_throttle = bool(mask)
                self._applied_mask = mask

            self._active = True
            return self.status()

    def release(self) -> None:
        global _timer_refs, _throttle_refs, _throttle_applied_mask
        with _guard_lock:
            if not self._active:
                return
            use_global = (self._timer_fn is _set_timer_period and self._throttle_fn is _apply_disable_throttling)
            if self._held_timer:
                if use_global:
                    _timer_refs = max(0, _timer_refs - 1)
                    if _timer_refs == 0:
                        self._timer_fn(False, 1)
                else:
                    self._timer_fn(False, 1)
                self._held_timer = False
            if self._held_throttle:
                if use_global:
                    _throttle_refs = max(0, _throttle_refs - 1)
                    if _throttle_refs == 0:
                        self._restore_throttle_fn()
                        _throttle_applied_mask = 0
                else:
                    self._restore_throttle_fn()
                self._held_throttle = False
            self._applied_mask = 0
            self._active = False
