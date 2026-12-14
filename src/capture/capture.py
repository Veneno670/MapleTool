"""双机采集卡 Client Area 取帧管理：从采集卡整屏画面裁出 PC2 上的 1366×768 游戏客户区，并拦截过期帧与整屏黑画面。"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

import numpy as np

from src.capture.card import RemoteScreen, WindowInfo, crop_offset

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class FramePacket:
    image: np.ndarray      # BGR，Client Area，形状 (h, w, 3)
    timestamp: float       # time.perf_counter()，帧到达时刻
    frame_id: int
    backend: str


class CaptureManager:
    def __init__(self, cfg: dict, windows: RemoteScreen):
        ccfg = cfg["capture"]
        card_cfg = ccfg.get("card", {}) or {}
        self.windows = windows
        self.max_frame_age_s = float(card_cfg.get("max_frame_age_ms", 500)) / 1000.0
        self._lock = threading.Lock()
        self._info: WindowInfo | None = None
        self.backend_name = "card"
        self.last_error = ""
        self._fps_count = 0
        self._fps_t0 = time.perf_counter()
        self._last_id = -1
        self.latest: FramePacket | None = None
        self.fps = 0.0

    def window_info(self, force: bool = False) -> WindowInfo | None:
        self._info = self.windows.info()
        return self._info

    def get_frame(self) -> FramePacket | None:
        """返回最新有效 Client Area 帧；断流、帧超龄（>max_frame_age_ms）或整屏黑画面一律拒绝返回。"""
        with self._lock:
            info = self.window_info(force=True)
            if info is None:
                self.last_error = getattr(self.windows, "last_error", "") or "未找到游戏客户区"
                return None
            latest = self.windows.latest_raw()
            if latest is None:
                self.last_error = getattr(self.windows, "last_error", "") or "采集卡没有画面"
                return None
            raw, ts, fid = latest
            now = time.perf_counter()
            if now - ts > self.max_frame_age_s:
                self.last_error = f"采集卡画面已过期（{int((now - ts) * 1000)}ms 无新帧）"
                return None
            if int(raw[::8, ::8].max()) <= 8:
                self.last_error = "采集卡收到整屏黑画面"
                return None
            offset = crop_offset((raw.shape[1], raw.shape[0]), info)
            if offset is None:
                self.last_error = f"采集画面 {raw.shape[1]}x{raw.shape[0]} 与客户区 {info.client} 不符"
                return None
            ox, oy = offset
            w, h = info.client_size
            packet = FramePacket(raw[oy:oy + h, ox:ox + w], ts, fid, "card")
            self.latest = packet
            self.last_error = ""
            self.backend_name = "card"
            hw_fps = self.windows.hardware_fps() if hasattr(self.windows, "hardware_fps") else 0.0
            if hw_fps > 0:
                self.fps = hw_fps
            else:
                if packet.frame_id != self._last_id:
                    self._last_id = packet.frame_id
                    self._fps_count += 1
                if now - self._fps_t0 >= 1.0:
                    self.fps = self._fps_count / (now - self._fps_t0)
                    self._fps_count, self._fps_t0 = 0, now
            return packet

    def stop(self) -> None:
        with self._lock:
            if hasattr(self.windows, "stop"):
                self.windows.stop()
