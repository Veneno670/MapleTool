"""小地图自身黄点：形状分、歧义与连续确认（设计01 §4.1）；合成画布，不依赖游戏画面。"""
import numpy as np
import pytest

from src.common.config import load_config
from src.minimap.tracker import MinimapParams, MinimapTracker

DOT = MinimapTracker.DOT_SHAPE


@pytest.fixture
def tracker(tmp_path):
    import cv2
    canvas = np.full((60, 120, 3), 60, np.uint8)
    cv2.imwrite(str(tmp_path/'mm.png'), canvas)
    return MinimapTracker(tmp_path/'mm.png', MinimapParams.from_cfg(load_config()['minimap']))


def crop(*marks):
    image = np.full((60, 120, 3), 60, np.uint8)
    for shape, (x, y) in marks:
        h, w = shape.shape
        image[y:y + h, x:x + w][shape] = (0, 255, 255)
    return image


def pick(t, image):
    cands = t.find_dot(image, np.full_like(image, 60))
    good = [c for c in cands if c[3] >= t.p.dot_min_shape]
    return cands, good


def test_real_dot_shape_scores_one_and_lines_fail(tracker):
    assert tracker._shape(DOT) == pytest.approx(1.)
    assert tracker._shape(np.ones((2, 8), bool)) < tracker.p.dot_min_shape
    assert tracker._shape(np.ones((1, 10), bool)) < tracker.p.dot_min_shape
    tail = np.zeros((7, 8), bool); tail[:6, :6] = DOT; tail[3:5, 6:] = True; tail[6, 2:6] = True
    assert tracker._shape(tail) >= .7          # 黄点粘连 1~2 个像素仍是黄点


def test_shape_beats_proximity_to_previous_dot(tracker):
    # 旧版按“离上一帧最近”选：跟踪会粘在旁边的黄色细线上。现在形状优先。
    tracker._last_dot = (20., 20.)
    line = np.ones((2, 8), bool)
    cands, good = pick(tracker, crop((line, (18, 19)), (DOT, (60, 30))))
    assert good[0][1] == pytest.approx((62.5, 32.5), abs=.6)


def test_two_lookalike_dots_are_ambiguous_until_confirmed(tracker):
    image = crop((DOT, (20, 20)), (DOT, (80, 30)))
    tracker.box = None
    first = tracker.find_dot(image, np.full_like(image, 60))
    assert len([c for c in first if c[3] > .9]) == 2


def test_confidence_rises_with_consistent_frames(tmp_path):
    import cv2
    rng = np.random.default_rng(3)
    canvas = rng.integers(40, 140, (60, 120, 3), dtype=np.uint8)   # 有纹理才能对齐
    canvas[..., 1] = canvas[..., 0]; canvas[..., 2] = canvas[..., 0]   # 灰色：不含黄色
    frame = np.full((200, 300, 3), 20, np.uint8)
    frame[20, 10:132] = 255; frame[81, 10:132] = 255; frame[20:82, 10] = 255; frame[20:82, 131] = 255
    frame[21:81, 11:131] = canvas
    cv2.imwrite(str(tmp_path/'mm.png'), canvas)
    t = MinimapTracker(tmp_path/'mm.png', MinimapParams.from_cfg(load_config()['minimap']))
    results = []
    for k in range(4):
        f = frame.copy()
        f[21 + 25:21 + 31, 11 + 50 + k:11 + 56 + k][DOT] = (0, 255, 255)
        results.append(t.update(f, k * .05))
    assert all(r.ok for r in results)
    assert results[0].confidence < results[-1].confidence
    assert results[-1].confidence >= .7 and not results[-1].ambiguous
    f = frame.copy()
    f[21 + 25:21 + 31, 11 + 5:11 + 11][DOT] = (0, 255, 255)       # 突然跳到 50px 外
    jumped = t.update(f, .3)
    assert jumped.ok and jumped.confidence < .7                  # 跳变后不立即信任
