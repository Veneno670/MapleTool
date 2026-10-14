"""整身外观兜底：名牌/勋章被遮挡时按帽子至名牌的身体外观重新定位（docs/design/02 §3）。"""
import math

import cv2
import numpy as np
import pytest

from src.common.config import ROOT, load_config
from src.perception.body import BodyModel, foreground_mask
from src.perception.player import PlayerDetector

TEMPLATES = ROOT / "data/templates/player"
FIX = ROOT / "tests/fixtures"
CENTERS = {"m8-body-walk0.png": (159.5, 150.5), "m8-body-walk6.png": (160.5, 150.5)}


def cfg(**body):
    c = load_config()["perception"]["player"]
    return {**c, "body": {**c.get("body", {}), **body}}


def read(name):
    return cv2.imread(str(FIX / name))


def hide_tags(image, center):
    out = image.copy()
    cx, cy = center
    out[int(cy - 10):int(cy + 30), int(cx - 60):int(cx + 60)] = (40, 60, 90)
    return out


@pytest.mark.parametrize("name", list(CENTERS))
def test_fixture_nametag_ground_truth(name):
    view = PlayerDetector(TEMPLATES, cfg(enabled=False)).detect(read(name), 0.)
    assert view.found and view.nametag_center == pytest.approx(CENTERS[name], abs=1)


def test_occluded_nametag_recovered_from_learned_body():
    image = read("m8-body-walk0.png")
    detector = PlayerDetector(TEMPLATES, cfg())
    first = detector.detect(image, 0.)
    assert first.found and first.source == "nametag" and detector.body.dynamic
    view = detector.detect(hide_tags(image, first.nametag_center), 0.1, "left")
    assert view.found and view.source == "body" and view.facing == "left"
    assert math.dist(view.nametag_center, first.nametag_center) <= 3
    dx, dy = detector.cfg["feet_offset"]
    assert view.feet == pytest.approx((view.nametag_center[0] + dx, view.nametag_center[1] + dy))


def test_body_tracks_next_walking_frame_with_tags_hidden():
    detector = PlayerDetector(TEMPLATES, cfg())
    assert detector.detect(read("m8-body-walk0.png"), 0.).found
    later = hide_tags(read("m8-body-walk6.png"), CENTERS["m8-body-walk6.png"])
    view = detector.detect(later, 0.5)
    assert view.found and view.source == "body"
    assert math.dist(view.nametag_center, CENTERS["m8-body-walk6.png"]) <= 6


def test_body_never_used_without_a_recent_confirmed_nametag():
    image = read("m8-body-walk0.png")
    detector = PlayerDetector(TEMPLATES, cfg(relock_s=2.0))
    detector.detect(image, 0.)
    hidden = hide_tags(image, CENTERS["m8-body-walk0.png"])
    assert not detector.detect(hidden, 10.).found          # 名牌太久没出现
    fresh = PlayerDetector(TEMPLATES, cfg())
    assert not fresh.detect(hidden, 0.).found               # 从未确认过自己


def test_motion_gate_rejects_lookalike_far_from_last_position():
    image = read("m8-body-walk0.png")
    detector = PlayerDetector(TEMPLATES, cfg())
    center = detector.detect(image, 0.).nametag_center
    # 同一个身体平移 120px：0.1s 内不可能走这么远，必须拒绝
    shifted = np.roll(hide_tags(image, center), 120, axis=1)
    shifted[:, :120] = (40, 60, 90)
    assert not detector.detect(shifted, 0.1).found


def test_disabled_body_keeps_old_behaviour():
    image = read("m8-body-walk0.png")
    detector = PlayerDetector(TEMPLATES, cfg(enabled=False))
    detector.detect(image, 0.)
    assert detector.body is None
    assert not detector.detect(hide_tags(image, CENTERS["m8-body-walk0.png"]), 0.1).found


def test_static_body_template_works_without_online_learning(tmp_path):
    image = read("m8-body-walk0.png")
    cx, cy = CENTERS["m8-body-walk0.png"]
    rect = (int(cx - 32), int(cy - 86), 64, 78)
    mask = foreground_mask(image, rect)
    x, y, w, h = rect
    for name in ("nametag", "medal"):
        (tmp_path / f"{name}.png").write_bytes((TEMPLATES / f"{name}.png").read_bytes())
    cv2.imwrite(str(tmp_path / "body.png"), image[y:y + h, x:x + w])
    cv2.imwrite(str(tmp_path / "body_mask.png"), mask)
    c = cfg(learn=False)
    detector = PlayerDetector(tmp_path, {**c, "body_offset": [cx - x, cy - y]})
    assert len(detector.body.static) == 2 and detector.body.static[1].name == "body.L"
    detector.detect(image, 0.)
    assert not detector.body.dynamic
    view = detector.detect(hide_tags(image, (cx, cy)), 0.1)
    assert view.found and view.source == "body" and view.votes >= 2
    assert math.dist(view.nametag_center, (cx, cy)) <= 3


def test_mirror_template_matches_turned_character():
    image = read("m8-body-walk0.png")
    cx, cy = CENTERS["m8-body-walk0.png"]
    rect = (int(cx - 32), int(cy - 86), 64, 78)
    x, y, w, h = rect
    model = BodyModel(cfg()["body"])
    model.add_static(image[y:y + h, x:x + w], foreground_mask(image, rect), (cx - x, cy - y))
    turned = cv2.flip(image, 1)
    gray = cv2.cvtColor(turned, cv2.COLOR_BGR2GRAY)
    expected = (image.shape[1] - cx, cy)
    match = model.detect(turned, gray, expected, (8, 8))
    assert match is not None and match.template == "body.L"
    assert math.dist(match.center, expected) <= 2


def test_learn_skips_degenerate_masks_and_caps_templates():
    model = BodyModel({"learn_interval_s": 0, "max_dynamic": 2, "learn_similar": 2})
    flat = np.full((300, 300, 3), 90, np.uint8)
    assert not model.learn(flat, (150, 200), 0.)            # 纯色区域抠不出人物
    image = read("m8-body-walk0.png")
    for i in range(5):
        model.learn(image, CENTERS["m8-body-walk0.png"], float(i))
    assert len(model.dynamic) == 4                           # 2 对（含镜像）
    assert {t.ts for t in model.dynamic} == {3.0, 4.0}
