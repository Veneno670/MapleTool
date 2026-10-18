"""背景位移测量（06A §7.2）：合成平移、质量门槛与参考链。"""
import cv2
import numpy as np
import pytest

from src.common.config import load_config
from src.player.scene import SceneShift, SceneTracker
from src.player.tracker import SelfParams

WIDTH, HEIGHT = 400, 300
BASE = 300


def params():
    return SelfParams.from_cfg(load_config()['perception']['self_tracking'])


def texture(seed=7, size=(HEIGHT + 600, WIDTH + 600)):
    """结构化背景：渐变 + 随机色块/圆，接近游戏地形，而不是逐像素噪声。

    逐像素噪声在金字塔下会混叠，光流结果不能代表真实画面；这里刻意用低频结构。
    """
    height, width = size
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:height, 0:width]
    image = np.dstack([(xx * 255 // width), (yy * 255 // height),
                       ((xx + yy) * 255 // (width + height))]).astype(np.uint8)
    for _ in range(260):
        x, y = int(rng.integers(0, width)), int(rng.integers(0, height))
        radius_w, radius_h = int(rng.integers(12, 90)), int(rng.integers(10, 70))
        color = tuple(int(v) for v in rng.integers(0, 255, 3))
        cv2.rectangle(image, (x, y), (x + radius_w, y + radius_h), color, -1)
    for _ in range(60):
        center = (int(rng.integers(0, width)), int(rng.integers(0, height)))
        cv2.circle(image, center, int(rng.integers(6, 30)),
                   tuple(int(v) for v in rng.integers(0, 255, 3)), -1)
    return cv2.GaussianBlur(image, (3, 3), 0)


def window(image, dx=0, dy=0, base=BASE):
    """取一块与参考同尺寸的窗口：画面内容相对参考平移 (dx, dy)。"""
    top, left = base - dy, base - dx
    return image[top:top + HEIGHT, left:left + WIDTH].copy()


def test_measures_known_background_translation():
    image = texture()
    tracker = SceneTracker(params(), exclude=())
    tracker.anchor(window(image))
    assert tracker.has_reference
    result = tracker.measure(window(image, 7, -3))
    assert result.ok, result.reason
    assert result.dx == pytest.approx(7., abs=.5)
    assert result.dy == pytest.approx(-3., abs=.5)
    assert result.features >= params().scene_min_features
    assert 0. <= result.residual < 2.
    assert result.brief()['ok'] is True


def test_flat_frame_is_unmeasurable_not_zero_shift():
    flat = np.full((HEIGHT + 600, WIDTH + 600, 3), 60, np.uint8)
    tracker = SceneTracker(params(), exclude=())
    tracker.anchor(window(flat))
    result = tracker.measure(window(flat))
    assert not result.ok and result.reason in ('too_few_features', 'no_inliers')
    # 不可用不能悄悄当成零位移：累计位移保持不动
    assert tracker.offset == (0., 0.)


def test_measure_without_reference_is_rejected():
    tracker = SceneTracker(params(), exclude=())
    assert not tracker.measure(window(texture())).ok
    assert tracker.measure(window(texture())).reason == 'no_reference'


def test_texture_in_one_corner_fails_spread_gate():
    flat = np.full((HEIGHT + 600, WIDTH + 600, 3), 90, np.uint8)
    flat[BASE:BASE + 120, BASE:BASE + 120] = texture(seed=3, size=(120, 120))
    tracker = SceneTracker(params(), exclude=())
    tracker.anchor(window(flat))
    result = tracker.measure(window(flat, 4, 0))
    assert not result.ok
    assert result.reason in ('spread_low', 'too_few_inliers', 'inlier_ratio_low')


def test_excluded_ui_region_does_not_move_the_estimate():
    image = texture()
    reference = window(image)
    current = window(image)
    exclude = [(0, 0, 120, 80)]
    # 在排除的界面区域里放一块会动的色块：它不能把背景位移带偏
    reference[10:60, 10:100] = (30, 30, 30)
    current[10:60, 10:100] = (200, 200, 200)
    tracker = SceneTracker(params(), exclude=exclude)
    tracker.anchor(reference)
    result = tracker.measure(current)
    assert result.ok, result.reason
    assert abs(result.dx) < .5 and abs(result.dy) < .5


def test_self_mask_and_mob_boxes_are_ignored():
    image = texture()
    reference = window(image)
    current = window(image)
    feet = (200., 260.)
    mob = (260, 120, 60, 90)
    reference[int(feet[1]) - 40:int(feet[1]), int(feet[0]) - 60:int(feet[0]) + 60] = 20
    current[int(feet[1]) - 40:int(feet[1]), int(feet[0]) - 60:int(feet[0]) + 60] = 220
    reference[mob[1]:mob[1] + mob[3], mob[0]:mob[0] + mob[2]] = 240
    current[mob[1]:mob[1] + mob[3], mob[0]:mob[0] + mob[2]] = 10
    tracker = SceneTracker(params(), exclude=())
    tracker.anchor(reference, feet_screen=feet, mob_boxes=(mob,))
    result = tracker.measure(current, feet_screen=feet, mob_boxes=(mob,))
    assert result.ok, result.reason
    assert abs(result.dx) < .5 and abs(result.dy) < .5


def test_large_shift_rebases_and_keeps_total_offset():
    image = texture()
    tracker = SceneTracker(params(), exclude=())
    tracker.anchor(window(image))
    first = tracker.measure(window(image, 35, 0))      # 仍在可测范围内，但超过换参考阈值
    assert first.ok, first.reason
    assert first.dx == pytest.approx(35., abs=1.)
    assert tracker.rebases == 1
    assert tracker.offset[0] == pytest.approx(35., abs=1.)
    assert tracker.residual >= params().scene_residual_floor_px
    second = tracker.measure(window(image, 55, 0))     # 新参考下再 +20，累计 55 又超过阈值
    assert second.ok and second.dx == pytest.approx(55., abs=1.5)
    assert tracker.rebases == 2
    assert tracker.offset[0] == pytest.approx(55., abs=1.5)


def test_unqualified_measurement_is_never_used_for_rebase():
    """任一质量门槛不满足 = 本帧无法测量（06A §7.2），不能以 'rebased' 混过去。"""
    image = texture()
    tracker = SceneTracker(params(), exclude=())
    tracker.anchor(window(image))
    result = tracker.measure(window(image, 50, 0))     # 50 px：内点比例已掉到门槛以下
    assert not result.ok and result.reason == 'inlier_ratio_low'
    assert tracker.rebases == 0 and tracker.offset == (0., 0.)


def test_absurd_shift_is_unusable():
    image = texture()
    tracker = SceneTracker(params(), exclude=())
    tracker.anchor(window(image))
    result = tracker.measure(window(image, 260, 0))
    assert not result.ok
    assert result.reason in ('shift_too_large', 'no_inliers', 'inlier_ratio_low',
                              'too_few_inliers')


def test_reset_forgets_the_reference():
    tracker = SceneTracker(params(), exclude=())
    tracker.anchor(window(texture()))
    tracker.reset()
    assert not tracker.has_reference and tracker.rebases == 0
    assert not tracker.measure(window(texture())).ok


def test_background_shift_brief_is_plain_dict():
    brief = SceneShift(True, '', 1.234, -2.345, .5, 20, .8).brief()
    assert brief['dx'] == 1.23 and brief['dy'] == -2.35 and brief['features'] == 20
