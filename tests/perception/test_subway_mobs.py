"""Real captured subway pixels: gray ghosts and a background-only region."""
from pathlib import Path

import cv2
import yaml
import numpy as np

from src.perception.mobs import MobDetector


ROOT = Path(__file__).resolve().parents[2]


def test_subway_ghosts_detected_without_background_false_positives():
    cfg = yaml.safe_load((ROOT / 'config/default.yaml').read_text(encoding='utf-8'))['perception']['mobs']
    detector = MobDetector(ROOT / 'data/templates/mobs', ['4230102', '5090000'], cfg)
    positive = cv2.imread(str(ROOT / 'tests/fixtures/subway-ghosts.png'))
    found = detector.detect(positive, 1.)
    ghosts = [d for d in found if d.mob_id == '4230102' and not d.action.startswith('die')]
    assert len(ghosts) == 3
    for expected in [(44, 10), (18, 135), (218, 157)]:
        assert any(abs(d.bbox[0] - expected[0]) <= 3 and abs(d.bbox[1] - expected[1]) <= 4 for d in ghosts)
    assert all(len(seeds) <= 2 for template, seeds, _ in detector._parts)
    assert any(seeds for template, seeds, _ in detector._parts if template.mob_id == '5090000')
    negative = cv2.imread(str(ROOT / 'tests/fixtures/subway-background.png'))
    assert detector.detect(negative, 2.) == []
    assert not detector.last_error

    # Production excludes the bottom HUD: partially visible ghosts crossing
    # that boundary remain rejected; the fully visible ghost must survive.
    perception = yaml.safe_load((ROOT / 'config/default.yaml').read_text(encoding='utf-8'))['perception']
    detector = MobDetector(ROOT / 'data/templates/mobs', ['4230102', '5090000'],
                           dict(cfg, exclude=perception['exclude']))
    frame = np.zeros((768, 1366, 3), np.uint8)
    frame[490:690, 180:480] = positive
    found = detector.detect(frame, 3.)
    assert len(found) == 1 and found[0].mob_id == '4230102'
    assert found[0].bbox[:2] == (224., 500.)
