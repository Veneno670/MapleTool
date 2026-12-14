"""进程级系统环境辅助（管理员检查、高 DPI 感知）；惰性加载 ctypes，不碰任何游戏窗口句柄。"""
from __future__ import annotations

import sys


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
