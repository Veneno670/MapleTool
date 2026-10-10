from pathlib import Path
import cv2
import pytest
from src.common.config import ROOT, load_config
from src.perception.player import PlayerDetector
from src.perception.mobs import MobDetector, iou


@pytest.mark.parametrize("file,feet", [
    ("m4-player-standing.png", (72.5,81)),
    ("m4-player-pets.png", (92,81)),
    ("m4-player-rope.png", (92,81)),
    ("m4-player-pillar.png", (93,73)),
])
def test_real_name_medal_and_pet_overlap_fixture(file, feet):
    detector = PlayerDetector(ROOT/"data/templates/player", load_config()["perception"]["player"])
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
