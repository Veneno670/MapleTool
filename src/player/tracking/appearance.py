"""外貌定位：名字和勋章行都看不到时（被地图前景挡住），靠人物头部外观确定位置。

只在已锁定、预测位置附近使用，不建立身份。起始样本是用户截的帽子/头部特征（带掩膜）；
读到完整名字且不在施法时，从同一位置自动补充新姿势的样本（走路、转身时头部外观略有不同）。
施法时身体被特效盖住，这条线索本来就用不上，由名字、勋章行和原地保持负责。
"""
from __future__ import annotations

import cv2
import numpy as np


class AppearanceCue:
    name = 'appearance'
    THRESHOLD = .82          # 掩膜内归一化相关
    NOVEL = (.55, .80)       # 读到名字时：现有样本在真实位置的最好得分落在这个区间，才算“新姿势”收下
    MAX_SAMPLES = 6          # 每个朝向最多留这么多张自动样本
    CAST_GUARD_S = .7        # 松开攻击键后这么久内不采样（特效还在）
    MARGIN = (10., 8.)
    LEARN_GAP_S = .25

    def __init__(self, feature_bgr, mask, offset, facing):
        """offset: 特征框左上角相对脚点的偏移（按截取时的朝向）；另一朝向按脚点左右镜像。"""
        mask = (mask > 0).astype(np.uint8)
        h, w = feature_bgr.shape[:2]
        right = facing == 'right'
        flipped, fmask = cv2.flip(feature_bgr, 1), cv2.flip(mask, 1)
        mirrored = (-(offset[0]+w), offset[1])
        # 每个朝向：偏移、掩膜、样本列表（第一张是手截的）
        self.sides = {
            'right': dict(offset=offset if right else mirrored, mask=mask if right else fmask,
                          samples=[self._gray(feature_bgr if right else flipped)]),
            'left': dict(offset=mirrored if right else offset, mask=fmask if right else mask,
                         samples=[self._gray(flipped if right else feature_bgr)]),
        }
        self.size = (w, h)
        self._last_attack = self._last_learn = None
        self.dirty = False

    def state(self):
        out = {}
        for name, side in self.sides.items():
            out[f'appearance_{name}_offset'] = np.array(side['offset'], np.float32)
            if len(side['samples']) > 1:
                out[f'appearance_{name}_samples'] = np.stack(side['samples'][1:])
        return out

    def load(self, data):
        w, h = self.size
        for name, side in self.sides.items():
            key = f'appearance_{name}_offset'
            # 只接受离标定位置不远的修正值；手截模板换过尺寸时旧样本作废
            if key in data and np.abs(np.array(data[key])-np.array(side['offset'])).max() <= 12:
                side['offset'] = (float(data[key][0]), float(data[key][1]))
            key = f'appearance_{name}_samples'
            if key in data and data[key].ndim == 3 and data[key].shape[1:] == (h, w):
                side['samples'] += [sample.astype(np.uint8) for sample in data[key][-self.MAX_SAMPLES:]]

    @staticmethod
    def _gray(image):
        return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image

    def reset(self):
        self._last_attack = self._last_learn = None

    def side_scores(self, gray, feet, radius=2):
        """朝向判断用（11-28）：脚点处朝左、朝右各自的得分；超出画面的一边为 None。

        只用手截样本和它的镜像：自动样本按“哪边分高”收进去，收错边不影响定位（两边偏移只差几像素），
        却会让朝向判反。"""
        return {name: self._score_at(gray, feet, side, radius, side['samples'][:1])
                for name, side in self.sides.items()}

    def _score_at(self, gray, feet, side, radius=1, samples=None):
        w, h = self.size
        x, y = int(round(feet[0]+side['offset'][0]))-radius, int(round(feet[1]+side['offset'][1]))-radius
        if x < 0 or y < 0 or x+w+2*radius > gray.shape[1] or y+h+2*radius > gray.shape[0]:
            return None
        area = gray[y:y+h+2*radius, x:x+w+2*radius]
        best = -1.
        for sample in side['samples'] if samples is None else samples:
            scores = cv2.matchTemplate(area, sample, cv2.TM_CCOEFF_NORMED, mask=side['mask'])
            scores[~np.isfinite(scores)] = -1.
            best = max(best, float(scores.max()))
        return best

    def learn(self, frame, gray, feet, evidence, reason, timestamp, keys, settled, world=None):
        if 'attack' in keys:
            self._last_attack = timestamp
        if evidence != 'strong' or (self._last_attack is not None and timestamp-self._last_attack < self.CAST_GUARD_S):
            return
        if self._last_learn is not None and 0 <= timestamp-self._last_learn < self.LEARN_GAP_S:
            return          # 校正偏移、收新样本不用每帧做
        self._last_learn = timestamp
        self._calibrate(gray, feet)
        scored = {name: self._score_at(gray, feet, side) for name, side in self.sides.items()}
        scored = {k: v for k, v in scored.items() if v is not None}
        if not scored:
            return
        name = max(scored, key=scored.get)
        if not self.NOVEL[0] <= scored[name] < self.NOVEL[1]:
            return          # 已经认得出（不用收），或差太多（多半被宠物、特效挡着，收了会学坏）
        side = self.sides[name]
        w, h = self.size
        x, y = int(round(feet[0]+side['offset'][0])), int(round(feet[1]+side['offset'][1]))
        side['samples'].append(gray[y:y+h, x:x+w].copy())
        if len(side['samples']) > 1+self.MAX_SAMPLES:
            del side['samples'][1]      # 手截的那张永远保留，自动样本先进先出
        self.dirty = True

    def _calibrate(self, gray, feet, radius=8):
        """读到名字时核对每个朝向的特征框位置。

        另一朝向的偏移起初按脚点左右镜像推出，但游戏翻转贴图的轴不一定正好在标定的脚点上
        （2026-11-16 素材：朝左时固定差 6px）。认得很清楚（≥0.9）的帧里量出实际偏差，攒够后修正。
        """
        w, h = self.size
        for side in self.sides.values():
            x, y = int(round(feet[0]+side['offset'][0]))-radius, int(round(feet[1]+side['offset'][1]))-radius
            if x < 0 or y < 0 or x+w+2*radius > gray.shape[1] or y+h+2*radius > gray.shape[0]:
                continue
            scores = cv2.matchTemplate(gray[y:y+h+2*radius, x:x+w+2*radius], side['samples'][0],
                                       cv2.TM_CCOEFF_NORMED, mask=side['mask'])
            scores[~np.isfinite(scores)] = -1.
            _, score, _, (px, py) = cv2.minMaxLoc(scores)
            if score < .9:
                continue
            deltas = side.setdefault('deltas', [])
            deltas.append((px-radius, py-radius))
            if len(deltas) >= 12:
                dx, dy = (int(round(float(np.median([d[i] for d in deltas])))) for i in (0, 1))
                if dx or dy:
                    side['offset'] = (side['offset'][0]+dx, side['offset'][1]+dy)
                    self.dirty = True
                deltas.clear()

    def locate(self, frame, gray, predicted, error, blocked):
        w, h = self.size
        rx, ry = int(np.ceil(error[0]+self.MARGIN[0])), int(np.ceil(error[1]+self.MARGIN[1]))
        best = None
        for side in self.sides.values():
            ox, oy = int(round(predicted[0]+side['offset'][0])), int(round(predicted[1]+side['offset'][1]))
            x1, y1, x2, y2 = ox-rx, oy-ry, ox+w+rx, oy+h+ry
            if x1 < 0 or y1 < 0 or x2 > gray.shape[1] or y2 > gray.shape[0]:
                continue
            area = gray[y1:y2, x1:x2]
            for sample in side['samples']:
                scores = cv2.matchTemplate(area, sample, cv2.TM_CCOEFF_NORMED, mask=side['mask'])
                scores[~np.isfinite(scores)] = -1.
                _, score, _, (px, py) = cv2.minMaxLoc(scores)
                if score >= self.THRESHOLD and (best is None or score > best[0]):
                    best = (score, x1+px-side['offset'][0], y1+py-side['offset'][1])
        return None if best is None else (float(best[1]), float(best[2]))
