"""M5 只读 HUD HP；使用已保存的数字字形，未识别绝不猜测血量。"""
import json
import numpy as np

from src.common.config import ROOT


class HealthReader:
    def __init__(self, cfg):
        self.crop = tuple(cfg['combat']['hp_crop'])
        self.reference = json.loads((ROOT/cfg['combat']['hp_glyphs']).read_text(encoding='utf-8'))
        self.glyphs = {char: np.array(mask, bool) for char, mask in self.reference['glyphs'].items()}

    def read_crop(self, image):
        if image is None or image.shape != (self.crop[3], self.crop[2], 3):
            return None
        r = self.reference
        mask = image.min(axis=2) > r['threshold']
        values = []
        for start in (r['current_start'], r['maximum_start']):
            chars = []
            for i in range(4):
                x = start+i*r['digit_step']
                glyph = mask[:, x:x+r['digit_width']]
                if not glyph.any() and not chars:
                    continue
                matches = [char for char, template in self.glyphs.items() if np.array_equal(glyph, template)]
                if len(matches) != 1:
                    return None
                chars.append(matches[0])
            if not chars:
                return None
            values.append(int(''.join(chars)))
        current, maximum = values
        return (current, maximum) if maximum > 0 and 0 <= current <= maximum else None

    def read(self, image):
        if image is None:
            return None
        x, y, w, h = self.crop
        return self.read_crop(image[y:y+h, x:x+w])
