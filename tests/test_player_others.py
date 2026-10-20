"""06A §12 #17：小地图红/橙点检测，以及屏幕排除区域换算。"""

import numpy as np
import pytest

from src.common.config import load_config
from src.minimap.tracker import MinimapResult
from src.player.camera import CameraModel
from src.player.others import OtherDotDetector, screen_regions
from src.player.scene import SceneShift
from src.player.tracker import SelfTrackingParams
from src.world.localizer import MapGeometry
from tests._player_synth import dot, params

RED = (40, 30, 230)       # BGR，HSV ≈ (0~2, 220, 230)
ORANGE = (20, 140, 250)   # HSV ≈ (16, 235, 250)
GEO = MapGeometry(100., 50., 1600., 800., 100, 50)   # step = 16


def canvas():
    rng = np.random.default_rng(1)
    image = np.full((50, 100, 3), 70, np.uint8)
    image[30:32, :] = (200, 200, 200)          # 平台线
    image += rng.integers(0, 20, image.shape, dtype=np.uint8)
    image[10:15, 80:85] = RED                  # 地图自带的红色装饰（静态）
    return image


def detector(**over):
    cfg = dict(load_config()['minimap']['others'])
    cfg.update(over)
    return OtherDotDetector(cfg, GEO, 40., canvas(), overlay_diff=35)


def frame_with(dots=(), offset=(0, 0), box=(5, 5, 100, 50), yellow=(50., 20.)):
    """把静态 canvas 按 offset 裁进 inner_box，再画上点位。dots: [(kind, local_x, local_y)]。"""
    frame = np.zeros((120, 200, 3), np.uint8)
    x, y, w, h = box
    c = canvas()
    ox, oy = offset
    region = np.zeros((h, w, 3), np.uint8)
    x0, y0 = max(0, -ox), max(0, -oy)
    x1, y1 = min(w, c.shape[1]-ox), min(h, c.shape[0]-oy)
    region[y0:y1, x0:x1] = c[oy+y0:oy+y1, ox+x0:ox+x1]
    for kind, lx, ly in dots:
        region[ly-2:ly+3, lx-2:lx+3] = RED if kind == 'other' else ORANGE
    frame[y:y+h, x:x+w] = region
    mm = MinimapResult(True, '', box, offset, 1., False, yellow, (yellow[0]+ox, yellow[1]+oy), 24, 0., [], 1., 1., False)
    return frame, mm


def test_red_and_orange_dots_with_world_feet():
    d = detector()
    frame, mm = frame_with([('other', 20, 20), ('party', 60, 40)])
    out = d.update(frame, mm, 0.)
    kinds = sorted(o.kind for o in out)
    assert kinds == ['other', 'party']
    red = next(o for o in out if o.kind == 'other')
    assert red.canvas == pytest.approx((20., 20.))
    wx, wy = GEO.canvas_to_world(20., 20.)
    assert red.world_feet == pytest.approx((wx, wy+40.))     # 脚底语义：加 dot_feet_offset
    assert not red.confirmed                                  # 单帧不确认


def test_static_red_decoration_is_removed_by_the_base_map_difference():
    d = detector()
    frame, mm = frame_with([])
    assert d.update(frame, mm, 0.) == ()


def test_hue_wraparound_range_detects_red_above_170():
    d = detector(red_hsv=[[170, 170, 175, 12, 255, 255]])
    frame, mm = frame_with([])
    frame[5+20-2:5+20+3, 5+20-2:5+20+3] = (80, 30, 235)      # 色相约 173（偏紫红）
    out = d.update(frame, mm, 0.)
    assert len(out) == 1 and out[0].kind == 'other'


def test_confirmation_over_frames_and_missed_frame_tolerance():
    d = detector()
    frame, mm = frame_with([('other', 20, 20)])
    assert not d.update(frame, mm, 0.)[0].confirmed
    second = d.update(frame, mm, .1)
    assert second[0].confirmed and second[0].confidence > .5
    empty, mm2 = frame_with([])
    kept = d.update(empty, mm2, .2)                 # 漏检一帧：保留，置信减半
    assert len(kept) == 1 and kept[0].confirmed and kept[0].confidence < second[0].confidence
    assert d.update(empty, mm2, .3) == ()           # 超过 max_missed 就丢弃


def test_dot_next_to_yellow_or_another_dot_is_ambiguous():
    d = detector()
    frame, mm = frame_with([('other', 52, 20)], yellow=(50., 20.))
    assert d.update(frame, mm, 0.)[0].ambiguous
    d = detector()
    frame, mm = frame_with([('other', 20, 20), ('party', 26, 20)])
    assert all(o.ambiguous for o in d.update(frame, mm, 0.))


def test_scrolled_and_negative_offsets_give_canvas_coordinates():
    d = detector()
    frame, mm = frame_with([('other', 10, 20)], offset=(30, 0), box=(5, 5, 60, 50))
    out = d.update(frame, mm, 0.)
    assert out[0].canvas == pytest.approx((40., 20.))
    d = detector()
    frame, mm = frame_with([('other', 30, 20)], offset=(-10, 0), box=(5, 5, 110, 50))
    out = d.update(frame, mm, 0.)
    assert len(out) == 1 and out[0].canvas == pytest.approx((20., 20.))


def test_failed_minimap_yields_no_dots():
    d = detector()
    frame, mm = frame_with([('other', 20, 20)])
    d.update(frame, mm, 0.)
    assert d.update(frame, MinimapResult(False, 'lost'), .1) == ()


def test_screen_regions_need_the_camera_and_follow_it():
    p = SelfTrackingParams.from_cfg(params())
    cam = CameraModel(p, 1.)
    dots = (dot((1260., 700.)), dot((1100., 700.), confirmed=False))
    assert screen_regions(dots, cam, SceneShift(True), 11., 14., (16., 16.), 1.) == ()
    cam.anchor((300., 200.), (1200., 700.), True)
    regions = screen_regions(dots, cam, SceneShift(True, -10., 0.), 11., 14., (16., 16.), 1.)
    assert regions[0].x == pytest.approx(350.) and regions[0].r == pytest.approx(11+14+8)
    assert regions[0].trusted and not regions[1].trusted
    assert screen_regions(dots, cam, SceneShift(False), 11., 14., (16., 16.), 1.) == ()
