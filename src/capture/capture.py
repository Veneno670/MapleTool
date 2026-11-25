"""Client Area 捕获：WGC 为主（画面含标题栏，按窗口几何裁剪），屏幕 BitBlt（mss）为回退；
双机模式（backend: card）从采集卡整屏画面裁出 PC2 上的游戏客户区（见 card.py）。"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

import numpy as np

from src.window.window_manager import WindowInfo, WindowManager, crop_offset

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class FramePacket:
    image: np.ndarray      # BGR，Client Area，形状 (h, w, 3)
    timestamp: float       # time.perf_counter()，帧到达时刻
    frame_id: int
    backend: str


class WgcBackend:
    """windows-capture 回调线程只做拷贝；裁剪在取帧时进行。

    ``min_copy_s`` 限制整帧拷贝频率：距上一帧不足该时长的推帧直接丢弃，不做整帧内存复制。
    """

    name = "wgc"

    def __init__(self, hwnd: int, min_interval_ms: int):
        from windows_capture import WindowsCapture

        self._lock = threading.Lock()
        self._raw: np.ndarray | None = None
        self._ts = 0.0
        self._id = 0
        self.closed = False
        self.min_copy_s = 0.
        capture = WindowsCapture(
            cursor_capture=False,
            draw_border=False,
            window_hwnd=hwnd,
            minimum_update_interval=min_interval_ms,
        )

        @capture.event
        def on_frame_arrived(frame, control):
            if time.perf_counter() - self._ts < self.min_copy_s:
                return
            buf = frame.frame_buffer[:, :, :3].copy()
            with self._lock:
                self._raw = buf
                self._ts = time.perf_counter()
                self._id += 1

        @capture.event
        def on_closed():
            self.closed = True
            log.warning("WGC session closed")

        self._control = capture.start_free_threaded()

    def latest(self) -> tuple[np.ndarray, float, int] | None:
        with self._lock:
            if self._raw is None:
                return None
            return self._raw, self._ts, self._id

    def stop(self) -> None:
        try:
            self._control.stop()
        except Exception as exc:  # 会话可能已关闭
            log.debug("WGC stop: %s", exc)


class ScreenBackend:
    """从桌面按 Client Area 屏幕坐标抓取；窗口被遮挡时会抓到遮挡物。"""

    name = "screen"

    def __init__(self):
        self._id = 0

    def grab(self, client) -> tuple[np.ndarray, float, int]:
        import mss  # mss 实例绑定创建线程，取帧可能来自 UI/桥接不同线程，故每次新建

        x, y, w, h = client
        with mss.mss() as sct:
            shot = sct.grab({"left": x, "top": y, "width": w, "height": h})
        self._id += 1
        return np.asarray(shot)[:, :, :3].copy(), time.perf_counter(), self._id

    def stop(self) -> None:
        pass


class CaptureManager:
    def __init__(self, cfg: dict, windows: WindowManager):
        ccfg = cfg["capture"]
        self.windows = windows
        self.preferred = ccfg.get("backend", "wgc")
        self.fallback = ccfg.get("fallback", "screen")
        self.min_interval_ms = int(ccfg.get("wgc_min_interval_ms", 16))
        # 待机（无测谎）时消费者最多 30fps，多余的推帧不拷贝（间隔留余量，免得帧抖动隔两帧才拷）；set_fast(True) 恢复全速
        self.idle_copy_s = max(0., float(ccfg.get("wgc_idle_interval_ms", 0)) / 1000.0)
        self._fast = False
        self.window_refresh_s = ccfg.get("window_refresh_ms", 250) / 1000.0
        self._lock = threading.Lock()
        self._wgc: WgcBackend | None = None
        self._wgc_hwnd: int | None = None
        self._screen: ScreenBackend | None = None
        self._info: WindowInfo | None = None
        self._info_ts = 0.0
        self.backend_name = "none"
        self.last_error = ""
        self._fps_count = 0
        self._fps_t0 = time.perf_counter()
        self._last_id = -1
        self.latest = None  # Complete immutable packet; readable without the capture lock at stop.
        self.fps = 0.0

    def window_info(self, force: bool = False) -> WindowInfo | None:
        now = time.perf_counter()
        if force or now - self._info_ts > self.window_refresh_s:
            self._info = self.windows.info()
            self._info_ts = now
        return self._info

    def _ensure_wgc(self, info: WindowInfo) -> WgcBackend | None:
        if self._wgc and (self._wgc.closed or self._wgc_hwnd != info.hwnd):
            self._wgc.stop()
            self._wgc = None
        if self._wgc is None:
            try:
                self._wgc = WgcBackend(info.hwnd, self.min_interval_ms)
                self._wgc_hwnd = info.hwnd
                self._wgc.min_copy_s = self._copy_interval()
                log.info("WGC 启动：拷贝间隔 %s", "全速" if self._fast or not self.idle_copy_s
                         else f"待机 ≥{self.idle_copy_s*1000:.0f}ms/帧")
            except Exception as exc:
                self.last_error = f"WGC 启动失败: {exc}"
                log.error(self.last_error)
                return None
        return self._wgc

    def _copy_interval(self) -> float:
        return 0. if self._fast else self.idle_copy_s

    def set_fast(self, fast: bool) -> None:
        """测谎预告/小游戏期间需要全速帧；只改一个属性，不取捕获锁。"""
        fast = bool(fast)
        if fast == self._fast:
            return
        self._fast = fast
        wgc = self._wgc
        if wgc is not None:
            wgc.min_copy_s = self._copy_interval()
        if self.preferred != "card":   # 采集卡一直全速，没有待机节流
            log.info("WGC 拷贝帧率：%s", "全速" if fast else f"待机 ≥{self.idle_copy_s*1000:.0f}ms/帧")

    def _from_wgc(self, info: WindowInfo) -> FramePacket | None:
        wgc = self._ensure_wgc(info)
        latest = wgc.latest() if wgc else None
        if latest is None:
            return None
        raw, ts, fid = latest
        offset = crop_offset((raw.shape[1], raw.shape[0]), info)
        if offset is None:
            self.last_error = (
                f"WGC 画面 {raw.shape[1]}x{raw.shape[0]} 与窗口几何不符 "
                f"frame={info.frame} window={info.window}"
            )
            return None
        ox, oy = offset
        w, h = info.client_size
        return FramePacket(raw[oy:oy + h, ox:ox + w], ts, fid, "wgc")

    def _from_card(self, info: WindowInfo) -> FramePacket | None:
        latest = self.windows.latest_raw()
        if latest is None:
            self.last_error = self.windows.last_error or "采集卡没有画面"
            return None
        raw, ts, fid = latest
        offset = crop_offset((raw.shape[1], raw.shape[0]), info)
        if offset is None:
            self.last_error = f"采集画面 {raw.shape[1]}x{raw.shape[0]} 与客户区 {info.client} 不符"
            return None
        ox, oy = offset
        w, h = info.client_size
        return FramePacket(raw[oy:oy + h, ox:ox + w], ts, fid, "card")

    def _from_screen(self, info: WindowInfo) -> FramePacket:
        if self._screen is None:
            self._screen = ScreenBackend()
        img, ts, fid = self._screen.grab(info.client)
        return FramePacket(img, ts, fid, "screen")

    def get_frame(self) -> FramePacket | None:
        """返回最新 Client Area 帧；找不到窗口或窗口最小化时返回 None。"""
        with self._lock:
            info = self.window_info(force=self.preferred == "card")
            if info is None:
                self.last_error = (getattr(self.windows, "last_error", "") or "未找到游戏窗口"
                                   if self.preferred == "card" else "未找到游戏窗口")
                return None
            if info.minimized:
                self.last_error = "游戏窗口已最小化"
                return None
            packet = None
            if self.preferred == "card":
                packet = self._from_card(info)
            elif self.preferred == "wgc":
                packet = self._from_wgc(info)
            if packet is None and self.preferred != "card" and (
                    self.preferred == "screen" or self.fallback == "screen"):
                packet = self._from_screen(info)
            if packet is not None:
                self.latest = packet
                self.last_error = ""   # 双机断流恢复后别留着旧的“找不到窗口”
                self.backend_name = packet.backend
                if packet.frame_id != self._last_id:
                    self._last_id = packet.frame_id
                    self._fps_count += 1
                now = time.perf_counter()
                if now - self._fps_t0 >= 1.0:
                    self.fps = self._fps_count / (now - self._fps_t0)
                    self._fps_count, self._fps_t0 = 0, now
            return packet

    def stop(self) -> None:
        with self._lock:
            if self._wgc:
                self._wgc.stop()
                self._wgc = None
            if self._screen:
                self._screen.stop()
                self._screen = None
            if self.preferred == "card" and hasattr(self.windows, "stop"):
                self.windows.stop()
