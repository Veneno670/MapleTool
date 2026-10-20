"""背景位移与镜头模型（06A §7.1–§7.3，§12 #9 #10 的单元部分）。"""

import numpy as np
import pytest

from src.player.camera import CameraModel
from src.player.scene import SceneShift, SceneTracker, exclusion_mask
from src.player.tracker import SelfTrackingParams
from tests._player_synth import params, world_texture

import cv2


def p(**over):
    return SelfTrackingParams.from_cfg(params(**over))


def view(ox, oy, w=640, h=400):
    return cv2.cvtColor(world_texture()[oy:oy+h, ox:ox+w], cv2.COLOR_BGR2GRAY)


def test_static_camera_measures_zero_without_error_growth():
    s = SceneTracker(p())
    mask = exclusion_mask((400, 640))
    assert s.set_reference(view(500, 300), mask)
    results = [s.measure(view(500, 300), mask) for _ in range(50)]
    assert all(r.ok and abs(r.dx) < .05 and abs(r.dy) < .05 for r in results)
    assert results[-1].chain_error == 0 and results[-1].residual == results[0].residual


def test_translation_is_measured_relative_to_the_reference_and_rebased():
    s = SceneTracker(p())
    mask = exclusion_mask((400, 640))
    assert s.set_reference(view(500, 300), mask)
    # 镜头向右移 → 背景在屏幕上向左移（dx 为负）
    r = s.measure(view(510, 300), mask)
    assert r.ok and r.dx == pytest.approx(-10, abs=.2) and r.dy == pytest.approx(0, abs=.2)
    r = s.measure(view(540, 304), mask)          # 超过 scene_rebase_px：换参考
    assert r.ok and r.rebased and r.dx == pytest.approx(-40, abs=.3) and r.dy == pytest.approx(-4, abs=.3)
    r = s.measure(view(550, 304), mask)          # 新参考上继续，累计位移与链误差保留
    assert r.ok and r.dx == pytest.approx(-50, abs=.4) and r.chain_error >= p().scene_residual_floor_px


def test_textureless_background_is_unmeasured_not_zero():
    s = SceneTracker(p())
    flat = np.full((400, 640), 120, np.uint8)
    assert not s.set_reference(flat, exclusion_mask(flat.shape))
    assert not s.measure(flat, exclusion_mask(flat.shape)).ok
    # 有参考但当前帧变成无纹理（例如黑屏）：测不出，而不是零位移
    assert s.set_reference(view(500, 300), exclusion_mask((400, 640)))
    r = s.measure(flat, exclusion_mask(flat.shape))
    assert not r.ok


def test_moving_foreground_does_not_bias_the_shift():
    s = SceneTracker(p())
    mask = exclusion_mask((400, 640))
    assert s.set_reference(view(500, 300), mask)
    frame = view(503, 300).copy()
    frame[100:220, 200:320] = view(700, 500)[0:120, 0:120]     # 一大块独立运动的前景
    r = s.measure(frame, mask)
    assert r.ok and r.dx == pytest.approx(-3, abs=.3)


def test_camera_formula_handles_follow_and_edge_clamp():
    cam = CameraModel(p(), 1.)
    assert not cam.anchored
    cam.anchor((300., 200.), (1200., 700.), True)
    zero = SceneShift(True)
    step = (16., 16.)
    est = cam.estimate((1200., 700.), zero, step)
    assert est.feet == pytest.approx((300., 200.))
    # 地图边缘镜头夹住：背景不动，人物走 30 → 屏幕上也走 30
    assert cam.estimate((1230., 700.), zero, step).feet == pytest.approx((330., 200.))
    # 镜头跟随：人物走 30，背景左移 30 → 屏幕位置不变（不重复计算）
    follow = SceneShift(True, -30., 0.)
    assert cam.estimate((1230., 700.), follow, step).feet == pytest.approx((300., 200.))
    # 误差 = 锚点 + 量化 + 背景 + 比例
    e = cam.estimate((1230., 700.), follow, step).error
    assert e[0] == pytest.approx(3+8+.02*30) and e[1] == pytest.approx(3+8)
    assert cam.estimate((1200., 700.), SceneShift(False), step) is None
    assert cam.estimate((1200., 700.), zero, None) is None


def test_camera_scale_and_anchor_with_existing_shift():
    cam = CameraModel(p(), 2.)
    shift = SceneShift(True, 5., 0., .2, .1)
    cam.anchor((100., 50.), (1000., 500.), False, shift)
    # 同一帧：估计回到锚点
    assert cam.estimate((1000., 500.), shift, (16., 16.)).feet == pytest.approx((100., 50.))
    # 世界走 20（屏幕 10），背景再右移 2
    later = SceneShift(True, 7., 0., .2, .1)
    assert cam.estimate((1020., 500.), later, (16., 16.)).feet == pytest.approx((112., 50.))
    with pytest.raises(ValueError):
        CameraModel(p(), 0.)
