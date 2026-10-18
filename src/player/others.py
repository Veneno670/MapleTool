"""小地图红/橙点位检测：把其他玩家（红）与队友（橙）换算成世界坐标，供人物识别排除候选。

本模块只读像素：不改变黄点识别、Kalman 滤波与平台吸附。运行位置在 ``Localizer.update``，
结果写入 ``Pose.others``；检测不到点位**不是**“屏幕上那个人就是自己”的证据（06A §8.3）。
依赖约束：只依赖 numpy/cv2 与 ``contract.py``，地图几何与脚底偏移由 ``Localizer`` 以参数传入。
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from src.player.contract import OtherDot

# 归一化为 (h_lo, s_lo, v_lo, h_hi, s_hi, v_hi) 的整数区间列表
HsvRange = tuple[int, int, int, int, int, int]

# 跨帧关联的 tracks 上限：点位再多也只是排除证据，不能让它无限增长。
MAX_TRACKS = 16


def _hsv_ranges(value, label: str) -> tuple[HsvRange, ...]:
    """解析 HSV 六元组列表；色相环绕（h_lo > h_hi）拆成两段，非法值抛中文 ValueError。"""
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise ValueError(f'{label} 必须是 HSV 六元组列表')
    ranges: list[HsvRange] = []
    for index, row in enumerate(value):
        try:
            values = tuple(int(v) for v in row)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f'{label}[{index}] 必须是六个整数') from None
        if len(values) != 6:
            raise ValueError(f'{label}[{index}] 必须是 [h_lo, s_lo, v_lo, h_hi, s_hi, v_hi]')
        h_lo, s_lo, v_lo, h_hi, s_hi, v_hi = values
        if not (0 <= h_lo <= 179 and 0 <= h_hi <= 179):
            raise ValueError(f'{label}[{index}] 的色相必须在 0~179（OpenCV 量纲）')
        if any(not 0 <= v <= 255 for v in (s_lo, v_lo, s_hi, v_hi)):
            raise ValueError(f'{label}[{index}] 的饱和度/亮度必须在 0~255')
        if s_lo > s_hi or v_lo > v_hi:
            raise ValueError(f'{label}[{index}] 的上下界颠倒了')
        if h_lo <= h_hi:
            ranges.append((h_lo, s_lo, v_lo, h_hi, s_hi, v_hi))
        else:
            # 色相环绕：红色跨过 0，必须拆成两段，否则 inRange 会漏掉一半
            ranges.append((h_lo, s_lo, v_lo, 179, s_hi, v_hi))
            ranges.append((0, s_lo, v_lo, h_hi, s_hi, v_hi))
    return tuple(ranges)


def _number(seg: dict, key: str, *, lo: float | None = None, hi: float | None = None) -> float:
    if key not in seg:
        raise ValueError(f'缺少配置项 minimap.others.{key}')
    try:
        value = float(seg[key])
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f'配置项 minimap.others.{key} 必须是实数') from None
    if not np.isfinite(value):
        raise ValueError(f'配置项 minimap.others.{key} 必须是有限数')
    if lo is not None and value < lo:
        raise ValueError(f'配置项 minimap.others.{key} 不能小于 {lo}')
    if hi is not None and value > hi:
        raise ValueError(f'配置项 minimap.others.{key} 不能大于 {hi}')
    return value


def _integer(seg: dict, key: str, *, lo: int | None = None) -> int:
    value = _number(seg, key, lo=lo)
    if value != int(value):
        raise ValueError(f'配置项 minimap.others.{key} 必须是整数')
    return int(value)


@dataclass(frozen=True)
class OthersParams:
    """``minimap.others`` 段的解析结果；构造时一次性校验，非法值立即抛错。"""

    red_hsv: tuple = ()
    orange_hsv: tuple = ()
    min_pixels: int = 6
    max_pixels: int = 30
    min_side: int = 2
    max_side: int = 8
    min_fill: float = 0.35
    self_overlap_px: float = 3.0
    match_px: float = 8.0
    confirm_frames: int = 2
    max_missed: int = 1

    @classmethod
    def from_cfg(cls, seg: dict | None) -> 'OthersParams':
        seg = dict(seg or {})
        red = _hsv_ranges(seg.get('red_hsv'), 'minimap.others.red_hsv')
        orange = _hsv_ranges(seg.get('orange_hsv'), 'minimap.others.orange_hsv')
        min_pixels = _integer(seg, 'min_pixels', lo=1)
        max_pixels = _integer(seg, 'max_pixels', lo=1)
        min_side = _integer(seg, 'min_side', lo=1)
        max_side = _integer(seg, 'max_side', lo=1)
        if min_pixels > max_pixels:
            raise ValueError('配置项 minimap.others.min_pixels 不能大于 max_pixels')
        if min_side > max_side:
            raise ValueError('配置项 minimap.others.min_side 不能大于 max_side')
        return cls(red_hsv=red, orange_hsv=orange, min_pixels=min_pixels, max_pixels=max_pixels,
                   min_side=min_side, max_side=max_side,
                   min_fill=_number(seg, 'min_fill', lo=0., hi=1.),
                   self_overlap_px=_number(seg, 'self_overlap_px', lo=0.),
                   match_px=_number(seg, 'match_px', lo=0.),
                   confirm_frames=_integer(seg, 'confirm_frames', lo=1),
                   max_missed=_integer(seg, 'max_missed', lo=0))

    def brief(self) -> dict:
        return {'red_ranges': len(self.red_hsv), 'orange_ranges': len(self.orange_hsv),
                'confirm_frames': self.confirm_frames, 'max_missed': self.max_missed}


def _distance(first, second) -> float:
    return float(np.hypot(first[0] - second[0], first[1] - second[1]))


class OtherDotDetector:
    """红/橙点位检测器；由 ``Localizer`` 持有，每帧在黄点成功后调用一次。

    ``geometry`` 需提供 ``canvas_to_world(cx, cy)``；``canvas`` 是地图 ``minimap.png`` 解码后的
    静态底图，用于把地图自带的红橙装饰差分掉；``overlay_diff`` 与黄点共用 ``minimap.overlay_diff``，
    必须由调用方传入（不在这里另设默认值，避免出现第二份阈值）。
    """

    def __init__(self, cfg: dict | None, geometry, dot_feet_offset: float,
                 canvas: np.ndarray | None = None, *, overlay_diff: float):
        self.params = OthersParams.from_cfg(cfg)
        self.geometry = geometry
        self.dot_feet_offset = float(dot_feet_offset)
        self.canvas = canvas
        self.overlay_diff = float(overlay_diff)
        if not np.isfinite(self.overlay_diff) or self.overlay_diff < 0:
            raise ValueError('配置项 minimap.overlay_diff 必须是非负有限数')
        # 跨帧关联状态：canvas 坐标、种类、连续命中、漏检帧数、是否已确认
        self._tracked: list[dict] = []

    def reset(self) -> None:
        self._tracked.clear()

    def world_feet(self, canvas_point) -> tuple[float, float]:
        """canvas 坐标 → 脚底世界坐标（点位与黄点共用 ``dot_feet_offset`` 语义）。"""
        x, y = self.geometry.canvas_to_world(float(canvas_point[0]), float(canvas_point[1]))
        return (x, y + self.dot_feet_offset)

    # ---- 像素检测 ----
    def _static_diff(self, crop: np.ndarray, offset) -> np.ndarray | None:
        """与静态底图对齐窗口的差值；画布外区域按“与底图不同”处理（不是地图装饰）。"""
        if self.canvas is None or offset is None:
            return None
        height, width = crop.shape[:2]
        ox, oy = int(offset[0]), int(offset[1])
        diff = np.full((height, width), 255, np.uint8)
        canvas_h, canvas_w = self.canvas.shape[:2]
        x0, y0 = max(0, ox), max(0, oy)
        x1, y1 = min(canvas_w, ox + width), min(canvas_h, oy + height)
        if x1 <= x0 or y1 <= y0:
            return diff
        base = self.canvas[y0:y1, x0:x1]
        sub = crop[y0 - oy:y1 - oy, x0 - ox:x1 - ox]
        if base.shape != sub.shape:
            return diff
        diff[y0 - oy:y1 - oy, x0 - ox:x1 - ox] = np.abs(
            sub.astype(np.int16) - base.astype(np.int16)).max(axis=2)
        return diff

    def detect(self, frame: np.ndarray, minimap, now: float) -> list[dict]:
        """取一帧的原始点位（canvas 坐标），不做跨帧确认。"""
        del now
        if frame is None or minimap is None or not getattr(minimap, 'ok', False):
            return []
        box = getattr(minimap, 'inner_box', None)
        offset = getattr(minimap, 'offset', None)
        dot_local = getattr(minimap, 'dot_local', None)
        if box is None:
            return []
        x, y, width, height = (int(v) for v in box)
        if x < 0 or y < 0 or width <= 1 or height <= 1:
            return []
        crop = frame[y:y + height, x:x + width]
        if crop.shape[:2] != (height, width) or crop.size == 0:
            return []
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        diff = self._static_diff(crop, offset)
        offset_x, offset_y = (int(offset[0]), int(offset[1])) if offset else (0, 0)
        points: list[dict] = []
        for kind, ranges in (('other', self.params.red_hsv), ('party', self.params.orange_hsv)):
            if not ranges:
                continue
            mask = np.zeros(hsv.shape[:2], np.uint8)
            for row in ranges:
                mask |= cv2.inRange(hsv, np.array(row[:3], np.uint8), np.array(row[3:], np.uint8))
            if diff is not None:
                mask[diff < self.overlay_diff] = 0
            count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
            for index in range(1, count):
                px, py, pw, ph, area = (int(v) for v in stats[index])
                if not self.params.min_pixels <= area <= self.params.max_pixels:
                    continue
                if not (self.params.min_side <= pw <= self.params.max_side
                        and self.params.min_side <= ph <= self.params.max_side):
                    continue
                if area / float(max(1, pw * ph)) < self.params.min_fill:
                    continue
                ys, xs = np.nonzero(labels[py:py + ph, px:px + pw] == index)
                local = (float(xs.mean() + px), float(ys.mean() + py))
                points.append({'kind': kind, 'local': local,
                               'canvas': (local[0] + offset_x, local[1] + offset_y),
                               'area': area, 'ambiguous': False})
        # 与自身黄点重合 / 两点互相粘连：都标记歧义，不作为硬排除证据
        if dot_local is not None:
            for point in points:
                if _distance(point['local'], dot_local) < self.params.self_overlap_px:
                    point['ambiguous'] = True
        for i, first in enumerate(points):
            for second in points[i + 1:]:
                if _distance(first['local'], second['local']) < self.params.self_overlap_px:
                    first['ambiguous'] = second['ambiguous'] = True
        return points

    # ---- 跨帧确认 ----
    def track(self, points: list[dict], now: float) -> tuple[OtherDot, ...]:
        """按 canvas 距离关联上一帧；连续 ``confirm_frames`` 帧出现才确认。"""
        del now
        params = self.params
        matched = [False] * len(self._tracked)
        for point in points:
            best, best_distance = None, params.match_px
            for index, track in enumerate(self._tracked):
                if matched[index] or track['kind'] != point['kind']:
                    continue
                current = _distance(track['canvas'], point['canvas'])
                if current <= best_distance:
                    best, best_distance = index, current
            if best is None:
                if len(self._tracked) < MAX_TRACKS:
                    self._tracked.append({'kind': point['kind'], 'canvas': point['canvas'],
                                          'hits': 1, 'missed': 0, 'confirmed': False,
                                          'ambiguous': point['ambiguous']})
                    matched.append(True)      # 本帧新点已消费，不能算漏检
                continue
            matched[best] = True
            track = self._tracked[best]
            track['canvas'], track['hits'] = point['canvas'], track['hits'] + 1
            track['missed'], track['ambiguous'] = 0, point['ambiguous']
            track['confirmed'] = track['confirmed'] or track['hits'] >= params.confirm_frames
        for index, track in enumerate(self._tracked):
            if not matched[index]:
                track['missed'] += 1
        # 漏检超过容忍帧数才丢弃
        self._tracked = [track for track in self._tracked
                         if track['missed'] <= params.max_missed]
        dots = []
        for track in self._tracked:
            if not track['confirmed']:
                continue
            confidence = min(1., track['hits'] / float(params.confirm_frames))
            if track['ambiguous']:
                confidence *= .5
            dots.append(OtherDot(track['kind'], track['canvas'],
                                 self.world_feet(track['canvas']), confidence,
                                 bool(track['confirmed']), bool(track['ambiguous'])))
        return tuple(dots)

    def update(self, frame: np.ndarray, minimap, now: float) -> tuple[OtherDot, ...]:
        """检测并确认本帧红/橙点位；黄点失败时调用方传 ``ok=False``，这里返回空元组。"""
        return self.track(self.detect(frame, minimap, now), now)
