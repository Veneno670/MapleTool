"""M6 测谎小游戏自动通关：小游戏进行中把鼠标移到 identity-v6d 跟踪的图形中心。

移植自 liedetect_0930/tools/input_controller.py 的 MouseFollower：
SetCursorPos + 绝对坐标 mouse_event（用户实测游戏能识别），F7 全局中断本轮。
与键盘输入一致：只在「允许控制」打开且游戏在前台时移动。
鼠标左键只用于点击测谎通过弹窗的「确认」（click）。
"""
from __future__ import annotations

import ctypes
import logging
import threading
import time
from collections.abc import Callable
from ctypes import wintypes

log = logging.getLogger(__name__)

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
        import time
        self.move(sx, sy)
        time.sleep(0.03)
        self.u32.mouse_event(self.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        time.sleep(0.05)
        self.u32.mouse_event(self.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)

    def key_down(self, name: str) -> bool:
        vk = _VK.get(name.upper())
        return bool(vk and self.u32.GetAsyncKeyState(vk) & 0x8000)


class MouseFollower:
    def __init__(self, hwnd: Callable[[], int], allowed: Callable[[], bool],
                 interrupt_key: str = "F7", backend=None):
        self.hwnd, self.allowed = hwnd, allowed
        self.interrupt_key = interrupt_key
        self.backend = backend or Win32Mouse()
        self._lock = threading.Lock()
        self.active = self.interrupted = False
        self.moves = 0
        self.last_screen: tuple[int, int] | None = None
        self.last_error = ""

    def begin(self) -> None:
        with self._lock:
            self.active, self.interrupted, self.moves, self.last_screen = True, False, 0, None
        log.warning("[M6] 测谎小游戏开始，鼠标自动跟随（%s 中断本轮）", self.interrupt_key)

    def end(self) -> None:
        with self._lock:
            if self.active:
                log.warning("[M6] 测谎小游戏结束，鼠标跟随 %d 次%s", self.moves,
                            "（已被中断）" if self.interrupted else "")
            self.active = False

    def interrupt(self, reason: str) -> None:
        with self._lock:
            if self.active and not self.interrupted:
                self.interrupted = True
                log.warning("[M6] 鼠标跟随中断：%s", reason)

    def follow(self, x: float, y: float) -> bool:
        """x, y 为客户区像素（MapleTool 捕获帧即客户区）。"""
        if not self.active or self.interrupted:
            return False
        if self.backend.key_down(self.interrupt_key):
            self.interrupt(f"用户按下 {self.interrupt_key}")
            return False
        if not self.allowed():
            return False
        try:
            pt = self.backend.client_to_screen(self.hwnd(), int(round(x)), int(round(y)))
            if pt is None:
                return False
            if pt != self.last_screen:
                self.backend.move(*pt)
                with self._lock:
                    self.last_screen = pt
                    self.moves += 1
            return True
        except Exception as exc:
            self.last_error = str(exc)
            log.exception("鼠标跟随失败")
            return False

    def click(self, x: float, y: float) -> bool:
        """在客户区 (x, y) 点击一次鼠标左键；需允许控制且游戏在前台。"""
        if not self.allowed():
            return False
        try:
            pt = self.backend.client_to_screen(self.hwnd(), int(round(x)), int(round(y)))
            if pt is None:
                return False
            self.backend.click(*pt)
            with self._lock:
                self.last_screen = pt
            return True
        except Exception as exc:
            self.last_error = str(exc)
            log.exception("鼠标点击失败")
            return False

    def status(self) -> dict:
        with self._lock:
            return {"active": self.active, "interrupted": self.interrupted, "moves": self.moves,
                    "last_screen": self.last_screen, "interrupt_key": self.interrupt_key,
                    "error": self.last_error}
