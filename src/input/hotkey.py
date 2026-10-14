"""全局急停热键：轮询物理按键状态（GetAsyncKeyState），游戏或任何窗口在前台都能触发。"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

log = logging.getLogger(__name__)


class HotkeyWatcher(threading.Thread):
    def __init__(self, key: str, on_press: Callable[[], None], poll_s: float = 0.03,
                 is_down: Callable[[str], bool] | None = None):
        super().__init__(daemon=True, name=f"Hotkey-{key}")
        self.key = key
        self.on_press = on_press
        self.poll_s = poll_s
        if is_down is None:
            from src.anticheat.mouse import Win32Mouse
            is_down = Win32Mouse().key_down
        self.is_down = is_down
        self._stop = threading.Event()

    def poll(self, was_down: bool) -> bool:
        """按下沿触发一次；按住不重复触发。返回本次是否按下。"""
        down = self.is_down(self.key)
        if down and not was_down:
            try:
                self.on_press()
            except Exception:
                log.exception("热键 %s 处理失败", self.key)
        return down

    def run(self) -> None:
        down = False
        while not self._stop.wait(self.poll_s):
            down = self.poll(down)

    def stop(self) -> None:
        self._stop.set()
