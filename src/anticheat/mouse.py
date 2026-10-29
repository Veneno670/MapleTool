"""M6 测谎小游戏自动通关：小游戏进行中把鼠标移到 identity-v6d 跟踪的图形中心。

移植自 liedetect_0930/tools/input_controller.py 的 MouseFollower：
SetCursorPos + 绝对坐标 mouse_event（用户实测游戏能识别），F7 全局中断本轮。
与键盘输入一致：只在「允许控制」打开且游戏在前台时移动。
鼠标左键只用于点击测谎通过弹窗的「确认」（click）。
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

from src.input.mouse import Win32Mouse

log = logging.getLogger(__name__)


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
