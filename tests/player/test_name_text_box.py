"""User-marked name text keeps white plate decoration out of the glyph identity."""
import json

import cv2
import numpy as np
import pytest

from src.player.tracking.nameplate_identity import NameplateIdentity


def plate():
    # 72x20 blue plate, white text at x 18-48, white "cloud" blobs inside both ends.
    image = np.full((20, 72, 3), (160, 80, 30), np.uint8)
    cv2.putText(image, 'ABCD', (17, 15), cv2.FONT_HERSHEY_SIMPLEX, .45, (255, 255, 255), 1)
    for x in (8, 63):
        cv2.circle(image, (x, 10), 3, (255, 255, 255), -1)
    return image


def test_decoration_counts_as_ink_without_text_box():
    identity = NameplateIdentity(plate())
    x, _, w, _ = identity.rect
    assert x < 10 and x+w > 62          # both clouds swallowed into the glyph rect


def test_text_box_restricts_glyphs_to_marked_text():
    identity = NameplateIdentity(plate(), (15, 2, 42, 16))
    x, y, w, h = identity.rect
    assert 15 <= x and x+w <= 57 and identity.gray is not None


def test_text_box_outside_plate_is_rejected():
    with pytest.raises(ValueError, match='名字文字框'):
        NameplateIdentity(plate(), (70, 0, 10, 10))
