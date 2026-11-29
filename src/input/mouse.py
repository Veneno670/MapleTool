"""Win32 鼠标与按键状态：客户区坐标换算、移动/点击光标、读取物理按键。

测谎自动通关（anticheat.mouse）和全局急停热键（input.hotkey）共用。
"""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

_VK = {**{f"F{i}": 0x6F + i for i in range(1, 13)}, "ESC": 0x1B, "PAUSE": 0x13}


class Win32Mouse:
    """真实后端：客户区坐标 → 屏幕坐标 → 光标。"""
    SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79
    MOVE_ABS_VDESK = 0x0001 | 0x8000 | 0x4000

    def __init__(self):
        self.u32 = ctypes.windll.user32

    def client_to_screen(self, hwnd: int, x: int, y: int) -> tuple[int, int] | None:
        if not hwnd or not self.u32.IsWindow(hwnd) or self.u32.IsIconic(hwnd):
            return None
        pt = wintypes.POINT(x, y)
        if not self.u32.ClientToScreen(wintypes.HWND(hwnd), ctypes.byref(pt)):
            return None
        return pt.x, pt.y

    def cursor(self) -> tuple[int, int]:
        point = wintypes.POINT()
        self.u32.GetCursorPos(ctypes.byref(point))
        return point.x, point.y

    def move(self, sx: int, sy: int) -> None:
        u = self.u32
        u.SetCursorPos(sx, sy)
        vx, vy = u.GetSystemMetrics(self.SM_XVIRTUALSCREEN), u.GetSystemMetrics(self.SM_YVIRTUALSCREEN)
        vw, vh = u.GetSystemMetrics(self.SM_CXVIRTUALSCREEN), u.GetSystemMetrics(self.SM_CYVIRTUALSCREEN)
        if vw > 1 and vh > 1:
            u.mouse_event(self.MOVE_ABS_VDESK, int(round((sx - vx) * 65535.0 / (vw - 1))),
                          int(round((sy - vy) * 65535.0 / (vh - 1))), 0, 0)

    MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004

    def click(self, sx: int, sy: int) -> None:
        self.move(sx, sy)
        time.sleep(0.03)
        self._left(True)
        time.sleep(0.05)
        self._left(False)

    def _left(self, down: bool) -> None:
        self.u32.mouse_event(self.MOUSEEVENTF_LEFTDOWN if down else self.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)

    def key_down(self, name: str) -> bool:
        vk = _VK.get(name.upper())
        return bool(vk and self.u32.GetAsyncKeyState(vk) & 0x8000)
