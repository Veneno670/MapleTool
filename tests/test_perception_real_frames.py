from pathlib import Path
import cv2
import pytest
from src.common.config import ROOT, load_config
from src.perception.player import PlayerDetector
from src.perception.mobs import MobDetector, iou

# M4 legacy nameplate/medal geometry fixture; joint identity has its own suite.
LEGACY_PLAYER = ROOT/"tests/fixtures/player_legacy"


@pytest.mark.parametrize("file,feet", [
    ("m4-player-standing.png", (72.5,81)),
    ("m4-player-pets.png", (92,81)),
    ("m4-player-rope.png", (92,81)),
    ("m4-player-pillar.png", (93,73)),
])
def test_real_name_medal_and_pet_overlap_fixture(file, feet):
    detector = PlayerDetector(LEGACY_PLAYER, {**load_config()["perception"]["player"],
                                              "joint_identity": False})
    image = cv2.imread(str(ROOT/"tests/fixtures"/file))
    view = detector.detect(image, 1., "left")
    assert view.found and view.feet == pytest.approx(feet, abs=4)
    assert view.votes >= 2 and view.facing == "left"


@pytest.mark.parametrize("file,mob_id,bbox", [
    ("m4-mob-green.png", "1110100", (48,40,56,52)),
    ("m4-mob-purple.png", "1120100", (45,28,62,69)),
])
def test_real_other_map_species_at_native_scale(file, mob_id, bbox):
    image = cv2.imread(str(ROOT/"tests/fixtures"/file))
    cfg = {**load_config()["perception"]["mobs"], "exclude": [],
           "search_box": [0,0,image.shape[1],image.shape[0]]}
    detector = MobDetector(ROOT/"data/templates/mobs", [mob_id], cfg)
    detections = detector.detect(image, 1.)
    assert not detector.last_error
    assert any(d.mob_id == mob_id and iou(d.bbox, bbox) >= .8 for d in detections)


def test_real_empty_city_background_does_not_become_an_orange_mushroom():
    image = cv2.imread(str(ROOT/"tests/fixtures/m4-empty-city.png"))
    cfg = {**load_config()["perception"]["mobs"], "exclude": [],
           "search_box": [0,0,image.shape[1],image.shape[0]]}
    ids = ["0130100","0100101","1110100","1120100","1210102"]
    detector = MobDetector(ROOT/"data/templates/mobs", ids, cfg)
    assert detector.detect(image, 1.) == []
    assert not detector.last_error


@pytest.mark.parametrize("file", ["m4-tree-parts.png", "m4-orange-pillar.png",
                                 "m4-orange-clipped.png", "m4-snail-clipped.png"])
def test_real_parts_recover_occlusion_and_preserve_amodal_clipped_boxes(file):
    import json
    annotation = json.loads((ROOT/"tests/fixtures/m4-annotations.json").read_text(encoding="utf-8"))[file]
    image = cv2.imread(str(ROOT/"tests/fixtures"/file))
    before = image.copy()
    cfg = {**load_config()["perception"]["mobs"], "exclude": [],
           "search_box": [0, 0, image.shape[1], image.shape[0]]}
    detector = MobDetector(ROOT/"data/templates/mobs", [annotation["mob_id"]], cfg)
    found = detector.detect(image, 1.)
    assert any(iou(d.bbox, annotation["bbox"]) >= .5 for d in found)
    assert (image == before).all() and not detector.last_error
    # 完整反推框即便只有一部分跨UI，也必须排除。
    x, y, w, h = annotation["bbox"]
    detector.cfg["exclude"] = [[max(0, x), max(0, y), w, h]]
    assert not any(iou(d.bbox, annotation["bbox"]) >= .5 for d in detector.detect(image, 2.))


def test_wgc_strided_client_crop_matches_png_without_mutating_capture_buffer():
    import numpy as np
    image = cv2.imread(str(ROOT/"tests/fixtures/m4-tree-parts.png"))
    h, w = image.shape[:2]
    raw = np.zeros((h+12, w+16, 4), np.uint8)
    raw[5:5+h, 7:7+w, :3] = image
    crop = raw[5:5+h, 7:7+w]
    assert not crop.flags.c_contiguous
    before = raw.copy()
    cfg = {**load_config()["perception"]["mobs"], "exclude": [], "search_box": [0, 0, w, h]}
    detector = MobDetector(ROOT/"data/templates/mobs", ["0130100"], cfg)
    assert detector.detect(crop, 1.) == detector.detect(image, 1.)
    assert np.array_equal(raw, before)
