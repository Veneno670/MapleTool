"""自身名牌分区投票与相对投影；全部使用离线合成图。"""

from dataclasses import FrozenInstanceError
import importlib
import json

import cv2
import numpy as np
import pytest


def api(module, name):
    try:
        return getattr(importlib.import_module(f"src.perception.{module}"), name)
    except ModuleNotFoundError:
        pytest.fail(f"缺少 M4 {module}.{name} 实现")


@pytest.fixture
def templates(tmp_path):
    rng = np.random.default_rng(871)
    tag = np.full((18, 48, 3), (155, 70, 25), np.uint8)
    tag[rng.random((18, 48)) > 0.7] = (240, 240, 240)
    medal = rng.integers(40, 220, (12, 72, 3), dtype=np.uint8)
    cv2.imwrite(str(tmp_path / "nametag.png"), tag)
    cv2.imwrite(str(tmp_path / "medal.png"), medal)
    return tmp_path, tag, medal


def frame():
    return np.full((240, 360, 3), 35, np.uint8)


def paste(image, template, center):
    h, w = template.shape[:2]
    x, y = int(center[0] - w / 2), int(center[1] - h / 2)
    image[y:y + h, x:x + w] = template


def detector(templates, **cfg):
    return api("player", "PlayerDetector")(templates[0], cfg)


def test_full_nametag_calibrated_feet_body_and_input_facing(templates):
    image = frame()
    paste(image, templates[1], (180, 130))
    view = detector(templates, feet_offset=[3, -9], body_size=[40, 60]).detect(image, 1.5, "left")
    assert view.found and view.nametag_center == pytest.approx((180, 130), abs=1)
    assert view.feet == pytest.approx((183, 121), abs=1)
    assert view.body_box == pytest.approx((163, 61, 40, 60), abs=1)
    assert view.facing == "left" and view.ts == 1.5 and view.votes >= 2
    assert json.loads(json.dumps(view.brief()))["found"] is True
    with pytest.raises(FrozenInstanceError):
        view.found = False


def test_partial_occlusion_recovers_center_from_uncovered_pieces(templates):
    image = frame()
    paste(image, templates[1], (180, 130))
    image[121:139, 172:188] = (70, 170, 20)
    view = detector(templates).detect(image, 2.0)
    assert view.found and view.votes >= 2
    assert view.nametag_center == pytest.approx((180, 130), abs=1)


def test_medal_only_reconstructs_nametag_and_feet(templates):
    image = frame()
    paste(image, templates[2], (180, 152))
    view = detector(templates, medal_offset=[0, 22]).detect(image, 3.0)
    assert view.found and view.nametag_center == pytest.approx((180, 130), abs=1)
    assert view.feet == pytest.approx((180, 121), abs=1)


@pytest.mark.parametrize("rails", [(159, 168, 192, 201), (154, 170, 190, 206)])
def test_medal_outer_thirds_survive_two_ladder_rails(templates, rails):
    rng = np.random.default_rng(763)
    medal = np.full((15, 106, 3), (70, 150, 100), np.uint8)
    medal[rng.random((15, 106)) > 0.72] = (240, 240, 240)
    cv2.imwrite(str(templates[0] / "medal.png"), medal)
    image = frame()
    paste(image, medal, (180, 152))
    image[144:159, rails[0]:rails[1]] = (20, 45, 45)
    image[144:159, rails[2]:rails[3]] = (20, 45, 45)
    view = detector(templates, medal_offset=[0, 22]).detect(image, 3.5)
    assert view.found and view.nametag_center == pytest.approx((180, 129.5), abs=1)


def test_two_identical_players_prefer_screen_center(templates):
    image = frame()
    paste(image, templates[1], (80, 90))
    paste(image, templates[1], (180, 130))
    view = detector(templates).detect(image, 4.0)
    assert view.found and view.nametag_center == pytest.approx((180, 130), abs=1)


def test_wrong_color_same_text_distractor_is_rejected(templates):
    image = frame()
    wrong = templates[1].copy()
    wrong[np.any(wrong != 240, axis=2)] = (25, 70, 155)
    paste(image, wrong, (180, 130))
    paste(image, templates[1], (70, 80))
    view = detector(templates).detect(image, 5.0)
    assert view.found and view.nametag_center == pytest.approx((70, 80), abs=1)


def test_global_fallback_after_center_roi_has_no_player(templates):
    image = frame()
    paste(image, templates[1], (50, 50))
    view = detector(templates, roi_half_size=[60, 40]).detect(image, 6.0)
    assert view.found and view.nametag_center == pytest.approx((50, 50), abs=1)


def test_missing_templates_return_reason_and_keep_facing(tmp_path):
    view = api("player", "PlayerDetector")(tmp_path, {}).detect(frame(), 7.0, "left")
    assert not view.found and view.reason and "template" in view.reason.lower()
    assert view.feet is None and view.nametag_center is None and view.facing == "left"


def test_no_matching_player_returns_no_geometry(templates):
    view = detector(templates).detect(frame(), 8.0, "left")
    assert not view.found and view.feet is None and view.body_box is None
    assert view.facing == "left"


def test_fragments_in_distant_players_do_not_form_consensus(templates):
    image = frame()
    tag = templates[1]
    image[61:79, 40:56] = tag[:, :16]
    image[151:169, 270:286] = tag[:, 32:48]
    view = detector(templates, min_votes=3).detect(image, 9.0)
    assert not view.found


