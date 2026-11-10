"""离线怪物模板与检测；合成图只用于测试，交付模板必须来自 Bundle。"""

import json
from pathlib import Path
from dataclasses import FrozenInstanceError

import cv2
import numpy as np
import pytest


def api():
    from src.perception.mobs import MobDetection, MobDetector, iou, nms
    return MobDetection, MobDetector, iou, nms


def sprite():
    rng = np.random.default_rng(43)
    image = np.zeros((48, 44, 4), np.uint8)
    image[:, :, :3] = rng.integers(0, 255, (48, 44, 3), dtype=np.uint8)
    image[3:45, 4:40, 3] = 255
    return image


def templates(tmp_path, image=None, actions=("stand",), ids=("0130100",)):
    image = sprite() if image is None else image
    for mob_id in ids:
        target = tmp_path / mob_id
        target.mkdir()
        frames = []
        for action in actions:
            cv2.imwrite(str(target / f"{action}_0.png"), image)
            frames.append({"file": f"{action}_0.png", "action": action, "frame": "0",
                           "origin": [12, 45], "size": [44, 48]})
        (target / "meta.json").write_text(json.dumps({"frames": frames}))
    return image


def paste(image, x=71, y=59, flip=False):
    frame = np.random.default_rng(20).integers(10, 80, (180, 250, 3), dtype=np.uint8)
    s = image[:, ::-1] if flip else image
    region = frame[y:y + s.shape[0], x:x + s.shape[1]]
    visible = s[:, :, 3] >= 32
    region[visible] = s[:, :, :3][visible]
    return frame


def test_detections_are_immutable_snapshots():
    Detection = api()[0]
    detection = Detection("0130100", (1, 2, 3, 4), .9, "move", 3)
    with pytest.raises(FrozenInstanceError):
        detection.score = .1


def test_alpha_match_localizes_and_preserves_input(tmp_path):
    image = templates(tmp_path)
    frame = paste(image)
    before = frame.copy()
    detector = api()[1](tmp_path, ["0130100"], {})
    found = detector.detect(frame, 4.25)
    assert len(found) == 1
    assert found[0].bbox == pytest.approx((71, 59, 44, 48), abs=1)
    assert found[0].anchor == pytest.approx((83, 104), abs=1)
    assert found[0].ts == 4.25 and found[0].score > .95
    assert np.array_equal(frame, before)
    assert detector.last_ms >= 0 and not detector.last_error


@pytest.mark.parametrize("method", ["ccorr", "ccoeff"])
def test_mirrored_origin_and_pyramid_match(tmp_path, method):
    image = templates(tmp_path)
    detector = api()[1](tmp_path, ["0130100"], {"method": method})
    found = detector.detect(paste(image, x=129, y=81, flip=True), 2)
    assert len(found) == 1
    assert found[0].bbox == pytest.approx((129, 81, 44, 48), abs=1)
    assert found[0].anchor == pytest.approx((160, 126), abs=1)


def test_ui_overlap_is_rejected(tmp_path):
    image = templates(tmp_path)
    detector = api()[1](tmp_path, ["0130100"], {"exclude": [[110, 60, 10, 5]]})
    assert detector.detect(paste(image), 1) == []


def test_random_distractors_and_black_frame_are_rejected(tmp_path):
    templates(tmp_path)
    detector = api()[1](tmp_path, ["0130100"], {})
    assert detector.detect(np.zeros((180, 250, 3), np.uint8), 0) == []
    noise = np.random.default_rng(11).integers(0, 255, (180, 250, 3), dtype=np.uint8)
    assert detector.detect(noise, 1) == []


def test_same_luminance_wrong_colors_are_rejected(tmp_path):
    image = templates(tmp_path)
    frame = paste(image)
    region = frame[59:107, 71:115]
    luminance = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)
    region[image[:, :, 3] > 0] = np.repeat(luminance[:, :, None], 3, axis=2)[image[:, :, 3] > 0]
    detector = api()[1](tmp_path, ["0130100"], {})
    assert detector.detect(frame, 1) == []


