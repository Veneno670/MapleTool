"""Adapt the supplied outlined-dot detector to MapleTool's canvas-pixel contract."""
import math

import cv2
import numpy as np

from src.minimap.tracker import MinimapResult
from .vendor.tracker import MinimapTracker
from .vendor.minimap_canvas import match_opaque_viewport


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

    def update(self, frame, timestamp):
        result = self.native.detect(frame)
        self.last_native = result
        box = result.inner_box
        missing = dict(timestamp=timestamp, inner_box=box)
        if box is None:
            return MinimapResult(False, 'standalone_yellow_missing', **missing)
        x, y, w, h = box
        if min(x, y) < 0 or min(w, h) <= 0 or x+w > frame.shape[1] or y+h > frame.shape[0]:
            return MinimapResult(False, 'standalone_canvas_invalid', timestamp=timestamp)
        # Every published coordinate needs artwork alignment from THIS frame.
        # A valid yellow marker alone cannot prove the map or scrolling offset.
        match = match_opaque_viewport(frame[y:y+h, x:x+w], self.gray, self.opaque)
        if match is None:
            return MinimapResult(False, 'standalone_canvas_unmatched', **missing)
        score, offset = match
        if not result.is_detected or result.subpixel_pos is None:
            # Recheck dark-background markers against aligned artwork instead
            # of requiring a bright rim outside every black marker outline.
            ox, oy = map(int, offset)
            crop = frame[y:y+h, x:x+w]
            background = self.canvas[oy:oy+h, ox:ox+w]
            candidate = None
            if background.shape == crop.shape and score >= .9:
                foreground = np.max(np.abs(crop.astype(np.int16)-background.astype(np.int16)), axis=2) > 40
                hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
                mask = cv2.inRange(hsv, np.array([22, 80, 185], np.uint8), np.array([32, 255, 255], np.uint8))
                _, labels, stats, centroids = cv2.connectedComponentsWithStats(mask, connectivity=8)
                candidate = self.native._outlined_yellow_candidate(crop, hsv, labels, stats, centroids, foreground)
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
