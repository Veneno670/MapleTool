"""在采集画面里找游戏光标（11-26，双机相对鼠标用）。

双机时 PC1 读不到 PC2 的光标，只靠「上一次发出的位置」记账。改成相对坐标鼠标后，记账一旦偏了
（有人动过 PC2 鼠标、Windows 加速没关）就会一直偏下去，所以在采集画面里核对。

两种样子（data/templates/cursor，取自 11-26 17:51 那局测谎录像，当时 ESP32 绝对坐标把光标放在客户区
(782, 415)，hotspot 就是这个点在模板里的位置）：
- glove：平时的手套光标；
- crosshair：测谎小游戏里的绿色准星（用户 11-26 提醒），画在光标点右下约 30px，hotspot 在模板外。
匹配用带掩码的平方差（只比光标本身的像素，不管背景），按每个像素的均方根误差判定。
光标停在 NPC 等可点的东西上会变样子，那时找不到，跳过即可。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from src.common.config import ROOT

TEMPLATE_DIR = ROOT / "data" / "templates" / "cursor"
KINDS = ("glove", "crosshair")


@dataclass(frozen=True)
class CursorHit:
    x: int
    y: int
    rms: float
    kind: str


class _Template:
    def __init__(self, directory: Path, kind: str, hotspot):
        image = cv2.imread(str(directory / f"{kind}.png"), cv2.IMREAD_COLOR)
        mask = cv2.imread(str(directory / f"{kind}_mask.png"), cv2.IMREAD_GRAYSCALE)
        if image is None or mask is None:
            raise ValueError(f"光标模板缺失：{directory / kind}")
        self.image, self.mask = image, cv2.merge([mask, mask, mask])
        self.pixels = int((mask > 0).sum()) * 3
        self.hotspot = (int(hotspot[0]), int(hotspot[1]))


class CursorFinder:
    def __init__(self, directory: Path = TEMPLATE_DIR, max_rms: float = 28.0):
        meta = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
        self.templates = {k: _Template(directory, k, meta[k]["hotspot"]) for k in KINDS}
        self.max_rms = float(max_rms)

    def find(self, frame: np.ndarray, near: tuple[float, float] | None = None, radius: int = 48,
             kinds: tuple[str, ...] = KINDS) -> CursorHit | None:
        """光标在 frame 里的位置（光标点，不是图案中心）；near 给出时只在它周围 radius 内找，否则整幅找。"""
        if frame is None or frame.ndim != 3:
            return None
        best = None
        for kind in kinds:
            hit = self._find_one(frame, self.templates[kind], near, radius, kind)
            if hit is not None and (best is None or hit.rms < best.rms):
                best = hit
        return best

    def _find_one(self, frame, t: _Template, near, radius, kind) -> CursorHit | None:
        th, tw = t.image.shape[:2]
        hx, hy = t.hotspot
        H, W = frame.shape[:2]
        if near is None:
            x0, y0, x1, y1 = 0, 0, W, H
        else:
            cx, cy = int(round(near[0])), int(round(near[1]))
            x0, y0 = max(0, cx - hx - radius), max(0, cy - hy - radius)
            x1, y1 = min(W, cx - hx + radius + tw), min(H, cy - hy + radius + th)
        if x1 - x0 < tw or y1 - y0 < th:
            return None
        region = np.ascontiguousarray(frame[y0:y1, x0:x1])
        res = cv2.matchTemplate(region, t.image, cv2.TM_SQDIFF, mask=t.mask)
        low, _high, loc, _ = cv2.minMaxLoc(res)
        rms = float(np.sqrt(max(0.0, low) / t.pixels))
        if rms > self.max_rms:
            return None
        return CursorHit(x0 + loc[0] + hx, y0 + loc[1] + hy, round(rms, 1), kind)
