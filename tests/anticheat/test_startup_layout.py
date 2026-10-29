"""Announcement admission must distinguish a panel from blue map scenery."""
from pathlib import Path

import cv2
import numpy as np
import pytest

from src.anticheat.tracker.startup_layout import BlueWindowDetector
from src.anticheat.tracker.startup_acquisition import LayoutCore

FIX = Path(__file__).resolve().parents[1] / 'fixtures' / 'm6'


def test_sky_and_floating_rocks_do_not_announce_lie_detector():
    frame = cv2.imread(str(FIX / 'sky_false_notice.png'))
    assert frame is not None
    assert BlueWindowDetector().detect(frame).phase == 'none'
    assert LayoutCore().startup_probe(frame, 0).phase == 'none'


@pytest.mark.parametrize('scale', [0.75, 1., 1.5])
@pytest.mark.parametrize('position', [(30, 40), (500, 200)])
def test_complete_blue_notice_is_recognized_at_different_positions(scale, position):
    # A solid blue panel with three aligned square rock illustrations.
    frame = np.zeros((768, 1366, 3), np.uint8)
    x, y = position
    cv2.rectangle(frame, (x, y), (x+420, y+300), (180, 90, 30), -1)
    for dx in (40, 170, 300):
        cv2.rectangle(frame, (x+dx, y+180), (x+dx+80, y+260), (50, 100, 150), -1)
    frame = cv2.resize(frame, None, fx=scale, fy=scale)
    result = BlueWindowDetector().detect(frame)
    assert result.phase == 'announcement'
    assert result.profile == 'blue_v1'


def test_legacy_gray_announcement_is_still_admitted():
    frame = cv2.imread(str(FIX / 'dialog.jpg'))
    assert frame is not None
    result = LayoutCore().startup_probe(frame, 0)
    assert result.phase == 'announcement'
    assert result.profile == 'legacy_gray'
