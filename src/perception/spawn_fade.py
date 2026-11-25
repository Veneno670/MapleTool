"""淡入期识别：怪物刷新时由透明淡入，主检测器的严格颜色核验要等它变实才认得出（约晚 0.4 秒）。

淡入时画面 ≈ a·怪物 + (1−a)·背景。背景较均匀时，这只是对怪物明暗做了线性缩放加平移，
灰度归一化相关（带透明掩码的 TM_CCOEFF_NORMED，减均值、除方差）对此不敏感——不需要记背景。

每个识别帧，对刷新点附近一块（含起跳高度）缩小一半做匹配：
- 只扫空着的刷新点（附近没有活怪、主检测器本帧也没认出东西）；
- 学到刷新节拍后，只在预计刷新前后的窗口内扫（P18 约 7.04 秒一轮），控制耗时；
- 同一刷新点连续 ``confirm`` 帧达到门槛、位置一致才算认出，交给跟踪器；之后由主检测器接手。
11-10 离线验证（99 段 P18 实机刷新）：门槛 0.6 时 84/99 段比主检测器早、中位约 400ms，空画面误认约 1%。
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import time

import cv2
import numpy as np

from src.perception.mobs import MobDetection

DEFAULTS = {
    'threshold': 0.6,          # 归一化相关最高分门槛
    'confirm': 2,              # 连续几帧达标才算认出
    'scale': 0.5,              # 匹配时画面与模板缩小的比例
    'half_width': 70,          # 刷新点左右各扫多宽（px，原尺寸）
    'above': 150,              # 刷新点（落脚高度）往上扫多高：含刷新后起跳
    'below': 40,
    'actions': ['stand', 'move', 'jump'],
    'period_s': 7.043,         # 刷新节拍初值；运行中按主检测器认出新怪的时刻校准相位
    'window_before_s': 1.0,    # 预计“主检测器认出”时刻之前多久开始扫
    'window_after_s': 0.4,
    'min_phase_samples': 5,    # 相位样本少于此数时不限窗口
    'max_points': 4,           # 每帧最多扫几个刷新点
    'keep_s': 1.0,             # 本模块认出后这么久内，压在那里的那条轨迹算“自己的”，继续检测直到主检测器接手
}


def spawn_points(map_doc) -> list[tuple[float, float, str]]:
    """地图 life 里的怪物刷新点：(x, 落脚高度 cy, 怪物 ID)。"""
    points = []
    for life in (map_doc or {}).get('life', []):
        if life.get('type') != 'm':
            continue
        try:
            points.append((float(life['x']), float(life.get('cy', life.get('y'))), str(life['id']).zfill(7)))
        except (KeyError, TypeError, ValueError):
            continue
    return points


@dataclass(frozen=True)
class _Template:
    mob_id: str
    action: str
    gray: np.ndarray        # 缩小后的灰度
    mask: np.ndarray
    size: tuple             # 原尺寸 (w, h)
    origin: tuple           # 原尺寸下脚底在图内的位置（已按朝向翻转）


@dataclass
class _Point:
    world: tuple
    mob_id: str
    run: int = 0
    last_loc: tuple | None = None
    last_hit: float = -1e9
    last_box: tuple | None = None


@dataclass
class _Clock:
    """刷新节拍：用主检测器认出新怪的时刻（圆周平均）估计相位。"""
    period: float
    samples: deque = field(default_factory=lambda: deque(maxlen=40))

    def add(self, ts):
        self.samples.append(ts)

    def phase(self):
        if not self.samples:
            return None
        angles = [2*math.pi*(t % self.period)/self.period for t in self.samples]
        return (math.atan2(sum(math.sin(a) for a in angles), sum(math.cos(a) for a in angles)) % (2*math.pi)) \
            / (2*math.pi) * self.period

    def due(self, ts, before, after, min_samples):
        """现在是否在预计刷新窗口内；样本不足时总是 True。"""
        if len(self.samples) < min_samples:
            return True
        offset = (ts - self.phase()) % self.period          # 距上一次预计“认出”时刻
        return offset <= after or offset >= self.period - before


def load_templates(template_root, mob_id, actions, scale):
    directory = Path(template_root)/mob_id
    meta = json.loads((directory/'meta.json').read_text(encoding='utf-8'))
    result, seen = [], set()
    for record in meta.get('frames', []):
        if not str(record.get('action', '')).startswith(tuple(actions)):
            continue
        rgba = cv2.imread(str(directory/record['file']), cv2.IMREAD_UNCHANGED)
        if rgba is None or rgba.ndim != 3 or rgba.shape[2] != 4 or rgba.tobytes() in seen:
            continue
        seen.add(rgba.tobytes())
        ox, oy = (float(v) for v in record['origin'])
        for flip in (False, True):
            pixels = np.ascontiguousarray(rgba[:, ::-1] if flip else rgba)
            gray = cv2.cvtColor(pixels[:, :, :3], cv2.COLOR_BGR2GRAY).astype(np.float32)
            mask = (pixels[:, :, 3] >= 200).astype(np.float32)
            if scale != 1:
                gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
                mask = cv2.resize(mask, None, fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)
            if mask.sum() < 20:
                continue
            result.append(_Template(mob_id, str(record['action']), gray, mask, (pixels.shape[1], pixels.shape[0]),
                                    (pixels.shape[1] - 1 - ox if flip else ox, oy)))
    return result


def _center_in(box, rect):
    cx, cy = box[0] + box[2]/2, box[1] + box[3]/2
    return rect[0] <= cx <= rect[0] + rect[2] and rect[1] <= cy <= rect[1] + rect[3]


class SpawnFadeDetector:
    def __init__(self, template_root, points_provider, cfg=None):
        self.template_root = Path(template_root)
        self.points_provider = points_provider
        self.cfg = {**DEFAULTS, **(cfg or {})}
        self._templates: dict[str, list[_Template]] = {}
        self._points: list[_Point] = []
        self._points_key = None
        self.clock = _Clock(float(self.cfg['period_s']))
        self._seen_tracks: set[int] = set()
        self.events = deque(maxlen=500)
        self.last_ms = 0.
        self.scanned = 0

    def reset(self):
        self._points_key = None
        self._points = []
        self._seen_tracks.clear()
        self.clock.samples.clear()

    def templates(self, mob_id):
        if mob_id not in self._templates:
            try:
                self._templates[mob_id] = load_templates(self.template_root, mob_id, self.cfg['actions'],
                                                         float(self.cfg['scale']))
            except (OSError, ValueError, KeyError, TypeError):
                self._templates[mob_id] = []
        return self._templates[mob_id]

    def _refresh_points(self):
        points = tuple(self.points_provider() or ())
        if points != self._points_key:
            self._points_key = points
            self._points = [_Point((float(x), float(y)), str(mob_id).zfill(7)) for x, y, mob_id in points]

    def note_tracks(self, mobs, ts):
        """跟踪器更新后调用：主检测器认出的新怪落在刷新点上，就记一个节拍样本。"""
        for mob in mobs:
            if mob.track_id in self._seen_tracks or mob.world is None or mob.last_seen != ts \
                    or str(mob.action).startswith('die'):
                continue
            self._seen_tracks.add(mob.track_id)
            if len(self._seen_tracks) > 4096:
                self._seen_tracks = set(sorted(self._seen_tracks)[-2048:])
            wx, wy = mob.world
            for point in self._points:
                if abs(point.world[0] - wx) <= 60 and abs(point.world[1] - wy) <= 40:
                    if ts - point.last_hit > float(self.cfg['keep_s']):    # 本模块先认出的不算（会把相位往前拉）
                        self.clock.add(ts)
                    break

    def detect(self, image, ts, projection, detections=(), live_mobs=()):
        """返回本帧在空刷新点上淡入期认出的 MobDetection。detections 是主检测器本帧的框。"""
        started = time.perf_counter()
        found = []
        try:
            self._refresh_points()
            if not self.clock.due(ts, float(self.cfg['window_before_s']), float(self.cfg['window_after_s']),
                                  int(self.cfg['min_phase_samples'])):
                for point in self._points:
                    point.run, point.last_loc = 0, None
                return found
            live = [m.bbox for m in live_mobs if m.bbox is not None and not str(m.action).startswith('die')]
            main = list(detections)
            height, width = image.shape[:2]
            scale = float(self.cfg['scale'])
            half, above, below = int(self.cfg['half_width']), int(self.cfg['above']), int(self.cfg['below'])
            scanned = 0
            # 离人物近的刷新点先扫：每帧最多扫 max_points 个，按编号取会让后面的点永远轮不到（11-10 实测 P18 有两个点 0 次）
            feet = getattr(projection, 'player_feet', None)
            order = sorted(range(len(self._points)), key=lambda i: 0. if feet is None else
                           abs(projection.to_screen(self._points[i].world)[0] - feet[0]))
            for index in order:
                point = self._points[index]
                sx, sy = projection.to_screen(point.world)
                x0, y0 = int(round(sx)) - half, int(round(sy)) - above
                x1, y1 = int(round(sx)) + half, int(round(sy)) + below
                if x0 < 0 or y0 < 0 or x1 > width or y1 > height:
                    point.run = 0
                    continue
                rect = (x0, y0, x1 - x0, y1 - y0)
                if any(_center_in(box, rect) for box in main):       # 主检测器已认出：交给它
                    point.run = 0
                    continue
                ours = ts - point.last_hit <= float(self.cfg['keep_s'])
                others = [box for box in live if _center_in(box, rect)
                          and not (ours and point.last_box is not None and _center_in(box, (
                              point.last_box[0] - 25, point.last_box[1] - 25, point.last_box[2] + 50, point.last_box[3] + 50)))]
                if others and not ours:
                    point.run = 0
                    continue
                if scanned >= int(self.cfg['max_points']):
                    continue
                scanned += 1
                hit = self._match(image, rect, point.mob_id, others)
                if hit is None or hit[0] < float(self.cfg['threshold']):
                    point.run, point.last_loc = 0, None
                    continue
                score, template, box = hit
                center = (box[0] + box[2]/2, box[1] + box[3]/2)
                if point.last_loc is not None and abs(center[0] - point.last_loc[0]) <= 30 and abs(center[1] - point.last_loc[1]) <= 30:
                    point.run += 1
                else:
                    point.run = 1
                point.last_loc = center
                if point.run < int(self.cfg['confirm']) and not ours:
                    continue
                anchor = (box[0] + template.origin[0], box[1] + template.origin[1])
                found.append(MobDetection(template.mob_id, box, float(min(1., score)), template.action, float(ts), anchor))
                self.events.append({'timestamp': ts, 'point': index, 'mob_id': template.mob_id, 'score': round(score, 3),
                                    'action': template.action, 'bbox': [round(v, 1) for v in box], 'new': not ours})
                point.last_hit, point.last_box = ts, box
            self.scanned += scanned
        finally:
            self.last_ms = (time.perf_counter() - started) * 1000
        return found

    def _match(self, image, rect, mob_id, others):
        """在 rect 内（缩小后）找最像的模板；压在 others（已有活怪）上的位置不算。返回 (分数, 模板, 原尺寸框)。"""
        templates = self.templates(mob_id)
        if not templates:
            return None
        x0, y0, w, h = rect
        scale = float(self.cfg['scale'])
        gray = cv2.cvtColor(np.ascontiguousarray(image[y0:y0+h, x0:x0+w, :3]), cv2.COLOR_BGR2GRAY).astype(np.float32)
        if scale != 1:
            gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        best = None
        for template in templates:
            th, tw = template.gray.shape
            if th > gray.shape[0] or tw > gray.shape[1]:
                continue
            scores = cv2.matchTemplate(gray, template.gray, cv2.TM_CCOEFF_NORMED, mask=template.mask)
            scores = np.nan_to_num(scores, nan=-1., posinf=-1., neginf=-1.)
            for box in others:                     # 已有活怪所在位置置为最低
                bx0 = int((box[0] - x0) * scale - tw)
                by0 = int((box[1] - y0) * scale - th)
                bx1 = int((box[0] + box[2] - x0) * scale)
                by1 = int((box[1] + box[3] - y0) * scale)
                scores[max(0, by0 + th//2):max(0, by1 - th//2 + 1), max(0, bx0 + tw//2):max(0, bx1 - tw//2 + 1)] = -1.
            _, value, _, loc = cv2.minMaxLoc(scores)
            if best is None or value > best[0]:
                box = (x0 + loc[0] / scale, y0 + loc[1] / scale, float(template.size[0]), float(template.size[1]))
                best = (float(value), template, box)
        return best
