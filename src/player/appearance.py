"""在线外观学习：补充施法、走路等姿势下的整身弱证据（06A §9）。

门禁必须**全部**满足才写入：本帧接受的是强簇且身份锁定（非歧义）、附近没有任何他人区域、
门控内没有第二个簇、不在脱困/暂停中、距上次学习够久。遮挡、重叠、冲突时学进去的别人身体、
宠物或技能特效，会让后面越跟越错，所以宁可不学。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

from src.player.evidence import mirrored_pair
from src.player.templates import foreground_mask


@dataclass
class _Learned:
    image: np.ndarray
    mask: np.ndarray
    d: tuple[float, float]
    ts: float
    pair: list
    hit_ts: float = float('-inf')     # 最近一次在跟踪中命中的时间；命中过的优先匹配


class Appearance:
    def __init__(self, params, extractor):
        self.p, self.extractor = params, extractor
        self._items: list[_Learned] = []
        self._last_ts = None

    def reset(self):
        self._items, self._last_ts = [], None

    def __len__(self):
        return len(self._items)

    def templates(self, ts: float):
        """仍在存活期内的学习模板，每项是 (原图, 镜像) 一对；最近命中过的排在前面。"""
        self._items = [i for i in self._items if ts-i.ts <= self.p.learn_ttl_s]
        hit = getattr(self.extractor, 'learned_hit', None)
        if hit is not None:
            for item in self._items:
                if item.pair is hit:
                    item.hit_ts = ts
            self.extractor.learned_hit = None
        return [i.pair for i in sorted(self._items, key=lambda i: -i.hit_ts)]

    def gate(self, decision, mode: str, regions, feet, ts: float) -> str | None:
        """返回不学习的原因；``None`` 表示门禁全部通过。"""
        p = self.p
        if not p.learn_enabled:
            return 'disabled'
        if decision.level != 'strong' or decision.identity != 'locked' or decision.ambiguous:
            return 'not_strong_locked'
        if mode in ('recovering', 'paused'):
            return 'mode'
        if not decision.alone:
            return 'second_cluster'
        if any(math.dist((r.x, r.y), feet) <= p.learn_isolation_px for r in regions):
            return 'others_nearby'
        if self._last_ts is not None and ts-self._last_ts < p.learn_interval_s:
            return 'interval'
        return None

    def _box(self, feet, shape):
        box = self.extractor.body_box(feet)
        if box is None:
            w, h = self.p.learn_body_size
            box = (feet[0]-w/2, feet[1]-h, w, h)
        x, y, w, h = (int(round(v)) for v in box)
        H, W = shape[:2]
        if x < 0 or y < 0 or x+w > W or y+h > H:
            return None
        return x, y, w, h

    def learn(self, frame: np.ndarray, feet, ts: float) -> str:
        # 失败的尝试也计入间隔：前景分割较慢，不能每帧重试
        self._last_ts = ts
        box = self._box(feet, frame.shape)
        if box is None:
            return 'out_of_frame'
        x, y, w, h = box
        mask = foreground_mask(frame, box)
        if np.count_nonzero(mask) < mask.size*.1:
            return 'no_foreground'
        if mask[:, 0].any() and mask[:, -1].any():
            # 前景同时贴住左右边界：多半和别人/宠物连在一起
            return 'touches_both_sides'
        image = frame[y:y+h, x:x+w].astype(np.float32)
        # 学到的整身同样去掉名牌/称号：外观学习只补身体姿势，不重复名字证据
        m = (self.extractor.strip_tags(mask, (feet[0]-x, feet[1]-y)) > 0).astype(np.uint8)
        if np.count_nonzero(m) < m.size*.1:
            return 'no_foreground'
        for item in self._items:
            if item.image.shape == image.shape:
                score = cv2.matchTemplate(image, item.image, cv2.TM_CCOEFF_NORMED, mask=item.mask)
                value = float(np.nan_to_num(score, nan=-1.)[0, 0])
                if value >= self.p.learn_similar:
                    item.ts = ts       # 已有相似外观：只刷新时间
                    return 'refreshed'
        d = (feet[0]-x, feet[1]-y)
        pair = mirrored_pair('body', image, m, d, self.p.body_score, tag=f'learned{len(self._items)}_')
        self._items.append(_Learned(image, m, d, ts, pair))
        if len(self._items) > self.p.learn_max_templates:
            self._items.sort(key=lambda i: i.ts)
            self._items = self._items[-self.p.learn_max_templates:]
        return 'learned'
