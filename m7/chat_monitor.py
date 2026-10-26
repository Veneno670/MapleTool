"""Local white-text chat OCR and append-only daily records."""
from datetime import datetime, timezone, timedelta
import json
import numpy as np


def white_text_image(bgr, brightness=150, tolerance=35):
    rgb = bgr[:, :, :3].astype(np.int16)
    mask = (rgb.min(axis=2) >= brightness) & (np.ptp(rgb, axis=2) <= tolerance)
    # Broad connected white plaques are UI badges, not individual glyphs.
    import cv2
    _, components, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8))
    for index, (x, y, width, height, area) in enumerate(stats[1:], 1):
        if width >= 24 and height >= 8 and width >= height * 1.8 and area >= 70:
            mask[components == index] = False
    return np.where(mask, 0, 255).astype(np.uint8)


def new_lines(previous, current):
    for size in range(min(len(previous), len(current)), 0, -1):
        if previous[-size:] == current[:size]:
            return current[size:]
    return list(current)


def append_records(directory, lines, timestamp=None):
    timestamp = timestamp or datetime.now(timezone(timedelta(hours=8))).isoformat(timespec='seconds')
    rows = [dict(time=timestamp, text=line) for line in lines]
    if rows:
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / (timestamp[:10] + '.jsonl')).open('a', encoding='utf-8') as stream:
            for row in rows:
                stream.write(json.dumps(row, ensure_ascii=False) + '\n')
    return rows

class GameChatCapture:
    """Pinned game handle with WGC frames in client-relative pixels."""
    TITLE = '冒险岛怀旧服'

    def __init__(self, hwnd=None, size=None):
        from src.window.window_manager import WindowManager
        from src.capture.capture import CaptureManager
        cfg = {'window': {'title': self.TITLE, 'match': 'exact', 'client_size': [0, 0]},
               'capture': {'backend': 'wgc', 'fallback': 'screen'}}
        self.windows = WindowManager(cfg)
        self.windows.hwnd = hwnd
        info = self.windows.info()
        if info is None or (hwnd is not None and info.hwnd != hwnd):
            raise ValueError('未找到锁定的冒险岛怀旧服窗口，请打开游戏后重新选择区域')
        if info.minimized:
            raise ValueError('游戏窗口已最小化，请还原后重试')
        self.hwnd = info.hwnd
        self.size = size or info.client_size
        self.capture = CaptureManager(cfg, self.windows)

    def frame(self):
        info = self.windows.info()
        if info is None or info.hwnd != self.hwnd:
            raise ValueError('锁定的游戏窗口已关闭，请重新选择区域')
        if info.minimized:
            raise ValueError('游戏窗口已最小化，请还原后重新开始监控')
        if info.client_size != self.size:
            raise ValueError('游戏窗口尺寸已改变，请重新选择区域')
        packet = self.capture.get_frame()
        if self.capture.last_error.startswith('WGC 启动失败'):
            self.capture.preferred = 'screen'
        return None if packet is None else packet.image

    def stop(self):
        self.capture.stop()
