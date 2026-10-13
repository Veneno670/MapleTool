"""遮挡后扩大搜索分帧执行；每次结果只使用本帧证据。"""
import cv2
import numpy as np
import pytest
from types import SimpleNamespace

from src.perception.player import PlayerDetector
from src.perception import player


def make_detector(tmp_path, monkeypatch, budget=50):
    template = np.random.default_rng(72).integers(30, 220, (15, 45, 3), dtype=np.uint8)
    cv2.imwrite(str(tmp_path/'nametag.png'), template)
    detector = PlayerDetector(tmp_path, {'roi_half_size': [100, 80],
        'search_budget_ms': budget, 'feet_offset': [0, -9]})
    clock = [0.]
    monkeypatch.setattr(player, 'time', SimpleNamespace(perf_counter=lambda: clock[0]), raising=False)
    original = detector._votes
    scans = []
    def timed_votes(*args, **kwargs):
        scans.append(args[2])
        votes = original(*args, **kwargs)
        clock[0] += .060
        return votes
    detector._votes = timed_votes
    return detector, template, scans


def scene(template, x=None, y=None):
    image = np.random.default_rng(6).integers(0, 30, (400, 600, 3), dtype=np.uint8)
    if x is not None:
        image[y:y+15, x:x+45] = template
    return image


def test_occlusion_search_yields_before_exhausting_every_region(tmp_path, monkeypatch):
    detector, template, scans = make_detector(tmp_path, monkeypatch)
    view = detector.detect(scene(template), 1.)
    assert not view.found and view.feet is None and view.ts == 1.
    assert len(scans) == 1


def test_deferred_search_reacquires_from_new_frame_instead_of_replaying_votes(tmp_path, monkeypatch):
    detector, template, scans = make_detector(tmp_path, monkeypatch)
    assert not detector.detect(scene(template), 1.).found
    # 下一帧在中心外出现名牌；继续扩大搜索必须处理这张新图。
    image = scene(template, 40, 50)
    result = None
    for timestamp in (2., 3., 4., 5.):
        previous_scans = len(scans)
        result = detector.detect(image, timestamp, 'left')
        assert len(scans)-previous_scans == 1
        if result.found:
            break
    assert result.found and result.ts > 1. and result.facing == 'left'
    assert result.nametag_center == pytest.approx((62.5, 57.5), abs=1.)
    # 随后的空图绝不沿用刚才的位置作为检测结果。
    missing = detector.detect(scene(template), 6.)
    assert not missing.found and missing.feet is None


def test_zero_budget_keeps_same_frame_global_reacquisition(tmp_path, monkeypatch):
    detector, template, scans = make_detector(tmp_path, monkeypatch, budget=0)
    assert detector.detect(scene(template, 40, 50), 1.).found
    assert len(scans) >= 3


def test_frame_resize_restarts_search_in_current_image_bounds(tmp_path, monkeypatch):
    detector, template, scans = make_detector(tmp_path, monkeypatch)
    assert not detector.detect(scene(template), 1.).found
    image = np.random.default_rng(7).integers(0, 30, (80, 120, 3), dtype=np.uint8)
    image[30:45, 30:75] = template
    view = detector.detect(image, 2.)
    assert view.found and view.ts == 2.
    assert view.nametag_center == pytest.approx((52.5, 37.5), abs=1.)


def test_deferred_search_keeps_color_gate_against_same_shape_distractor(tmp_path, monkeypatch):
    detector, template, scans = make_detector(tmp_path, monkeypatch)
    # 采用灰度形状一致、HSV明显不同的模板副本，反复扩大搜索也不能放宽颜色门槛。
    template[:] = (155, 70, 25)
    template[::3, ::4] = (240, 240, 240)
    cv2.imwrite(str(tmp_path/'nametag.png'), template)
    detector = PlayerDetector(tmp_path, detector.cfg)
    clock = iter(i*.060 for i in range(100))
    monkeypatch.setattr(player, 'time', SimpleNamespace(perf_counter=lambda: next(clock)))
    wrong = template.copy()
    wrong[np.any(wrong != 240, axis=2)] = (25, 70, 155)
    image = scene(wrong, 40, 50)
    reasons = []
    for timestamp in range(1, 6):
        view = detector.detect(image, float(timestamp))
        assert not view.found and view.feet is None
        reasons.append(view.reason)
    assert 'player search deferred' in reasons
