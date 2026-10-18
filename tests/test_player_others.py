"""小地图红/橙点位检测（06A §8.1）。

合成小地图画面：静态底图里带红橙装饰、画面里再画上"玩家点位"，验证取色、底图差分、
连通域过滤、跨帧确认、漏检容忍、黄点歧义与滚动偏移下的 canvas 坐标。
"""
import numpy as np
import pytest

from src.common.config import load_config
from src.minimap.tracker import MinimapResult
from src.player.contract import OtherDot
from src.player.others import OtherDotDetector, OthersParams

WIDTH, HEIGHT = 100, 80
BACKGROUND = (60, 60, 60)
RED = (0, 0, 255)          # HSV 色相 0：落在 red_hsv 第一段
RED_WRAP = (10, 0, 255)    # HSV 色相约 178：落在 red_hsv 第二段（色相环绕）
ORANGE = (0, 140, 255)     # HSV 色相约 16：橙色队友


class Geometry:
    """canvas 坐标 → 世界坐标的桩；比例 2 便于检查换算。"""

    step = (2., 2.)

    @staticmethod
    def canvas_to_world(cx, cy):
        return (cx * 2., cy * 2.)


def base_canvas(decoration=None):
    canvas = np.full((HEIGHT, WIDTH, 3), BACKGROUND, np.uint8)
    for (x, y, w, h, color) in (decoration or ()):
        canvas[y:y + h, x:x + w] = color
    return canvas


def minimap(offset=(0, 0), dot_local=None):
    return MinimapResult(True, '', (0, 0, WIDTH, HEIGHT), offset, 1., False,
                         dot_local, None, 0, 1., [], 0., 1., False)


def detector(canvas=None, **overrides):
    cfg = dict(load_config()['minimap']['others'])
    cfg.update(overrides)
    return OtherDotDetector(cfg, Geometry(), 40., canvas, overlay_diff=35.)


def paint(frame, x, y, color, size=3):
    frame[y:y + size, x:x + size] = color


def frame_with(*dots):
    frame = np.full((HEIGHT, WIDTH, 3), BACKGROUND, np.uint8)
    for (x, y, color) in dots:
        paint(frame, x, y, color)
    return frame


def test_detects_other_player_dot_and_maps_canvas_to_world_feet():
    det = detector(base_canvas())
    frame = frame_with((20, 20, RED))
    assert det.update(frame, minimap(), 1.) == ()          # 只有一帧：未确认
    dots = det.update(frame, minimap(), 2.)
    assert len(dots) == 1
    dot = dots[0]
    assert isinstance(dot, OtherDot) and dot.kind == 'other' and dot.confirmed
    assert dot.canvas == pytest.approx((21., 21.), abs=.6)
    assert dot.world_feet == pytest.approx((42., 42. + 40.), abs=1.2)
    assert 0. < dot.confidence <= 1. and not dot.ambiguous


def test_hue_wrap_range_detects_red_near_179():
    params = OthersParams.from_cfg({**load_config()['minimap']['others'],
                                   'red_hsv': [[170, 100, 100, 10, 255, 255]]})
    assert params.red_hsv == ((170, 100, 100, 179, 255, 255), (0, 100, 100, 10, 255, 255))
    det = detector(base_canvas())
    frame = frame_with((30, 30, RED_WRAP))
    det.update(frame, minimap(), 1.)
    dots = det.update(frame, minimap(), 2.)
    assert [d.kind for d in dots] == ['other']


def test_static_map_decoration_is_removed_by_canvas_diff():
    decoration = (40, 40, 4, 4, RED)
    det = detector(base_canvas([decoration]))
    frame = frame_with((40, 40, RED))                       # 画面里是同一块地图装饰
    det.update(frame, minimap(), 1.)
    assert det.update(frame, minimap(), 2.) == ()
    # 装饰旁边的真实点位仍会检出（差分不能顺手抹掉新出现的像素）
    paint(frame, 60, 20, RED)
    det.update(frame, minimap(), 3.)
    dots = det.update(frame, minimap(), 4.)
    assert len(dots) == 1 and dots[0].canvas[0] == pytest.approx(61., abs=.6)


def test_party_dot_is_separate_kind():
    det = detector(base_canvas())
    frame = frame_with((50, 20, ORANGE))
    det.update(frame, minimap(), 1.)
    dots = det.update(frame, minimap(), 2.)
    assert [d.kind for d in dots] == ['party']


def test_missing_frames_are_tolerated_up_to_max_missed():
    det = detector(base_canvas())
    frame = frame_with((20, 20, RED))
    det.update(frame, minimap(), 1.)
    assert len(det.update(frame, minimap(), 2.)) == 1
    empty = frame_with()
    assert len(det.update(empty, minimap(), 3.)) == 1     # 允许漏检 1 帧
    assert det.update(empty, minimap(), 4.) == ()          # 连续漏检 2 帧即丢弃


def test_dot_next_to_self_yellow_dot_is_marked_ambiguous():
    det = detector(base_canvas())
    frame = frame_with((20, 20, RED))
    det.update(frame, minimap(dot_local=(21., 21.)), 1.)
    dots = det.update(frame, minimap(dot_local=(21., 21.)), 2.)
    assert len(dots) == 1 and dots[0].ambiguous and dots[0].confirmed


def test_canvas_coordinates_follow_scrolling_offset():
    det = detector(base_canvas())
    frame = frame_with((5, 5, RED))
    det.update(frame, minimap(offset=(30, 20)), 1.)
    dots = det.update(frame, minimap(offset=(30, 20)), 2.)
    assert dots and dots[0].canvas == pytest.approx((36., 26.), abs=.6)
    assert dots[0].world_feet == pytest.approx((72., 52. + 40.), abs=1.2)


@pytest.mark.parametrize('size,color', [(1, RED), (6, RED)])
def test_connected_component_limits_reject_odd_blobs(size, color):
    det = detector(base_canvas())
    frame = frame_with()
    paint(frame, 20, 20, color, size=size)
    det.update(frame, minimap(), 1.)
    assert det.update(frame, minimap(), 2.) == ()


def test_detector_requires_overlay_diff_and_valid_config():
    with pytest.raises(ValueError, match='overlay_diff'):
        OtherDotDetector(load_config()['minimap']['others'], Geometry(), 0., None,
                         overlay_diff=float('nan'))
    with pytest.raises(ValueError, match='缺少配置项'):
        OtherDotDetector({}, Geometry(), 0., None, overlay_diff=35.)
