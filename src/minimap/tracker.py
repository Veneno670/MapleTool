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
    dot_min_shape: float = 0.5         # 与标准黄点形状的 IoU 低于此值不当作自身黄点（实测真黄点 ≥0.6）
    dot_ambiguous_margin: float = 0.15 # 另一候选形状分与最优相差不到此值即视为有歧义
    dot_max_jump: float = 12.0         # 两帧间黄点跳变超过此像素（且未连续确认）视为低置信
    dot_confirm_frames: int = 3        # 跳到新位置后连续这么多帧一致才恢复高置信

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
            dot_min_shape=float(c.get("dot_min_shape", .5)),
            dot_ambiguous_margin=float(c.get("dot_ambiguous_margin", .15)),
            dot_max_jump=float(c.get("dot_max_jump", 12)),
            dot_confirm_frames=int(c.get("dot_confirm_frames", 3)),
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
    dot_shape: float = 0.0          # 与标准 6×6 黄点形状的 IoU（设计01 §4.1(4) 掩膜模板）
    confidence: float = 0.0         # 黄点身份置信 0~1；下游（主视口身份核验）只在高置信时使用
    ambiguous: bool = False         # 存在形状相近的其他黄色候选，且无法由连续性区分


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
            self.opaque = (a[..., 0] >= 0.98).astype(np.uint8) * 255
        else:
            self.canvas = raw
            self.opaque = np.full(raw.shape[:2], 255, np.uint8)
        self.gray = cv2.cvtColor(self.canvas, cv2.COLOR_BGR2GRAY)
        self.p = params
        self.canvas_size = (self.canvas.shape[1], self.canvas.shape[0])
        self.box: Box | None = None
        self._last_offset: tuple[int, int] | None = None
        self._last_offset_t = 0.0
        self._last_dot: tuple[float, float] | None = None
        self._streak = 0                 # 黄点在连续帧里位置一致的次数（跳变后清零）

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
        if px > 0 or py > 0:
            # 窄条/扁平小地图（如第 2 军营 59×129 在 108×129 框内）两侧是游戏浅灰补边，
            # 直接整框匹配会被补边拉低到 ~0.40；改按真实不透明画布掩膜对齐。
            from src.minimap.vendor.minimap_canvas import match_opaque_viewport
            bg = self.p.background_bgr
            bg_gray = int(round(0.114 * bg[0] + 0.587 * bg[1] + 0.299 * bg[2]))
            p_gray = cv2.copyMakeBorder(self.gray, py, py, px, px, cv2.BORDER_CONSTANT, value=bg_gray)
            p_opaque = cv2.copyMakeBorder(self.opaque, py, py, px, px, cv2.BORDER_CONSTANT, value=0)
            matched = match_opaque_viewport(crop, p_gray, p_opaque)
            if matched is not None and matched[0] > score:
                score, (lx, ly) = matched
        return (lx - px, ly - py), float(score), img[ly:ly + h, lx:lx + w]

    def _window(self, offset: tuple[int, int], w: int, h: int) -> np.ndarray:
        img, px, py = self._padded(w, h)
        ox, oy = offset[0] + px, offset[1] + py
        return img[oy:oy + h, ox:ox + w]

    # 本客户端自身黄点固定为 6×6 圆角块（数据集 383 帧中 285 帧逐像素一致，其余只多出 1~2 个
    # 粘连像素）。用“与标准形的最佳重合度”做形状分，等价设计01 §4.1(4) 的掩膜模板匹配。
    DOT_SHAPE = np.array([[0, 0, 1, 1, 0, 0], [0, 1, 1, 1, 1, 0], [1, 1, 1, 1, 1, 1],
                          [1, 1, 1, 1, 1, 1], [0, 1, 1, 1, 1, 0], [0, 0, 1, 1, 0, 0]], bool)

    def _shape(self, comp: np.ndarray) -> float:
        """标准形在连通域内滑动，取最大 IoU；多出的粘连像素只按比例扣分，不会整块否决。"""
        ref = self.DOT_SHAPE
        rh, rw = ref.shape
        h, w = comp.shape
        pad = np.zeros((max(h, rh) + rh, max(w, rw) + rw), bool)
        pad[rh // 2:rh // 2 + h, rw // 2:rw // 2 + w] = comp
        best = 0.0
        total = int(comp.sum())
        for y in range(pad.shape[0] - rh + 1):
            for x in range(pad.shape[1] - rw + 1):
                inter = int(np.logical_and(pad[y:y + rh, x:x + rw], ref).sum())
                if inter:
                    best = max(best, inter / float(total + int(ref.sum()) - inter))
        return best

    # ---- 黄点 ----
    def find_dot(self, crop: np.ndarray, background: np.ndarray | None):
        """返回 [(排序分, 质心, 面积, 形状分)]，按排序分降序。

        形状分决定“像不像自身黄点”；位置连续性只在形状相近的候选之间打破平局，
        避免旧版“越靠近上一帧越优先”把跟踪粘在一个形状不对的黄色标记上。"""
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
            comp = lab[y:y + h, x:x + w] == k
            ys, xs = np.nonzero(comp)
            c = (float(xs.mean() + x), float(ys.mean() + y))
            shape = self._shape(comp)
            rank = shape
            if self._last_dot is not None:
                # 每像素扣 0.005：12px 的跳变只扣 0.06，小于歧义门限，不足以让形状差的候选胜出。
                rank -= 0.005 * float(np.hypot(c[0] - self._last_dot[0], c[1] - self._last_dot[1]))
            cands.append((rank, c, int(area), shape))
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
        good = [c for c in cands if c[3] >= self.p.dot_min_shape]
        if not good:
            self._streak = 0
            reason = "未找到自身黄点" if not cands else f"黄色标记形状不符（最高形状分 {max(c[3] for c in cands):.2f}）"
            return MinimapResult(False, reason, inner_box=box, offset=offset,
                                 match_score=score, offset_from_hold=held, timestamp=now,
                                 candidates=[c[1] for c in cands])
        _, (lx, ly), area, shape = good[0]
        previous = self._last_dot
        jump = None if previous is None else float(np.hypot(lx - previous[0], ly - previous[1]))
        self._streak = self._streak + 1 if jump is not None and jump <= self.p.dot_max_jump else 1
        self._last_dot = (lx, ly)
        rivals = [c for c in good[1:] if c[3] >= shape - self.p.dot_ambiguous_margin]
        # 歧义：有形状相近的对手，且当前选择还没有连续帧的位置一致性支撑。
        ambiguous = bool(rivals) and self._streak < self.p.dot_confirm_frames
        confidence = shape * min(1.0, self._streak / self.p.dot_confirm_frames) * (0.5 if ambiguous else 1.0)
        return MinimapResult(True, "", box, offset, score, held, (lx, ly),
                             (offset[0] + lx, offset[1] + ly), area, now,
                             [c[1] for c in cands if c is not good[0]], shape,
                             round(confidence, 3), ambiguous)