def test_local_anchor_recovers_partial_lower_occlusion(tmp_path):
    image = templates(tmp_path)
    frame = paste(image)
    frame[90:107, 71:115] = 0
    detector = api()[1](tmp_path, ["0130100"], {"match_threshold": .95})
    found = detector.detect(frame, 3)
    assert len(found) == 1
    assert found[0].bbox == pytest.approx((71, 59, 44, 48), abs=1)


def test_cross_species_and_animation_nms(tmp_path):
    image = templates(tmp_path, actions=("stand", "move", "hit1"), ids=("0130100", "0100101"))
    detector = api()[1](tmp_path, ["0130100", "0100101"], {})
    assert len(detector.detect(paste(image), 1)) == 1


@pytest.mark.parametrize("background", [90, 240])
def test_actual_bundle_species_do_not_exhaust_budget_with_duplicate_actions(background):
    ids = ["0130100", "0100101", "1210102", "1120100", "1110100"]
    frame = np.full((768, 1366, 3), background, np.uint8)
    for index, mob_id in enumerate(ids):
        image = cv2.imread(f"data/templates/mobs/{mob_id}/stand_0.png", -1)
        x, y = 250 + index * 175, 520
        h, w = image.shape[:2]
        visible = image[:, :, 3] >= 32
        frame[y:y + h, x:x + w][visible] = image[:, :, :3][visible]
    detector = api()[1](Path("data/templates/mobs"), ids, {"max_templates_per_action": 1,
                      "search_box": [0, 215, 1366, 475]})
    found = detector.detect(frame, 1)
    assert {d.mob_id for d in found} == set(ids)
    assert len(found) == 5


