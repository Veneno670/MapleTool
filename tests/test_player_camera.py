"""镜头模型与误差预算（06A §7.1、§7.3、§7.4 的数值部分）。"""
import math

import pytest

from src.common.config import load_config
from src.player.camera import CameraEstimate, CameraModel
from src.player.tracker import SelfParams


def params():
    return SelfParams.from_cfg(load_config()['perception']['self_tracking'])


def model(scale=1.):
    return CameraModel(params(), scale)


def test_anchor_maps_world_and_screen_back_and_forth():
    camera = model()
    camera.anchor((1000., 500.), (400., 300.), 1., strong=True)
    assert camera.anchored
    estimate = camera.estimate((1000., 500.), (0., 0.))
    assert estimate.feet_screen == pytest.approx((400., 300.), abs=1e-6)
    assert estimate.usable and estimate.reason == ''
    # 没有新的世界坐标、只有背景位移时，自己的屏幕位置随背景一起平移
    assert camera.estimate((1000., 500.), (12., -5.)).feet_screen == pytest.approx((412., 295.))


def test_anchor_error_budget_depends_on_evidence_strength():
    strong = model()
    strong.anchor((0., 0.), (0., 0.), 1., strong=True)
    weak = model()
    weak.anchor((0., 0.), (0., 0.), 1., strong=False)
    assert strong.estimate((0., 0.), (0., 0.)).error[0] == pytest.approx(
        params().anchor_error_strong_px)
    assert weak.estimate((0., 0.), (0., 0.)).error[0] == pytest.approx(
        params().anchor_error_weak_px)


def test_error_grows_with_quantization_scene_residual_and_scale_travel():
    base = model()
    base.anchor((0., 0.), (0., 0.), 1., strong=True)
    plain = base.estimate((0., 0.), (0., 0.))
    quantized = base.estimate((0., 0.), (0., 0.), pose_step=(16., 16.)).error[0]
    residual = base.estimate((0., 0.), (0., 0.), scene_residual=2.).error[0]
    travelled = base.estimate((200., 0.), (0., 0.)).error[0]
    assert quantized == pytest.approx(plain.error[0] + 8.)
    assert residual == pytest.approx(plain.error[0] + 2.)
    assert travelled == pytest.approx(plain.error[0] + params().scale_error_ratio * 200.)
    assert plain.error[0] < travelled < quantized + residual + travelled


def test_scale_ratio_is_applied_in_both_directions():
    camera = model(scale=2.)
    camera.anchor((1000., 500.), (400., 300.), 1., strong=True)
    assert camera.estimate((1000., 500.), (0., 0.)).feet_screen == pytest.approx((400., 300.))
    assert camera.estimate((1000., 500.), (10., 0.)).feet_screen == pytest.approx((410., 300.))
    assert camera.estimate((1020., 500.), (0., 0.)).feet_screen == pytest.approx((410., 300.))


def test_error_over_limit_and_outside_frame_are_unusable():
    camera = model()
    camera.anchor((0., 0.), (100., 100.), 1., strong=True)
    far = camera.estimate((0., 0.), (0., 0.), scene_residual=params().max_error_px)
    assert not far.usable and far.reason == 'error_over_limit'
    outside = camera.estimate((-250., 0.), (0., 0.), frame_size=(1366, 768))
    assert not outside.usable and outside.reason == 'outside_frame'


def test_invalid_inputs_fail_closed():
    camera = model()
    camera.anchor((0., 0.), (0., 0.), 1., strong=True)
    assert camera.estimate((float('nan'), 0.), (0., 0.)).usable is False
    assert camera.estimate((0., 0.), (0., 0.), scene_residual=-1.).reason == 'invalid_input'
    with pytest.raises(ValueError, match='尚未建立视觉锚点'):
        model().estimate((0., 0.), (0., 0.))
    with pytest.raises(ValueError, match='有限数值'):
        camera.anchor((float('inf'), 0.), (0., 0.), 1., strong=True)
    with pytest.raises(ValueError, match='有限正数'):
        CameraModel(params(), 0.)
    with pytest.raises(ValueError, match='有限正数'):
        CameraModel(params(), float('nan'))


def test_world_jump_and_error_gate_helpers():
    camera = model()
    camera.anchor((0., 0.), (0., 0.), 1., strong=True)
    assert not camera.world_jumped(None, (0., 0.))
    assert not camera.world_jumped((0., 0.), (10., 0.))
    assert camera.world_jumped((0., 0.), (params().max_world_jump_px + 1., 0.))
    assert camera.world_jumped((0., 0.), (float('nan'), 0.)) is False
    assert camera.error_ok((1., 2.))
    assert not camera.error_ok((params().max_error_px + 1., 0.))
    assert not camera.error_ok((float('inf'), 0.))


def test_reset_forgets_the_anchor():
    camera = model()
    camera.anchor((0., 0.), (0., 0.), 1., strong=True)
    camera.reset()
    assert not camera.anchored and camera.world is None
    with pytest.raises(ValueError):
        camera.estimate((0., 0.), (0., 0.))


def test_estimate_brief_is_plain_dict():
    brief = CameraEstimate((1.234, -2.345), (3., 4.), True).brief()
    assert brief == {'feet_screen': [1.23, -2.35], 'error_screen': [3., 4.],
                     'usable': True, 'reason': ''}
