"""ESP32 鼠标：移动和点击走硬件（Esp32Hid），坐标换算和读键状态仍用 Win32。

双机时 PC2 的光标读不到：记住上一次发出的坐标并存盘（11-25），固件 3 起按相对位移移动（11-26），
找不到光标时由 IdleMouse 归位到屏幕左上角（11-27）。
"""
from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable
from pathlib import Path

from src.input.esp32_hid import ABS_MAX, MOUSE_LEFT, Esp32Hid
from src.input.mouse import Win32Mouse

log = logging.getLogger(__name__)


class Esp32Mouse(Win32Mouse):
    """移动和点击走硬件；坐标换算和读键状态仍用 Win32，它们不产生输入。"""

    def __init__(self, device: Esp32Hid, screen_size: tuple[int, int] | None = None,
                 client_origin=None, store: Path | None = None,
                 locate: Callable[[tuple[int, int] | None], tuple[int, int] | None] | None = None):
        """双机模式：ESP32 插在 PC2，绝对坐标按 PC2 屏幕（screen_size）换算；
        client_origin() 给出客户区在 PC2 屏幕上的左上角（找不到时 None）。PC2 的光标读不到，
        cursor() 返回本工具上一次发出的绝对坐标（PC2 鼠标平时只有 ESP32 在动）。
        store：把上一次发出的坐标存到这个文件，下次启动读回来（11-25：每次重启后第一局测谎
        不知道光标在哪，鼠标直接跳到目标上）；屏幕尺寸变了就不用旧坐标。
        固件 3（相对坐标鼠标）：移动量 = 目标 − 当前位置。双机时当前位置就是记下的坐标，不知道时用
        locate(None) 在采集画面里找一次光标（core 注入）；单机时直接读本机光标。"""
        super().__init__()
        self.device = device
        self.screen_size = tuple(screen_size) if screen_size else None
        self.client_origin = client_origin
        self.store = Path(store) if store else None
        self._saved: tuple[int, int] | None = None
        self._saved_at = -1e9
        self.last_sent: tuple[int, int] | None = self._load()
        self.locate = locate
        self._lost_logged = False
        self._homing = False            # 归位途中：其他移动一律不发（11-27）

    def _screen(self) -> tuple[int, int]:
        if self.screen_size:
            return self.screen_size
        return self.u32.GetSystemMetrics(0), self.u32.GetSystemMetrics(1)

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
        """把上一次发出的坐标写盘（移动中最多每秒一次；一段移动结束、测谎结束时调用）。"""
        point = self.last_sent
        if self.store is None or point is None or point == self._saved:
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

    def client_to_screen(self, hwnd: int, x: int, y: int) -> tuple[int, int] | None:
        if self.client_origin is None:
            return super().client_to_screen(hwnd, x, y)
        origin = self.client_origin()
        if origin is None:
            return None
        return origin[0] + x, origin[1] + y

    def cursor(self):
        # 双机时 PC1 的光标与 PC2 无关。ESP32 是绝对定位，上一次发出的点就是 PC2 光标现在的位置
        # （除非有人动过 PC2 的鼠标）；测谎平滑器靠它从光标处滑入目标，读不到时会直接跳到目标上
        # （11-25 双机首局测谎开局就是直接跳过去的）。本次启动还没发过坐标时返回 None。
        if self.client_origin is not None:
            return self.last_sent
        return super().cursor()

    def move(self, sx: int, sy: int) -> None:
        if self._homing:
            return
        width, height = self._screen()
        target = (min(width - 1, max(0, int(sx))), min(height - 1, max(0, int(sy))))
        if getattr(self.device, "relative", False):
            if not self._move_relative(target):
                return
        else:
            self.device.move(min(ABS_MAX, max(0, round(sx * ABS_MAX / (width - 1)))),
                             min(ABS_MAX, max(0, round(sy * ABS_MAX / (height - 1)))))
        self.last_sent = target
        if self.store is not None and time.monotonic() - self._saved_at >= 1.0:
            self._saved_at = time.monotonic()
            self.flush()

    def _move_relative(self, target: tuple[int, int]) -> bool:
        if self.client_origin is None:
            current = super().cursor()          # 单机：本机光标读得到，每次按实际位置算（有偏差下一步就补回）
        else:
            current = self.last_sent
            if current is None and self.locate is not None:
                current = self.locate(None)
                if current is not None:
                    log.info("在采集画面里找到光标 %s，之后按它算相对移动", current)
        if current is None:
            if not self._lost_logged:
                self._lost_logged = True
                log.warning("相对坐标鼠标：不知道 PC2 光标在哪（采集画面里也没找到），先不移动")
            return False
        self._lost_logged = False
        dx, dy = target[0] - int(current[0]), target[1] - int(current[1])
        if dx or dy:
            self.device.move_rel(dx, dy)
        return True

    def resync(self, point: tuple[int, int]) -> None:
        """画面核对发现记的位置和实际不一样：改用看到的位置（之后的相对移动按它算）。"""
        self.last_sent = (int(point[0]), int(point[1]))
        self.flush()

    # ---- 归位（11-27）：双机相对鼠标找不到光标时，把它推到屏幕左上角，那里是确定的位置 ----
    def screen_px(self) -> tuple[int, int]:
        return tuple(self._screen())

    def begin_home(self) -> bool:
        """只有双机 + 相对坐标鼠标需要归位；返回 False 表示不适用。"""
        if self.client_origin is None or not getattr(self.device, "relative", False):
            return False
        self._homing = True
        return True

    def nudge(self, dx: int, dy: int) -> None:
        """归位途中的一步相对位移（不改记账）。"""
        if dx or dy:
            self.device.move_rel(int(dx), int(dy))

    def end_home(self, point: tuple[int, int] | None) -> None:
        """point=(0, 0)：推到角上了；None：中途停下，位置未知。"""
        self.last_sent = None if point is None else (int(point[0]), int(point[1]))
        self._homing = False
        self.flush()

    def _left(self, down: bool) -> None:
        self.device.button(MOUSE_LEFT, down)
