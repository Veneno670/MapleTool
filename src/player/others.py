"""小地图红点（其他玩家）/橙点（队友）检测与屏幕排除区域（06A §8）。

只读像素：不改变黄点、Kalman 与平台吸附。运行在 ``Localizer.update``，结果写入 ``Pose.others``。
红橙点只能用来排除“那可能是别人”；**没检测到点位不能反证候选就是自己**。

依赖约束：只依赖 numpy/cv2 与 ``contract.py``；地图几何与脚底偏移由 ``Localizer`` 传入。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

from src.player.contract import ConfigReader, OtherDot, OtherRegion

MAX_TRACKS = 32       # 跨帧关联的轨迹上限；点位只是排除证据，不让它无限增长


def hsv_ranges(value, key: str) -> tuple:
    """解析 [[h_lo, s_lo, v_lo, h_hi, s_hi, v_hi], ...]；色相 h_lo > h_hi 表示跨 0 环绕，拆成两段。"""
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError(f'配置项 minimap.others.{key} 必须是非空的 HSV 区间列表')
    out = []
    for i, row in enumerate(value):
        if (not isinstance(row, (list, tuple)) or len(row) != 6
                or any(isinstance(v, bool) or not isinstance(v, int) for v in row)):
            raise ValueError(f'配置项 minimap.others.{key}[{i}] 必须是 6 个整数')
        h0, s0, v0, h1, s1, v1 = row
        if not (0 <= h0 <= 179 and 0 <= h1 <= 179):
            raise ValueError(f'配置项 minimap.others.{key}[{i}] 的色相必须在 0~179')
        if not all(0 <= v <= 255 for v in (s0, v0, s1, v1)):
            raise ValueError(f'配置项 minimap.others.{key}[{i}] 的饱和度/亮度必须在 0~255')
        if s0 > s1 or v0 > v1:
            raise ValueError(f'配置项 minimap.others.{key}[{i}] 的上下界颠倒')
        if h0 <= h1:
            out.append(((h0, s0, v0), (h1, s1, v1)))
        else:
            out.append(((h0, s0, v0), (179, s1, v1)))
            out.append(((0, s0, v0), (h1, s1, v1)))
    return tuple(out)


@dataclass(frozen=True)
class OthersParams:
    red: tuple
    orange: tuple
    min_pixels: int
    max_pixels: int
    min_side: int
    max_side: int
    min_fill: float
    self_overlap_px: float
    match_px: float
    confirm_frames: int
    max_missed: int

    @classmethod
    def from_cfg(cls, section) -> 'OthersParams':
        r = ConfigReader(section, 'minimap.others')
        params = cls(hsv_ranges(r.raw('red_hsv'), 'red_hsv'), hsv_ranges(r.raw('orange_hsv'), 'orange_hsv'),
                     r.integer('min_pixels', lo=1), r.integer('max_pixels', lo=1),
                     r.integer('min_side', lo=1), r.integer('max_side', lo=1),
                     r.number('min_fill', lo=0, hi=1), r.number('self_overlap_px', lo=0),
                     r.number('match_px', positive=True), r.integer('confirm_frames', lo=1),
                     r.integer('max_missed', lo=0))
        if params.min_pixels > params.max_pixels:
            raise ValueError('配置项 minimap.others.min_pixels 不能大于 max_pixels')
        if params.min_side > params.max_side:
            raise ValueError('配置项 minimap.others.min_side 不能大于 max_side')
        return params


@dataclass
class _Track:
    kind: str
    canvas: tuple[float, float]
    box: tuple[int, int]          # 最近一次连通域外接框尺寸 (w, h)
    confidence: float
    hits: int
    missed: int
    ambiguous: bool


class OtherDotDetector:
    def __init__(self, cfg, geometry, dot_feet_offset: float, canvas: np.ndarray, *, overlay_diff: float):
        self.p = OthersParams.from_cfg(cfg)
        self.geo = geometry
        self.feet_offset = float(dot_feet_offset)
        if not math.isfinite(self.feet_offset):
            raise ValueError('localization.dot_feet_offset 必须是有限数')
        self.canvas = canvas
        self.overlay_diff = float(overlay_diff)
        self._tracks: list[_Track] = []

    def reset(self):
        self._tracks = []

    def _static(self, offset, w, h):
        """可见区对应的静态底图；底图外（画布比框小、负偏移）的像素没有底图，记为 None 掩码。"""
        ox, oy = offset
        ch, cw = self.canvas.shape[:2]
        base = np.zeros((h, w, 3), np.uint8)
        has = np.zeros((h, w), bool)
        x0, y0 = max(0, -ox), max(0, -oy)
        x1, y1 = min(w, cw-ox), min(h, ch-oy)
        if x1 > x0 and y1 > y0:
            base[y0:y1, x0:x1] = self.canvas[oy+y0:oy+y1, ox+x0:ox+x1, :3]
            has[y0:y1, x0:x1] = True
        return base, has

    def detect(self, frame: np.ndarray, minimap):
        """单帧连通域：[(kind, local(x, y), (w, h), fill, pixels)]。"""
        x, y, w, h = minimap.inner_box
        crop = frame[y:y+h, x:x+w]
        if crop.shape[:2] != (h, w) or w <= 0 or h <= 0:
            return []
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        base, has = self._static(minimap.offset, w, h)
        overlay = np.abs(crop.astype(np.int16)-base.astype(np.int16)).max(axis=2) >= self.overlay_diff
        # 底图以外没有可比较的静态像素，只能靠颜色；地图自带的红橙装饰在底图里，会被差分去掉
        overlay |= ~has
        out = []
        for kind, ranges in (('other', self.p.red), ('party', self.p.orange)):
            mask = np.zeros((h, w), np.uint8)
            for lo, hi in ranges:
                mask |= cv2.inRange(hsv, np.array(lo, np.uint8), np.array(hi, np.uint8))
            mask &= overlay.astype(np.uint8)*255
            count, labels, stats, cents = cv2.connectedComponentsWithStats(mask, connectivity=8)
            for i in range(1, count):
                bx, by, bw, bh, area = stats[i]
                fill = area/float(bw*bh)
                if not (self.p.min_pixels <= area <= self.p.max_pixels
                        and self.p.min_side <= min(bw, bh) and max(bw, bh) <= self.p.max_side
                        and fill >= self.p.min_fill):
                    continue
                ys, xs = np.nonzero(labels == i)
                # 与黄点一致：坐标是像素下标的均值，canvas_to_world 再加半像素
                out.append((kind, (float(xs.mean()), float(ys.mean())), (int(bw), int(bh)), float(fill),
                            int(area)))
        return out

    def _gap(self, a, a_size, b, b_size) -> float:
        """两个点外接框之间的最小间隙（像素，可为负表示重叠）。"""
        gx = abs(a[0]-b[0])-(a_size[0]+b_size[0])/2
        gy = abs(a[1]-b[1])-(a_size[1]+b_size[1])/2
        return max(gx, gy)

    def update(self, frame: np.ndarray, minimap, t: float) -> tuple:
        if (not isinstance(frame, np.ndarray) or frame.ndim != 3 or minimap is None
                or not getattr(minimap, 'ok', False) or getattr(minimap, 'inner_box', None) is None
                or getattr(minimap, 'offset', None) is None):
            # 没有画面或小地图对齐信息：没有排他证据（不是“没有别人”）
            self.reset()
            return ()
        ox, oy = minimap.offset
        found = self.detect(frame, minimap)
        dots = []
        for kind, (lx, ly), size, fill, area in found:
            canvas = (lx+ox, ly+oy)
            ambiguous = False
            if minimap.dot_local is not None:
                # 黄点约 6×6；靠得太近时颜色可能互相渗透，位置与归属都不可靠
                ambiguous = self._gap((lx, ly), size, minimap.dot_local, (6, 6)) < self.p.self_overlap_px
            dots.append([kind, canvas, size, min(1., fill/.8), ambiguous])
        for i, a in enumerate(dots):
            for b in dots[i+1:]:
                if self._gap(a[1], a[2], b[1], b[2]) < self.p.self_overlap_px:
                    a[4] = b[4] = True
        self._associate(dots)
        out = []
        for track in self._tracks:
            confirmed = track.hits >= self.p.confirm_frames
            confidence = track.confidence*(.5 if track.missed else 1.)
            wx, wy = self.geo.canvas_to_world(*track.canvas)
            out.append(OtherDot(track.kind, track.canvas, (wx, wy+self.feet_offset),
                                round(confidence, 3), confirmed, track.ambiguous))
        return tuple(out)

    def _associate(self, dots):
        free = list(self._tracks)
        tracks = []
        for kind, canvas, size, confidence, ambiguous in dots:
            best = min((t for t in free if t.kind == kind and math.dist(t.canvas, canvas) <= self.p.match_px),
                       key=lambda t: math.dist(t.canvas, canvas), default=None)
            if best is None:
                tracks.append(_Track(kind, canvas, size, confidence, 1, 0, ambiguous))
            else:
                free.remove(best)
                tracks.append(_Track(kind, canvas, size, confidence, best.hits+1, 0, ambiguous))
        for t in free:
            # 漏检容忍：保留上次位置，置信减半；超过 max_missed 帧就丢弃
            if t.missed < self.p.max_missed:
                tracks.append(_Track(t.kind, t.canvas, t.box, t.confidence, t.hits, t.missed+1, t.ambiguous))
        self._tracks = tracks[:MAX_TRACKS]


def screen_regions(dots, camera, shift, error: float, margin: float, step, k: float) -> tuple:
    """把点位换算为屏幕脚底排除区域（06A §8.2）。镜头模型不可用时不生成区域。"""
    if camera is None or not camera.anchored or shift is None or not shift.ok or step is None:
        return ()
    quantum = max(step)/2/k
    out = []
    for dot in dots:
        x, y = camera.to_screen(dot.world_feet, shift)
        if not (math.isfinite(x) and math.isfinite(y)):
            continue
        out.append(OtherRegion(x, y, error+margin+quantum, dot.kind, dot.confirmed and not dot.ambiguous))
    return tuple(out)
