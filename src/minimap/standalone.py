"""Adapt the supplied outlined-dot detector to MapleTool's canvas-pixel contract."""
import math
import time

import cv2
import numpy as np

from src.minimap.tracker import MinimapResult
from src.minimap.vendor.tracker import MinimapTracker
from src.minimap.vendor.minimap_canvas import match_opaque_viewport


class StandaloneMinimap:
    def __init__(self, canvas_path, params):
        raw = cv2.imdecode(np.fromfile(str(canvas_path), np.uint8), cv2.IMREAD_UNCHANGED)
        if raw is None or raw.ndim != 3:
            raise ValueError('新版定位缺少地图 Canvas')
        alpha = raw[:, :, 3:4].astype(np.float32)/255 if raw.shape[2] == 4 else np.ones((*raw.shape[:2], 1))
        self.canvas = np.rint(raw[:, :, :3]*alpha + np.array(params.background_bgr)*(1-alpha)).astype(np.uint8)
        self.gray = cv2.cvtColor(self.canvas, cv2.COLOR_BGR2GRAY)
        self.opaque = (alpha[:, :, 0] >= .98).astype(np.uint8)*255
        self.native = MinimapTracker(enable_template_tracking=False)
        self.native.set_yellow_dot_algorithm('outlined')
        self.native.set_expected_canvas_image(self.gray, identity=str(canvas_path), opaque_mask=self.opaque)
        self.last_native = None
        self.params = params
        self.timings = None     # ConsoleCore 挂上 Timings 后记 minimap_dot（界面「链路性能 · 小地图黄点识别」）
        self._dot_ms = 0.

    def update(self, frame, timestamp):
        # minimap_dot 只算黄点本身：原生检测 + 认不出时的贴图回退；与地图贴图的对齐另算（含在 localization 里）
        self._dot_ms = 0.
        try:
            return self._update(frame, timestamp)
        finally:
            if self.timings is not None and self._dot_ms > 0:
                self.timings.add('minimap_dot', self._dot_ms)

    def _padded_canvas(self, w: int, h: int):
        """扁平/窄小地图（如 211042200 高 76px、游戏框高 91px）：按游戏同款深灰底补齐再对齐，偏移换算回原图坐标。"""
        ch, cw = self.canvas.shape[:2]
        px, py = max(0, int(w) - cw), max(0, int(h) - ch)
        if px == 0 and py == 0:
            return self.canvas, self.gray, self.opaque, 0, 0
        key = (px, py)
        cached = getattr(self, '_pad_cache', None)
        if cached is not None and cached[0] == key:
            return cached[1], cached[2], cached[3], px, py
        bg = tuple(int(v) for v in self.params.background_bgr)
        bg_gray = int(round(0.114 * bg[0] + 0.587 * bg[1] + 0.299 * bg[2]))
        p_canvas = cv2.copyMakeBorder(self.canvas, py, py, px, px, cv2.BORDER_CONSTANT, value=bg)
        p_gray = cv2.copyMakeBorder(self.gray, py, py, px, px, cv2.BORDER_CONSTANT, value=bg_gray)
        p_opaque = cv2.copyMakeBorder(self.opaque, py, py, px, px, cv2.BORDER_CONSTANT, value=0)
        self._pad_cache = (key, p_canvas, p_gray, p_opaque)
        return p_canvas, p_gray, p_opaque, px, py

    def _update(self, frame, timestamp):
        started = time.perf_counter()
        result = self.native.detect(frame)
        self._dot_ms += (time.perf_counter()-started)*1000
        self.last_native = result
        box = result.inner_box
        missing = dict(timestamp=timestamp, inner_box=box)
        if box is None:
            return MinimapResult(False, 'standalone_yellow_missing', **missing)
        x, y, w, h = box
        if min(x, y) < 0 or min(w, h) <= 0 or x+w > frame.shape[1] or y+h > frame.shape[0]:
            return MinimapResult(False, 'standalone_canvas_invalid', timestamp=timestamp)
        crop = frame[y:y+h, x:x+w]
        p_canvas, p_gray, p_opaque, pad_x, pad_y = self._padded_canvas(w, h)
        match = match_opaque_viewport(crop, p_gray, p_opaque)
        if match is None:
            return MinimapResult(False, 'standalone_canvas_unmatched', **missing)
        score, (raw_ox, raw_oy) = match
        offset = (int(raw_ox) - pad_x, int(raw_oy) - pad_y)
        if not result.is_detected or result.subpixel_pos is None:
            px, py = int(raw_ox), int(raw_oy)
            background = p_canvas[py:py+h, px:px+w]
            candidate = None
            if background.shape == crop.shape and score >= .9:
                started = time.perf_counter()
                candidate = self._fallback_candidate(crop, background)
                self._dot_ms += (time.perf_counter()-started)*1000
            if candidate is None:
                return MinimapResult(False, 'standalone_yellow_missing', **missing)
            result.is_detected = True
            result.subpixel_pos = (candidate['cx'], candidate['cy'])
            result.yellow_confidence = candidate['score']
            result.yellow_core_box = candidate['box']
            result.yellow_edge_clipped = candidate['edge_clipped']
        dot = tuple(float(v) for v in result.subpixel_pos)
        confidence = float(result.yellow_confidence)
        if not all(math.isfinite(v) for v in (*dot, confidence)) or not 0 <= confidence <= 1:
            return MinimapResult(False, 'standalone_yellow_invalid', **missing)
        canvas_dot = (dot[0]+offset[0], dot[1]+offset[1])
        if not (0 <= canvas_dot[0] < self.canvas.shape[1] and 0 <= canvas_dot[1] < self.canvas.shape[0]):
            return MinimapResult(False, 'standalone_dot_outside_canvas', **missing)
        # Coordinates remain pixel-index centres. The host adds its existing
        # half-pixel and client icon-to-feet offset exactly once in Localizer.
        core = result.yellow_core_box
        area = core[2]*core[3] if core else 0
        return MinimapResult(True, timestamp=timestamp, inner_box=box, offset=offset,
                             match_score=float(score), dot_local=dot, dot_canvas=canvas_dot,
                             dot_area=area, confidence=confidence, dot_shape=confidence,
                             ambiguous=bool(result.yellow_edge_clipped))

    def _fallback_candidate(self, crop, background):
        """原生描边检测失败后，用已对齐的地图贴图做背景差分再找一次（10-31 实测证据）。

        依次放宽，越往后条件越依赖「贴图里没有、额外画上去」这个独立证据：
        1. 原有条件（描边方向 ≥14/16 才能用背景差分例外）；
        2. 去掉 1 像素宽的细线再找：队友旁的黄色小「+」贴着黄点时会连成一块、形状不对称；
        3. 黄点压在梯子顶等亮色贴图上，那几个方向看不到深色描边（实测 10~12/16），
           只要整块确实是贴图之外的前景、形状规整，描边方向 ≥10/16 即可。
        """
        foreground = np.max(np.abs(crop.astype(np.int16)-background.astype(np.int16)), axis=2) > 40
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, np.array([22, 80, 185], np.uint8), np.array([32, 255, 255], np.uint8))
        # 2×2 开运算：腐蚀与膨胀用相反的锚点，否则偶数核会把黄点整体平移 1px
        kernel = np.ones((2, 2), np.uint8)
        opened = cv2.dilate(cv2.erode(mask, kernel, anchor=(0, 0)), kernel, anchor=(1, 1))
        for source, min_dark in ((mask, .875), (opened, .875), (opened, .625)):
            _, labels, stats, centroids = cv2.connectedComponentsWithStats(source, connectivity=8)
            candidate = self.native._outlined_yellow_candidate(crop, hsv, labels, stats, centroids, foreground,
                                                               foreground_min_dark=min_dark)
            if candidate is not None:
                return candidate
        return self._standard_dot_candidate(opened, foreground)

    @staticmethod
    def _standard_dot_candidate(mask, foreground):
        """4. 描边几乎全被亮色贴图吃掉（10-31 爬绳 3 顶端、P18 上空：仅 9/16）时的最后一步：
        形状与标准人物黄点完全一致（6×6、四角各缺 3 像素、上下左右对称）、整块都不在地图贴图里、
        且全图唯一。队友橙点/他人红点色相不在掩膜里，黄色小「+」只有 3×3。
        置信度给 0.65：够定位用，但低于清怪等动作要求的门槛，证据弱时不据此攻击。"""
        _, labels, stats, centroids = cv2.connectedComponentsWithStats(mask, connectivity=8)
        found = []
        for label in range(1, len(stats)):
            x, y, w, h, area = map(int, stats[label])
            if w != 6 or h != 6 or not 22 <= area <= 26:
                continue
            component = labels[y:y+h, x:x+w] == label
            if (component != component[:, ::-1]).any() or (component != component[::-1, :]).any():
                continue
            if float(foreground[y:y+h, x:x+w][component].mean()) < .85:
                continue
            found.append(dict(cx=float(centroids[label][0]), cy=float(centroids[label][1]), score=.65,
                              box=(x, y, w, h), edge_clipped=False, visible_directions=0))
        return found[0] if len(found) == 1 else None
