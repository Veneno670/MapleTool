"""勋章行定位：名字被宠物名牌挡住、或施法盖住身体时，用名字正下方那一行确定位置。

勋章不唯一（很多玩家戴同款），所以它只在已锁定、且在预测位置附近时使用，永远不建立身份。

模板不用截取：读到完整名字时，从名字正下方采样，攒够后逐像素取中值。勋章底板是半透明的，
透出来的背景每帧不同，取中值后只剩勋章自己的笔画；匹配在“灰度减去模糊”的笔画图上做，
对底色的明暗不敏感。整行切成几块分别匹配，同一位置至少两块对上才算，被藤蔓、云挡住一部分仍能用。

2026-11-15 离线实验（单帧模板、四块对两块）：原来只能估计的帧里 77.8% 可测到，随机位置误报 0。
"""
from __future__ import annotations

import cv2
import numpy as np


def stroke(gray):
    source = gray.astype(np.float32)
    return source-cv2.GaussianBlur(source, (5, 5), 0)


class MedalCue:
    name = 'medal'
    SIDE, BELOW = 46, 30        # 采样带：名牌两侧各多取这么宽、名牌下沿往下这么高
    SAMPLES, MIN_GAP_S = 16, .25
    # 样本要来自多个不同位置：背景各不相同时，笔画图逐像素取中值，背景趋近 0，只剩这一行自己的笔画。
    # 底板半透明、常有藤蔓横过，所以不能用“各样本间波动小”来判断哪些像素属于勋章（实测波动处处都大）。
    MIN_PLACES, PLACE_PX = 8, 16.
    STRONG = 12.                # 中值笔画强度超过它才算这一行的像素
    CELL = (26, 9)              # 整行切成小格分别匹配：宠物名牌盖住上半、藤蔓盖住一段时，剩下的格子仍能投票
    NEED, THRESHOLD = 3, .80
    CHECK_GAP_S = .25
    MARGIN = (14., 8.)

    def __init__(self, plate_shape, name_to_feet):
        self.plate_h, self.plate_w = plate_shape
        self.name_to_feet = name_to_feet
        self.parts = None           # [(dx, dy, 模板)]：相对脚点的左上角偏移
        self.box = None
        self.absent = False         # 采样后发现名字下面没有稳定的一行：这个角色没戴勋章
        self._samples, self._places, self._last_sample = [], [], None
        self.checks = [0, 0]        # 读到名字时顺便核对：[核对次数, 对上次数]
        self.unverified = False     # 模板是从存盘读回来的，还没在本次运行里核对过
        self._last_check = None
        self.dirty = False          # 有新学到的内容待存盘

    def reset(self):
        pass                        # 学到的模板跨会话保留

    def state(self):
        if self.parts is None:
            return {}
        return {'medal_box': np.array(self.box, np.float32),
                'medal_offsets': np.array([(dx, dy) for dx, dy, _ in self.parts], np.float32),
                'medal_parts': np.stack([t for _, _, t in self.parts])}

    def load(self, data):
        if 'medal_parts' not in data:
            return
        offsets, parts = data['medal_offsets'], data['medal_parts']
        if len(offsets) != len(parts) or len(parts) < self.NEED+1 or parts.shape[1:] != (self.CELL[1], self.CELL[0]):
            return
        self.parts = [(float(dx), float(dy), t.astype(np.float32)) for (dx, dy), t in zip(offsets, parts)]
        self.box = tuple(float(v) for v in data['medal_box'])
        self.unverified = True

    # 采样带相对脚点的位置
    def _band(self, feet):
        x = int(round(feet[0]-self.name_to_feet[0]))-self.SIDE
        y = int(round(feet[1]-self.name_to_feet[1]))+self.plate_h-2
        return x, y, self.plate_w+2*self.SIDE, self.BELOW

    def learn(self, frame, gray, feet, evidence, reason, timestamp, keys, settled, world=None):
        if evidence != 'strong':
            return
        if self.parts is not None:
            # 核对已有模板不用每帧做：实机每秒约 24 帧，读到名字的帧里每 CHECK_GAP_S 核对一次就够
            if self._last_check is not None and 0 <= timestamp-self._last_check < self.CHECK_GAP_S:
                return
            self._last_check = timestamp
            found = self.locate(frame, gray, feet, (0., 0.), ())
            self.checks[0] += 1
            self.checks[1] += found is not None and abs(found[0]-feet[0]) <= 2 and abs(found[1]-feet[1]) <= 2
            # 换了勋章或摘了：对不上就重新学。从存盘读回来的模板先用少量帧核对，免得旧模板一直占着
            limit = 20 if self.unverified else 300
            if self.checks[0] >= limit:
                if self.checks[1] < self.checks[0]*.15:
                    self.parts = self.box = None
                    self._samples, self._places = [], []
                    self.dirty = True
                self.checks, self.unverified = [0, 0], False
            return
        if (self.absent or world is None
                or (self._last_sample is not None and timestamp-self._last_sample < self.MIN_GAP_S)):
            return
        x, y, w, h = self._band(feet)
        if x < 3 or y < 3 or x+w+3 > gray.shape[1] or y+h+3 > gray.shape[0]:
            return
        new_place = all(abs(world[0]-px)+abs(world[1]-py) >= self.PLACE_PX for px, py in self._places)
        if len(self._samples) >= self.SAMPLES and not new_place:
            return                  # 样本够了但位置太单一：只再收新位置的
        if new_place:
            self._places.append((float(world[0]), float(world[1])))
        self._samples.append(stroke(gray[y-3:y+h+3, x-3:x+w+3])[3:-3, 3:-3])
        self._samples = self._samples[-self.SAMPLES*2:]
        self._last_sample = timestamp
        if len(self._samples) >= self.SAMPLES and len(self._places) >= self.MIN_PLACES:
            self._build()

    def _build(self):
        stack = np.stack(self._samples)
        self._samples, self._places = [], []
        median = np.median(stack, axis=0)
        mine = np.abs(median) > self.STRONG
        # 带相对脚点的偏移（与 _band 一致）
        bx = -self.name_to_feet[0]-self.SIDE
        by = -self.name_to_feet[1]+self.plate_h-2
        cw, ch = self.CELL
        parts = []
        for y in range(0, median.shape[0]-ch+1, ch):
            for x in range(0, median.shape[1]-cw+1, cw):
                template = median[y:y+ch, x:x+cw].astype(np.float32)
                if mine[y:y+ch, x:x+cw].mean() >= .25 and float(template.std()) >= 8.:
                    parts.append((bx+x, by+y, template))
        if len(parts) < self.NEED+1:
            self.absent = True
            return
        xs, ys = [p[0] for p in parts], [p[1] for p in parts]
        self.parts, self.box = parts, (min(xs), min(ys), max(xs)+cw-min(xs), max(ys)+ch-min(ys))
        self.dirty = True

    def locate(self, frame, gray, predicted, error, blocked):
        if self.parts is None:
            return None
        rx, ry = int(np.ceil(error[0]+self.MARGIN[0])), int(np.ceil(error[1]+self.MARGIN[1]))
        fx, fy = int(round(predicted[0])), int(round(predicted[1]))
        bx, by, bw, bh = self.box
        x1, y1 = fx+int(np.floor(bx))-rx-3, fy+int(np.floor(by))-ry-3
        x2, y2 = fx+int(np.ceil(bx+bw))+rx+3, fy+int(np.ceil(by+bh))+ry+3
        if x1 < 0 or y1 < 0 or x2 > gray.shape[1] or y2 > gray.shape[0]:
            return None
        area = stroke(gray[y1:y2, x1:x2])
        count = np.zeros((2*ry+1, 2*rx+1), np.uint8)
        total = np.zeros((2*ry+1, 2*rx+1), np.float32)      # 只累计对上的格子：决定是哪个位置
        exact = np.zeros((2*ry+1, 2*rx+1), np.float32)      # 所有格子的原始得分：在那个位置附近取准确的一个像素
        kernel = np.ones((3, 3), np.uint8)
        for dx, dy, template in self.parts:
            th, tw = template.shape
            ox, oy = fx+int(round(dx))-rx-x1, fy+int(round(dy))-ry-y1
            scores = cv2.matchTemplate(area[oy:oy+th+2*ry, ox:ox+tw+2*rx], template, cv2.TM_CCOEFF_NORMED)
            scores[~np.isfinite(scores)] = -1.
            hit = cv2.dilate((scores >= self.THRESHOLD).astype(np.uint8), kernel)   # 允许各格相差 1px
            count += hit
            total += np.where(hit > 0, cv2.dilate(scores, kernel), 0.)
            exact += np.maximum(scores, 0.)
        best = count.max()
        if best < self.NEED:
            return None
        _, _, _, (px, py) = cv2.minMaxLoc(np.where(count == best, total, -1.))
        # 膨胀让峰值变成 3×3 的平台，直接取会固定偏 1px（2026-11-16 实测）；在平台内按原始得分取最高的
        y0, x0 = max(0, py-1), max(0, px-1)
        window = exact[y0:py+2, x0:px+2]
        wy, wx = np.unravel_index(int(np.argmax(window)), window.shape)
        return (float(fx+x0+wx-rx), float(fy+y0+wy-ry))
