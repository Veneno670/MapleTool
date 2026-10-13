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
        values = self._fixed_values(mask)
        if values is None:
            values = self._compact_values(mask)
        if values is None:
            return None
        current, maximum = values
        return (current, maximum) if maximum > 0 and 0 <= current <= maximum else None

    def _fixed_values(self, mask):
        """保留原四位固定槽位和前导空格格式。"""
        r = self.reference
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
        return values

    def _compact_values(self, mask):
        """真实HUD短数字左对齐，斜杠和最大值随当前位数前移；逐像素核对。"""
        r = self.reference
        step, width, start = r['digit_step'], r['digit_width'], r['current_start']
        gap = r['maximum_start']-start-4*step
        # 无损HUD中的斜杠为7像素反对角线，右侧留1列；不模糊匹配或推测缺字。
        slash = np.pad(np.fliplr(np.eye(7, dtype=bool)), ((0, 0), (0, 1)))
        if gap != slash.shape[1]:
            return None
        for count in range(1, 4):
            end = start+count*step
            if not np.array_equal(mask[:, end:end+gap], slash):
                continue
            values = []
            for offset, digits in ((start, count), (end+gap, 4)):
                chars = []
                ended = False
                for i in range(digits):
                    glyph = mask[:, offset+i*step:offset+i*step+width]
                    if not glyph.any():
                        ended = True
                        continue
                    matches = [c for c, template in self.glyphs.items()
                               if np.array_equal(glyph, template)]
                    if ended or len(matches) != 1:
                        return None
                    chars.append(matches[0])
                if not chars or (offset == start and len(chars) != count):
                    return None
                values.append(int(''.join(chars)))
            return values
        return None

    def read(self, image):
        if image is None:
            return None
        x, y, w, h = self.crop
        return self.read_crop(image[y:y+h, x:x+w])
