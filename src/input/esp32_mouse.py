"""双机 ESP32 相对坐标硬件鼠标：跟踪 PC2 光标位置并发送相对位移，本机仅做 F7 等物理热键只读轮询。"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path

from src.input.esp32_hid import Esp32Hid
from src.input.mouse import is_key_down

log = logging.getLogger(__name__)


class Esp32Mouse:
    def __init__(self, device: Esp32Hid, screen_size: tuple[int, int] = (1920, 1080),
                 client_origin=None, store: Path | None = None,
                 locate: Callable[[tuple[int, int] | None], tuple[int, int] | None] | None = None):
        self.device = device
        self.screen_size = tuple(screen_size) if screen_size else (1920, 1080)
        self.client_origin = client_origin
        self.store = Path(store) if store else None
        self._store_lock = threading.Lock()
        self._saved: tuple[int, int] | None = None
        self.last_sent: tuple[int, int] | None = self._load()
        self.locate = locate
        self._lost_logged = False
        self._homing = False

    def _screen(self) -> tuple[int, int]:
        return self.screen_size

    def _load(self) -> tuple[int, int] | None:
        if self.store is None:
            return None
        try:
            data = json.loads(self.store.read_text(encoding="utf-8"))
            if [int(v) for v in data["screen"]] != [int(v) for v in self._screen()]:
                log.info("鼠标位置记录的屏幕尺寸 %s 与现在 %s 不同，不用", data["screen"], list(self._screen()))
                return None
            point = (int(data["point"][0]), int(data["point"][1]))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            log.warning("鼠标位置记录读取失败：%s", self.store, exc_info=True)
            return None
        self._saved = point
        log.info("读回上次的鼠标位置 %s", point)
        return point

    def flush(self) -> None:
        if self.store is None:
            return
        with self._store_lock:
            point = self.last_sent
            if point is None or point == self._saved:
                return
            try:
                self.store.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.store.with_suffix(".tmp")
                tmp.write_text(json.dumps({"point": list(point), "screen": list(self._screen()),
                                           "saved_at": round(time.time(), 1)}), encoding="utf-8")
                os.replace(tmp, self.store)
                self._saved = point
            except OSError:
                log.warning("鼠标位置记录写入失败：%s", self.store, exc_info=True)

    def client_to_screen(self, x_or_hwnd: int, y_or_x: int, maybe_y: int | None = None) -> tuple[int, int] | None:
        x, y = (x_or_hwnd, y_or_x) if maybe_y is None else (y_or_x, maybe_y)
        if self.client_origin is None:
            return int(x), int(y)
        origin = self.client_origin()
        if origin is None:
            return None
        return origin[0] + int(x), origin[1] + int(y)

    def cursor(self) -> tuple[int, int] | None:
        return self.last_sent

    def move(self, sx: int, sy: int) -> None:
        if self._homing:
            return
        width, height = self._screen()
        target = (min(width - 1, max(0, int(sx))), min(height - 1, max(0, int(sy))))
        if not self._move_relative(target):
            return
        self.last_sent = target

    def _move_relative(self, target: tuple[int, int]) -> bool:
        current = self.last_sent
        if current is None and self.locate is not None:
            current = self.locate(None)
            if current is not None:
                log.info("在采集画面里找到光标 %s，之后按它算相对移动", current)
        if current is None:
            if not self._lost_logged:
                self._lost_logged = True
                log.warning("相对坐标鼠标：尚未知晓 PC2 光标位置，等待画面定位或归位")
            return False
        self._lost_logged = False
        dx, dy = target[0] - int(current[0]), target[1] - int(current[1])
        if dx or dy:
            self.device.move_rel(dx, dy)
        return True

    def resync(self, point: tuple[int, int]) -> None:
        self.last_sent = (int(point[0]), int(point[1]))
        self.flush()

    def screen_px(self) -> tuple[int, int]:
        return tuple(self._screen())

    def begin_home(self) -> bool:
        if self.client_origin is None:
            return False
        self._homing = True
        return True

    def nudge(self, dx: int, dy: int) -> None:
        if dx or dy:
            self.device.move_rel(int(dx), int(dy))

    def end_home(self, point: tuple[int, int] | None) -> None:
        self.last_sent = None if point is None else (int(point[0]), int(point[1]))
        self._homing = False
        self.flush()

    def key_down(self, name: str) -> bool:
        return is_key_down(name)
