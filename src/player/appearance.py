"""在线外观学习（06A §9）：只在身份明确、画面可靠时补充整身弱证据。

门禁必须同时满足：本帧接受的是强簇且身份 LOCKED（非 AMBIGUOUS）；自己脚底周围没有他人区域、
门控内没有第二个簇；不在脱困接管/暂停；距上次学习 ≥ ``learn_interval_s``。
前景用 ``templates.foreground_mask`` 分割；前景贴住左右边界（可能与他人重叠）时放弃本次学习。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

import cv2
import numpy as np

from src.player.templates import foreground_mask


@dataclass(frozen=True)
class LearnedTemplate:
    image: np.ndarray
    mask: np.ndarray
    offset: tuple          # 整身裁剪左上角 → 名牌中心
    facing: str = 'right'
    ts: float = 0.0

    def brief(self) -> dict:
        return {'offset': [round(self.offset[0], 2), round(self.offset[1], 2)],
                'facing': self.facing, 'ts': round(self.ts, 3)}


class Appearance:
    """在线整身模板集合；只由 ``SelfTracker`` 在门禁通过后写入。"""

    def __init__(self, params, templates):
        self.params = params
        self.templates = templates
        self.learned: list[LearnedTemplate] = []
        self._last_learn = None
        self.skipped = 0        # 诊断：被门禁拒绝的次数

    def reset(self) -> None:
        self.learned.clear()
        self._last_learn = None
        self.skipped = 0

    @property
    def enabled(self) -> bool:
        return bool(self.params.learn_enabled) and self.templates.body is not None

    def templates_for_match(self):
        """给 ``EvidenceExtractor`` 用的在线模板：((image, mask, offset, facing), ...)。"""
        return tuple((item.image, item.mask, item.offset, item.facing) for item in self.learned)

    def _similar(self, mask: np.ndarray, image: np.ndarray) -> int | None:
        """与已有模板比对（带掩码平方差）；返回相似模板下标，没有则 None。"""
        for index, item in enumerate(self.learned):
            if item.mask.shape != mask.shape or item.image.shape != image.shape:
                continue
            response = cv2.matchTemplate(item.image, image, cv2.TM_SQDIFF, mask=mask)
            error = float(response[0, 0])
            count = int(np.count_nonzero(mask))
            if count <= 0:
                continue
            score = 1. - math.sqrt(max(0., error) / (count * 3 * 255. * 255.))
            if score >= self.params.learn_similar:
                return index
        return None

    def maybe_learn(self, frame: np.ndarray, feet_screen, nametag_center, ts: float, *,
                    identity: str, evidence: str, mode: str, others=(), clusters=0) -> bool:
        """门禁通过时写入一张在线模板；返回是否真的写了。"""
        if not self.enabled:
            self.skipped += 1
            return False
        if evidence != 'strong' or identity != 'locked':
            self.skipped += 1
            return False
        if mode in ('recovering', 'paused'):
            self.skipped += 1
            return False
        if clusters > 1:
            self.skipped += 1
            return False
        if feet_screen is None or nametag_center is None:
            self.skipped += 1
            return False
        for region in others or ():
            if math.dist(feet_screen, (region.x, region.y)) <= self.params.learn_isolation_px:
                self.skipped += 1
                return False
        if self._last_learn is not None and ts - self._last_learn < self.params.learn_interval_s:
            self.skipped += 1
            return False
        rect = self.learn_rect(nametag_center, frame.shape)
        if rect is None:
            self.skipped += 1
            return False
        try:
            mask = foreground_mask(frame, rect)
        except ValueError:
            self.skipped += 1
            return False
        if np.count_nonzero(mask) < mask.size * .1:
            self.skipped += 1
            return False
        if np.count_nonzero(mask[:, 0]) and np.count_nonzero(mask[:, -1]):
            # 前景同时贴住左右边界：可能是两个人拼在一起，放弃本次学习
            self.skipped += 1
            return False
        x, y, width, height = rect
        image = frame[y:y + height, x:x + width].copy()
        offset = (nametag_center[0] - x, nametag_center[1] - y)
        self._prune(ts)
        similar = self._similar(mask, image)
        if similar is not None:
            # 同一姿势只刷新时间，常用模板不会因为 TTL 被淘汰
            self.learned[similar] = replace(self.learned[similar], ts=ts)
            self._last_learn = ts
            return True
        self.learned.append(LearnedTemplate(image, mask, offset, 'right', ts))
        self._last_learn = ts
        while len(self.learned) > self.params.learn_max_templates:
            self.learned.pop(0)
        return True

    def learn_rect(self, nametag_center, frame_shape) -> tuple | None:
        """学习区域：静态整身模板的尺寸，以名牌中心为基准；没有静态模板就不学。"""
        if self.templates.body is None or self.templates.body_offset is None:
            return None
        height, width = self.templates.body.shape[:2]
        offset = self.templates.body_offset
        left = int(round(nametag_center[0] - offset[0]))
        top = int(round(nametag_center[1] - offset[1]))
        if left < 0 or top < 0 or left + width > frame_shape[1] or top + height > frame_shape[0]:
            return None
        return (left, top, width, height)

    def _prune(self, ts: float) -> None:
        ttl = self.params.learn_ttl_s
        self.learned = [item for item in self.learned if ts - item.ts <= ttl]