def test_projection_literal_points_and_boxes_inverse():
    projection = api("projection", "WorldProjection")((100, 200), (500, -300), 2)
    assert projection.to_world((110, 180)) == (520, -340)
    assert projection.to_screen((520, -340)) == (110, 180)
    assert projection.box_to_world((90, 175, 20, 30)) == (480, -350, 40, 60)
    assert projection.box_to_screen((480, -350, 40, 60)) == (90, 175, 20, 30)
    with pytest.raises(FrozenInstanceError):
        projection.scale = 3


def test_projection_camera_motion_preserves_same_world_point():
    cls = api("projection", "WorldProjection")
    before = cls((100, 200), (500, 600), 1)
    after = cls((160, 140), (520, 600), 1)
    assert before.to_world((140, 230)) == (540, 630)
    assert after.to_world((180, 170)) == (540, 630)


@pytest.mark.parametrize("scale", [0, -1, float("inf"), float("nan")])
def test_projection_rejects_invalid_scale(scale):
    with pytest.raises(ValueError):
        api("projection", "WorldProjection")((0, 0), (1, 1), scale)


@pytest.mark.parametrize("point", [(float("nan"), 2), (1, float("inf")), (1,)])
def test_projection_rejects_invalid_anchors_and_points(point):
    cls = api("projection", "WorldProjection")
    with pytest.raises(ValueError):
        cls(point, (1, 1), 1)
    with pytest.raises(ValueError):
        cls((0, 0), point, 1)
    with pytest.raises(ValueError):
        cls((0, 0), (1, 1), 1).to_world(point)


def test_projection_rejects_negative_or_nonfinite_box_dimensions():
    projection = api("projection", "WorldProjection")((0, 0), (1, 1), 1)
    for box in [(0, 0, -1, 2), (0, 0, 2, float("nan")), (0, 0, 1)]:
        with pytest.raises(ValueError):
            projection.box_to_world(box)


def test_tracking_does_not_stay_locked_on_edge_player_when_self_is_centered(templates):
    # 跟丢后跟踪框锁到了左边的玩家：自身回到画面中心时必须重新选中心的名牌（design/02 §3 居中先验）。
    big = np.full((480, 800, 3), 35, np.uint8)
    paste(big, templates[1], (120, 300))
    det = detector(templates, roi_half_size=[150, 100])
    first = det.detect(big, 1.0)
    assert first.nametag_center == pytest.approx((120, 300), abs=1)     # 只有边缘玩家时照常识别
    paste(big, templates[1], (400, 300))
    view = det.detect(big, 1.1)
    assert view.nametag_center == pytest.approx((400, 300), abs=1)


def test_centered_tracking_is_kept(templates):
    big = np.full((480, 800, 3), 35, np.uint8)
    paste(big, templates[1], (420, 290))
    paste(big, templates[1], (120, 300))
    det = detector(templates)
    assert det.detect(big, 1.0).nametag_center == pytest.approx((420, 290), abs=1)
    assert det.detect(big, 1.1).nametag_center == pytest.approx((420, 290), abs=1)


# ---- 小地图身份核验（名牌屏幕位移须与黄点世界位移一致） ----

def _two(templates, me, other):
    big = np.full((480, 800, 3), 35, np.uint8)
    paste(big, templates[1], me)
    if other is not None:
        paste(big, templates[1], other)
    return big


def test_minimap_identity_rejects_lookalike_that_moves_against_minimap(templates):
    # 自己被遮住、只剩旁边的同名牌玩家：镜头里它的移动与小地图黄点不符 → 不认它。
    det = detector(templates, roi_half_size=[300, 200])
    assert det.detect(_two(templates, (400, 300), None), 1.0, world=(1000., 500.), world_trusted=True).found
    assert det.last_identity == 'verified'
    alone = np.full((480, 800, 3), 35, np.uint8)
    paste(alone, templates[1], (250, 300))           # 别人在左边 150px，自己（世界不动）不见了
    view = det.detect(alone, 1.1, world=(1000., 500.), world_trusted=True)
    assert not view.found and det.last_identity == 'rejected'


def test_minimap_identity_accepts_self_far_from_center_at_map_edge(templates):
    # 地图边缘镜头停住：自己随小地图移动走到画面边上，仍应被确认、不被居中先验拉走。
    det = detector(templates, roi_half_size=[300, 200])
    x, wx = 400., 1000.
    for k in range(12):
        image = _two(templates, (x, 300), (400, 300) if k > 6 else None)
        view = det.detect(image, 1.0 + .1*k, world=(wx, 500.), world_trusted=True)
        assert view.found and view.nametag_center[0] == pytest.approx(x, abs=1)
        x += 25; wx += 25
    assert det.last_identity == 'verified'


def test_untrusted_minimap_never_vetoes(templates):
    # 黄点低置信（可能认错黄点）时不核验：不能因为小地图错了把真正的自己否决掉。
    det = detector(templates, roi_half_size=[300, 200])
    det.detect(_two(templates, (400, 300), None), 1.0, world=(1000., 500.), world_trusted=True)
    view = det.detect(_two(templates, (400, 300), None), 1.1, world=(1300., 900.), world_trusted=False)
    assert view.found and view.nametag_center == pytest.approx((400, 300), abs=1)
    assert det.last_identity == 'unknown'


def test_stale_reference_expires_instead_of_chaining(templates):
    det = detector(templates, roi_half_size=[300, 200])
    det.detect(_two(templates, (400, 300), None), 1.0, world=(1000., 500.), world_trusted=True)
    # 2 秒后（参照已过期）世界坐标大变：重新以居中先验建立参照，而不是拿旧参照否决。
    view = det.detect(_two(templates, (400, 300), None), 3.0, world=(2000., 500.), world_trusted=True)
    assert view.found and det.last_identity == 'verified'