@pytest.mark.parametrize("background", ["shot1.png", "shot2.png"])
def test_actual_sprites_survive_high_contrast_background_candidates(background):
    ids = ["0130100", "0100101", "1210102", "1120100", "1110100"]
    image = cv2.imread(str(Path("tests/fixtures") / background))
    frame = np.tile(image, (1 + 768 // image.shape[0], 1 + 1366 // image.shape[1], 1))[:768, :1366].copy()
    for index, mob_id in enumerate(ids):
        sprite_image = cv2.imread(f"data/templates/mobs/{mob_id}/stand_0.png", -1)
        x, y = 250 + index * 175, 520
        h, w = sprite_image.shape[:2]
        visible = sprite_image[:, :, 3] >= 32
        frame[y:y + h, x:x + w][visible] = sprite_image[:, :, :3][visible]
    detector = api()[1](Path("data/templates/mobs"), ids, {"max_templates_per_action": 1,
                      "search_box": [0, 215, 1366, 475],
                      "exclude": [[0, 0, 222, 215], [0, 305, 205, 140],
                                  [0, 690, 1366, 78], [1205, 610, 161, 82], [1330, 0, 36, 36]]})
    found = detector.detect(frame, 1)
    assert {d.mob_id for d in found} == set(ids)
    assert len(found) == 5


@pytest.mark.parametrize("extra_cfg, expected", [({}, True), ({"max_animation_templates": 0}, False),
                                                   ({"animation_refine_threshold": 1.0}, False)])
def test_animation_frame_can_refine_without_full_screen_scan_for_each_frame(extra_cfg, expected):
    sprite_image = cv2.imread("data/templates/mobs/0130100/move_1.png", -1)
    frame = np.full((180, 250, 3), 90, np.uint8)
    h, w = sprite_image.shape[:2]
    visible = sprite_image[:, :, 3] >= 32
    frame[60:60 + h, 90:90 + w][visible] = sprite_image[:, :, :3][visible]
    detector = api()[1](Path("data/templates/mobs"), ["0130100"], {"max_templates_per_action": 1, **extra_cfg})
    found = detector.detect(frame, 1)
    assert bool(found) is expected
    if expected:
        assert len(found) == 1
        assert found[0].bbox == pytest.approx((90, 60, w, h), abs=1)
    assert len(detector.templates) == 8  # 粗层仍只保留每动作一个原图和镜像。


@pytest.mark.parametrize("proposal_mode", ["pyramid", "sparse_parts"])
def test_death_numbered_actions_can_be_disabled(tmp_path, proposal_mode):
    image = templates(tmp_path, actions=("die2",))
    detector = api()[1](tmp_path, ["0130100"], {"proposal_mode": proposal_mode})
    assert detector.detect(paste(image), 1)[0].action == "die2"
    assert api()[1](tmp_path, ["0130100"], {"proposal_mode": proposal_mode, "include_death": False}).detect(paste(image), 1) == []


@pytest.mark.parametrize("extra,expected", [({}, False), ({"0130100": {"move": ["3"]}}, True)])
def test_selected_animation_can_nominate_without_scanning_every_animation(extra, expected):
    image = cv2.imread("data/templates/mobs/0130100/move_3.png", -1)
    frame = np.full((180,250,3),90,np.uint8)
    h,w = image.shape[:2]
    mask = image[:,:,3] >= 32
    frame[60:60+h,90:90+w][mask] = image[:,:,:3][mask]
    cfg = {"max_templates_per_action": 1, "max_animation_templates": 0,
           "extra_coarse_frames": extra, "match_threshold": .999,
           "min_visible_fraction": .98}
    detector = api()[1](Path("data/templates/mobs"), ["0130100"], cfg)
    found = detector.detect(frame, 1.)
    assert bool(found) is expected
    if expected:
        assert len(found) == 1 and found[0].bbox == pytest.approx((90,60,w,h),abs=1)
    assert len(detector.templates) == (10 if expected else 8)


def test_only_requested_ids_are_loaded(tmp_path):
    image = templates(tmp_path, ids=("0100101",))
    detector = api()[1](tmp_path, ["0130100"], {})
    assert detector.detect(paste(image), 1) == []
    assert detector.last_error


def test_faded_death_frame_is_warning_and_live_detection_survives(tmp_path):
    image = templates(tmp_path, actions=("stand", "die1"))
    faded = np.zeros_like(image)
    faded[:, :, :3] = 120
    faded[:, :, 3] = 255
    cv2.imwrite(str(tmp_path / "0130100/die1_0.png"), faded)
    detector = api()[1](tmp_path, ["0130100"], {})
    assert not detector.last_error
    assert len(detector.asset_warnings) == 1
    assert "die1_0.png" in detector.asset_warnings[0]
    assert detector.detect(paste(image), 1)
    assert not detector.last_error


def test_unmatchable_live_frame_remains_error(tmp_path):
    image = np.full((48, 44, 4), 255, np.uint8)
    templates(tmp_path, image=image)
    detector = api()[1](tmp_path, ["0130100"], {})
    assert detector.last_error and not detector.asset_warnings


def test_corrupt_death_frame_remains_error(tmp_path):
    templates(tmp_path, actions=("stand", "die1"))
    (tmp_path / "0130100/die1_0.png").write_bytes(b"corrupt")
    detector = api()[1](tmp_path, ["0130100"], {})
    assert detector.last_error and not detector.asset_warnings


def test_invalid_assets_fail_closed(tmp_path):
    target = tmp_path / "0130100"
    target.mkdir()
    (target / "meta.json").write_text('{"frames": [{"file": "../../escape.png"}]}')
    detector = api()[1](tmp_path, ["0130100"], {})
    assert detector.detect(np.zeros((100, 100, 3), np.uint8), 1) == []
    assert detector.last_error


def test_malformed_frame_records_fail_closed(tmp_path):
    target = tmp_path / "0130100"
    target.mkdir()
    (target / "meta.json").write_text('{"frames": [null, "bad"]}')
    detector = api()[1](tmp_path, ["0130100"], {})
    assert detector.detect(np.zeros((100, 100, 3), np.uint8), 1) == []
    assert detector.last_error


def test_iou_and_nms_keep_highest_score_across_species():
    Detection, _, iou, nms = api()
    assert iou((0, 0, 10, 10), (5, 0, 10, 10)) == pytest.approx(1 / 3)
    assert iou((0, 0, 0, 10), (0, 0, 10, 10)) == 0
    low = Detection("a", (0, 0, 10, 10), .8, "stand", 1)
    high = Detection("b", (1, 0, 10, 10), .9, "hit1", 1)
    apart = Detection("a", (20, 0, 10, 10), .85, "stand", 1)
    assert nms([low, apart, high]) == [high, apart]


def test_builder_retains_actual_bundle_metadata_and_rgba(tmp_path):
    from src.mapimport.mob_templates import build_export
    source = Path("data/templates/mobs/0130100")
    shipped = json.loads((source / "meta.json").read_text(encoding="utf-8"))
    export = tmp_path / "export"
    frames = []
    for record in shipped["frames"]:
        destination = export / "sprites" / (record["source_path"] + ".png")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((source / record["file"]).read_bytes())
        frames.append({"path": record["source_path"], "action": record["action"],
                       "frame": record["frame"], "origin": record["origin"], "size": record["size"]})
    provenance = shipped["provenance"]
    manifest = {"mob_id": "0130100", "source": provenance["source"], "frames": frames,
                "sprite_report": {"bundles": provenance["bundles"], "sprites": provenance["sprites"]}}
    (export / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    build_export(export, tmp_path / "built")
    meta = json.loads((tmp_path / "built/0130100/meta.json").read_text(encoding="utf-8"))
    assert len(meta["frames"]) == 9
    assert {f["action"] for f in meta["frames"]} == {"stand", "move", "hit1", "die1"}
    assert meta["provenance"]["bundles"] and meta["provenance"]["source"]
    frame = meta["frames"][0]
    assert frame["origin"] and frame["size"] and frame["png_sha256"]
    assert cv2.imread(str(tmp_path / "built/0130100" / frame["file"]), -1).shape[2] == 4


from src.common.config import ROOT  # noqa: E402
TEMPLATES = ROOT/"data/templates/mobs"


def test_same_feet_duplicates_are_suppressed_but_stacked_mobs_kept():
    from src.perception.mobs import MobDetection, nms
    stand = MobDetection('5120001', (776., 406., 55., 57.), .9, 'stand', 0., (807., 462.))
    attack = MobDetection('5120001', (751., 383., 93., 76.), .14, 'attack1', 0., (809., 452.))   # 同一只：落脚点差 2/10px
    neighbour = MobDetection('5120001', (800., 406., 55., 57.), .8, 'stand', 0., (831., 462.))  # 挨着的另一只：差 24px
    other = MobDetection('0130100', (751., 383., 93., 76.), .5, 'stand', 0., (809., 452.))     # 别的种类不算
    assert len(nms([stand, attack], .4)) == 2                       # 只按 IoU 去不掉
    kept = nms([stand, attack, neighbour, other], .4, (12., 14.))
    assert kept == [stand, neighbour, other]


def test_actions_config_controls_loaded_templates():
    from src.common.config import load_config
    from src.perception.mobs import MobDetector
    cfg = {**load_config()['perception']['mobs'], 'exclude': []}
    default = MobDetector(TEMPLATES, ['5120001'], cfg)
    actions = {t.action for ts in default._animation_templates.values() for t in ts}
    assert 'jump' in actions and 'attack1' in actions        # 默认：跳跃（刷新后起跳）+ 攻击（会放攻击的怪）
    without = MobDetector(TEMPLATES, ['5120001'], {**cfg, 'actions': ['stand', 'move', 'hit', 'die']})
    assert not any(t.action in ('jump', 'attack1') for ts in without._animation_templates.values() for t in ts)
    assert not default.last_error and not without.last_error
