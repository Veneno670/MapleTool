"""HP 数字位数变化的真实 HUD 回归；保留逐像素精确匹配。"""
import json

import cv2
import numpy as np
import pytest

from src.common.config import ROOT, load_config
from src.combat.health import HealthReader


def compact_hud(current, maximum=1344):
    cfg = load_config()
    ref = json.loads((ROOT/cfg['combat']['hp_glyphs']).read_text(encoding='utf-8'))
    real = cv2.imread(str(ROOT/'tests/fixtures/m5-hp-982.png'))
    image = np.zeros_like(real)
    current, maximum = str(current), str(maximum)
    step, start = ref['digit_step'], ref['current_start']
    end = start+len(current)*step
    gap = ref['maximum_start']-start-4*step
    image[:, end:end+gap] = real[:, 21:29]
    for offset, text in ((start, current), (end+gap, maximum)):
        for i, char in enumerate(text):
            image[:, offset+i*step:offset+i*step+ref['digit_width']] = (
                np.array(ref['glyphs'][char], np.uint8)[..., None]*255)
    return image


def test_hp_reader_real_compact_hud_after_crossing_1000():
    image = cv2.imread(str(ROOT/'tests/fixtures/m5-hp-982.png'))
    assert HealthReader(load_config()).read_crop(image) == (982, 1344)


@pytest.mark.parametrize('current', [0, 9, 87, 982, 1001])
def test_hp_reader_compact_current_digit_counts(current):
    assert HealthReader(load_config()).read_crop(compact_hud(current)) == (current, 1344)


def test_hp_reader_compact_unknown_digit_is_not_accepted():
    image = compact_hud(982)
    image[0, 3] = 255-image[0, 3]
    assert HealthReader(load_config()).read_crop(image) is None


def test_hp_reader_compact_invalid_separator_is_not_accepted():
    image = compact_hud(982)
    image[:, 21:29] = 0
    assert HealthReader(load_config()).read_crop(image) is None


def test_hp_reader_compact_invalid_health_range_is_not_accepted():
    assert HealthReader(load_config()).read_crop(compact_hud(982, 900)) is None
