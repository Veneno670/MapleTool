"""定位游戏窗口并给出 Client Area 几何与 WGC 画面裁剪偏移。"""

from __future__ import annotations

from dataclasses import dataclass

from src.window import win32
from src.window.win32 import Rect


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    title: str
    class_name: str
    client: Rect          # Client Area 在屏幕上的 (x, y, w, h)
    frame: Rect           # DWM 可见边界
    window: Rect          # GetWindowRect
    dpi: int
    minimized: bool
    foreground: bool

    @property
    def client_size(self) -> tuple[int, int]:
        return (self.client[2], self.client[3])


def crop_offset(frame_size: tuple[int, int], info: WindowInfo) -> tuple[int, int] | None:
    """由捕获画面尺寸判断它对应哪种窗口矩形，返回 Client Area 在画面内的左上角偏移。

    WGC 画面一般等于 DWM 可见边界；个别系统等于 GetWindowRect。都对不上返回 None。
    """
    fw, fh = frame_size
    cx, cy, cw, ch = info.client
    for rx, ry, rw, rh in (info.frame, info.window):
        if (rw, rh) == (fw, fh):
            ox, oy = cx - rx, cy - ry
            if 0 <= ox and 0 <= oy and ox + cw <= fw and oy + ch <= fh:
                return (ox, oy)
    return None


class WindowManager:
    def __init__(self, cfg: dict):
        wcfg = cfg["window"]
        self.title = wcfg["title"]
        self.match = wcfg.get("match", "exact")
        self.class_name = wcfg.get("class_name") or ""
        self.expected_size = tuple(wcfg["client_size"])
        self.hwnd: int | None = None

    def _matches(self, hwnd: int) -> bool:
        title = win32.window_text(hwnd)
        if self.match == "exact":
            ok = title == self.title
        else:
            ok = self.title in title
        if ok and self.class_name:
            ok = win32.class_name(hwnd) == self.class_name
        return ok

    def find(self) -> int | None:
        if self.hwnd and win32.is_window(self.hwnd) and self._matches(self.hwnd):
            return self.hwnd
        self.hwnd = next((h for h in win32.enum_visible_windows() if self._matches(h)), None)
        return self.hwnd

    def info(self) -> WindowInfo | None:
        hwnd = self.find()
        if hwnd is None:
            return None
        return WindowInfo(
            hwnd=hwnd,
            title=win32.window_text(hwnd),
            class_name=win32.class_name(hwnd),
            client=win32.client_rect_on_screen(hwnd),
            frame=win32.frame_bounds(hwnd),
            window=win32.window_rect(hwnd),
            dpi=win32.dpi_for_window(hwnd),
            minimized=win32.is_minimized(hwnd),
            foreground=win32.foreground_window() == hwnd,
        )

    def size_ok(self, info: WindowInfo) -> bool:
        return info.client_size == self.expected_size
