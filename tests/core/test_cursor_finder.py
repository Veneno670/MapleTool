import random

import cv2
import numpy as np

from src.capture.cursor import CursorFinder


def _paste(frame, finder, kind, point):
    t = finder.templates[kind]
    hx, hy = t.hotspot
    x0, y0 = point[0] - hx, point[1] - hy
    h, w = t.image.shape[:2]
    roi = frame[y0:y0 + h, x0:x0 + w]
    roi[t.mask > 0] = t.image[t.mask > 0]


def test_finds_glove_and_crosshair_hotspot_on_varied_backgrounds():
    finder = CursorFinder()
    rng = np.random.default_rng(3)
    for kind in ("glove", "crosshair"):
        for _ in range(5):
            frame = rng.integers(0, 255, (1080, 1920, 3), dtype=np.uint8)
            frame = cv2.GaussianBlur(frame, (31, 31), 0)
            point = (int(rng.integers(200, 1700)), int(rng.integers(200, 880)))
            _paste(frame, finder, kind, point)
            hit = finder.find(frame)
            assert hit is not None and (hit.x, hit.y) == point and hit.kind == kind
            near = finder.find(frame, near=(point[0] + 20, point[1] - 15))
            assert near is not None and (near.x, near.y) == point


def test_no_cursor_means_no_hit():
    finder = CursorFinder()
    frame = cv2.GaussianBlur(np.random.default_rng(5).integers(0, 255, (768, 1366, 3), dtype=np.uint8), (31, 31), 0)
    assert finder.find(frame) is None
    assert finder.find(frame, near=(10, 10)) is None
