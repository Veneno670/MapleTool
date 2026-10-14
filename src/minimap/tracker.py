"""小地图定位：画布框检测 → 与完整 canvas 对齐（卷轴逆解）→ 自身黄点 → canvas 坐标。

本客户端（盛趣 Unity 怀旧服）实测：
- 画布四周是纯白边框线（≥250），位于左上角面板「小地图」标题栏、地图名栏之下；
- 屏幕画布与 Bundle 导出的 miniMap canvas 为 1:1；canvas 透明处游戏画深灰底（≈60）；
- 地图原画里有黄色涂鸦等：黄点 = 屏幕黄色 ∩ 与对齐后 canvas 颜色明显不同的像素（F2/F12）。
  不能直接剔除 canvas 的黄色区域，否则黄点压在黄色涂鸦上时会被整个抹掉。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

Box = tuple[int, int, int, int]


@dataclass(frozen=True)
class MinimapParams:
    search_w: int
    search_h: int
    white_min: int
    min_canvas: int
    match_threshold: float
    offset_hold_s: float
    dot_hsv_lo: tuple[int, int, int]
    dot_hsv_hi: tuple[int, int, int]
    dot_area: tuple[int, int]
    dot_max_side: int
    background_bgr: tuple[int, int, int]
    overlay_diff: int

    @classmethod
    def from_cfg(cls, c: dict) -> MinimapParams:
        return cls(
            search_w=int(c["search_w"]), search_h=int(c["search_h"]), white_min=int(c["white_min"]),
            min_canvas=int(c["min_canvas"]), match_threshold=float(c["match_threshold"]),
            offset_hold_s=float(c["offset_hold_s"]),
            dot_hsv_lo=tuple(c["dot_hsv_lo"]), dot_hsv_hi=tuple(c["dot_hsv_hi"]),
            dot_area=tuple(c["dot_area"]), dot_max_side=int(c["dot_max_side"]),
            background_bgr=tuple(c["background_bgr"]),
            overlay_diff=int(c["overlay_diff"]),
        )


@dataclass(frozen=True)
class MinimapResult:
    ok: bool
    reason: str = ""
    inner_box: Box | None = None          # 屏幕上画布可见区 (x, y, w, h)
    offset: tuple[int, int] | None = None  # 可见区左上角在完整 canvas 中的位置（可为负：画布小于框）
    match_score: float = 0.0
    offset_from_hold: bool = False        # True：本帧匹配失败，沿用上次可信偏移
    dot_local: tuple[float, float] | None = None   # 黄点在可见区内的亚像素坐标
    dot_canvas: tuple[float, float] | None = None  # 黄点在完整 canvas 中的坐标
    dot_area: int = 0
    timestamp: float = 0.0
    candidates: list = field(default_factory=list)


def find_canvas_boxes(frame: np.ndarray, p: MinimapParams) -> list[Box]:
    """在左上角搜索「四边为纯白线、内部非全白」的矩形，返回所有候选（内框）。"""
    roi = frame[: p.search_h, : p.search_w]
    white = np.all(roi >= p.white_min, axis=2)
    h, w = white.shape
    # 候选横线：该行存在长度 ≥ min_canvas 的白色连续段
    rows = []
    for y in range(h):
        line = white[y].astype(np.int8)
        if line.sum() < p.min_canvas:
            continue
        d = np.diff(np.concatenate(([0], line, [0])))
        starts, ends = np.flatnonzero(d == 1), np.flatnonzero(d == -1)
        runs = [(s, e) for s, e in zip(starts, ends) if e - s >= p.min_canvas]
        if runs:
            rows.append((y, runs))
    boxes = []
    for i, (y1, runs1) in enumerate(rows):
        for y2, runs2 in rows[i + 1:]:
            if y2 - y1 - 1 < p.min_canvas // 3:
                continue
            band = white[y1 + 1:y2]
            full = band.all(axis=0)            # 整列白 = 竖边框候选
            if full.all() or band.mean() > 0.9:
                continue
            for s1, e1 in runs1:
                for s2, e2 in runs2:
                    lo, hi = max(s1, s2), min(e1, e2)
                    if hi - lo < p.min_canvas:
                        continue
                    cols = np.flatnonzero(full[lo:hi]) + lo
                    if len(cols) < 2:
                        continue
                    # 左边框 = 左侧连续白列的最右一列；右边框 = 右侧连续白列的最左一列
                    left = cols[0]
                    while left + 1 in set(cols):
                        left += 1
                    right = cols[-1]
                    while right - 1 in set(cols):
                        right -= 1
                    if right - left - 1 < p.min_canvas:
                        continue
                    box = (int(left + 1), int(y1 + 1), int(right - left - 1), int(y2 - y1 - 1))
                    if box not in boxes:
                        boxes.append(box)
            break   # 与 y1 配对的第一条可行下边框即可（更远的会把多个区块并在一起）
    return boxes


class MinimapTracker:
    def __init__(self, canvas_path: Path, params: MinimapParams):
        raw = cv2.imdecode(np.fromfile(str(canvas_path), np.uint8), cv2.IMREAD_UNCHANGED)
        if raw.shape[2] == 4:
            a = raw[..., 3:4].astype(np.float32) / 255.0
            bg = np.array(params.background_bgr, np.float32)
            self.canvas = (raw[..., :3] * a + bg * (1 - a)).astype(np.uint8)
        else:
            self.canvas = raw
        self.p = params
        self.canvas_size = (self.canvas.shape[1], self.canvas.shape[0])
        self.box: Box | None = None
        self._last_offset: tuple[int, int] | None = None
        self._last_offset_t = 0.0
        self._last_dot: tuple[float, float] | None = None

    # ---- 对齐 ----
    def _padded(self, w: int, h: int) -> tuple[np.ndarray, int, int]:
        cw, ch = self.canvas_size
        px, py = max(0, w - cw), max(0, h - ch)
        img = cv2.copyMakeBorder(self.canvas, py, py, px, px, cv2.BORDER_CONSTANT,
                                 value=self.p.background_bgr)
        return img, px, py

    def align(self, crop: np.ndarray) -> tuple[tuple[int, int], float, np.ndarray]:
        """返回 (偏移, 分数, 与 crop 同尺寸的对齐 canvas 窗口)。"""
        h, w = crop.shape[:2]
        img, px, py = self._padded(w, h)
        res = cv2.matchTemplate(img, crop, cv2.TM_CCOEFF_NORMED)
        _, score, _, (lx, ly) = cv2.minMaxLoc(res)
        return (lx - px, ly - py), float(score), img[ly:ly + h, lx:lx + w]

    def _window(self, offset: tuple[int, int], w: int, h: int) -> np.ndarray:
        img, px, py = self._padded(w, h)
        ox, oy = offset[0] + px, offset[1] + py
        return img[oy:oy + h, ox:ox + w]

    # ---- 黄点 ----
    def find_dot(self, crop: np.ndarray, background: np.ndarray | None):
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, self.p.dot_hsv_lo, self.p.dot_hsv_hi)
        if background is not None and background.shape == crop.shape:
            diff = cv2.absdiff(crop, background).max(axis=2)
            mask[diff < self.p.overlay_diff] = 0   # 与原画一致的像素不是叠加标记
        n, lab, st, cen = cv2.connectedComponentsWithStats(mask)
        lo, hi = self.p.dot_area
        cands = []
        for k in range(1, n):
            x, y, w, h, area = st[k]
            if not (lo <= area <= hi) or max(w, h) > self.p.dot_max_side:
                continue
            ys, xs = np.nonzero(lab == k)
            c = (float(xs.mean()), float(ys.mean()))
            # 评分：面积接近典型值、接近上一帧位置
            score = -abs(area - (lo + hi) / 2) / hi
            if self._last_dot is not None:
                score -= 0.02 * np.hypot(c[0] - self._last_dot[0], c[1] - self._last_dot[1])
            cands.append((score, c, int(area)))
        cands.sort(reverse=True)
        return cands

    def update(self, frame: np.ndarray, now: float | None = None) -> MinimapResult:
        now = time.perf_counter() if now is None else now
        boxes = [self.box] if self.box else []
        result = self._try(frame, boxes, now) if boxes else None
        if result is None or not result.ok:
            boxes = find_canvas_boxes(frame, self.p)
            result = self._try(frame, boxes, now)
        return result

    def _try(self, frame: np.ndarray, boxes: list[Box], now: float) -> MinimapResult:
        best = None
        for box in boxes:
            x, y, w, h = box
            crop = frame[y:y + h, x:x + w]
            if crop.shape[:2] != (h, w) or w < 8 or h < 8:
                continue
            offset, score, bg = self.align(crop)
            if best is None or score > best[1]:
                best = (box, score, offset, bg, crop)
        if best is None:
            return MinimapResult(False, "未找到小地图画布", timestamp=now)
        box, score, offset, bg, crop = best
        held = False
        if score < self.p.match_threshold:
            if self._last_offset and self.box == box and now - self._last_offset_t <= self.p.offset_hold_s:
                offset, held = self._last_offset, True
                bg = self._window(offset, box[2], box[3])
            else:
                return MinimapResult(False, f"canvas 对齐分数过低 {score:.2f}", inner_box=box,
                                     match_score=score, timestamp=now)
        else:
            self.box = box
            self._last_offset, self._last_offset_t = offset, now
        dot_started=time.perf_counter()
        cands = self.find_dot(crop, bg)
        timings=getattr(self,'timings',None)
        if timings is not None: timings.add('minimap_dot',(time.perf_counter()-dot_started)*1000)
        if not cands:
            return MinimapResult(False, "未找到自身黄点", inner_box=box, offset=offset,
                                 match_score=score, offset_from_hold=held, timestamp=now)
        _, (lx, ly), area = cands[0]
        self._last_dot = (lx, ly)
        return MinimapResult(True, "", box, offset, score, held, (lx, ly),
                             (offset[0] + lx, offset[1] + ly), area, now,
                             [c[1] for c in cands[1:]])
