"""单帧视觉证据提取（06A §5）：名牌（整牌/分段）、勋章、帽子、整身，聚成候选簇。

坐标系一律是**脚底屏幕坐标**：每种证据先按模板偏移反推出名牌中心，再加 ``feet_offset`` 换成
脚底，之后才聚类与比较。强证据只有一种：整张名牌在原尺度匹配，且分数以字形区域为主、
底板颜色一致、搜索区域内没有分数相近的第二峰（别人的名字文字不同，必须拿低分）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

# 分段弱证据：只跳过几乎没有字形的段（不到字形像素的这个比例），避免拿 1~2 个像素当证据
PART_MIN_GLYPH_SHARE = 0.1
# 匹配分数的归一化基准：8 位三通道的最大平方差
SCORE_BASE = 3 * 255.0 * 255.0

LEVELS = ('name_full', 'name_part', 'medal', 'hat', 'body')
WEAK_LEVELS = ('name_part', 'medal', 'hat', 'body')


@dataclass(frozen=True)
class Evidence:
    """一条视觉证据：种类、脚底屏幕坐标、分数与来源框。"""

    kind: str
    feet: tuple
    score: float
    box: tuple | None = None
    detail: dict = field(default_factory=dict)

    def brief(self) -> dict:
        return {'kind': self.kind, 'feet': [round(v, 2) for v in self.feet],
                'score': round(self.score, 4),
                'box': None if self.box is None else [round(v, 2) for v in self.box]}


@dataclass(frozen=True)
class Cluster:
    """同一帧里指向同一个脚底的多条证据；``strong`` 只由整牌证据决定。"""

    feet: tuple
    kinds: tuple
    name_parts: int
    score: float
    evidences: tuple = ()
    nametag_box: tuple | None = None
    body_box: tuple | None = None
    detected_ts: float = 0.0       # 产生这条簇的帧时间；跨帧缓存必须靠它区分新旧

    @property
    def strong(self) -> bool:
        return 'name_full' in self.kinds

    @property
    def weak(self) -> bool:
        """不含整牌，但至少两种证据（或两段名字 + 另一种）指向同一位置。"""
        if self.strong:
            return False
        if len(self.kinds) >= 2:
            return True
        return self.name_parts >= 2 and any(kind != 'name_part' for kind in self.kinds)

    @property
    def valid(self) -> bool:
        return self.strong or self.weak

    def brief(self) -> dict:
        return {'feet': [round(v, 2) for v in self.feet], 'kinds': list(self.kinds),
                'name_parts': self.name_parts, 'score': round(self.score, 4),
                'strong': self.strong, 'weak': self.weak}


def _score(ssd: float, count: int) -> float:
    """带掩码的平方差 → 0~1 相似度（与像素数无关，避免大模板天然占优）。"""
    if count <= 0:
        return 0.
    return 1. - math.sqrt(max(0., ssd) / (count * SCORE_BASE))


def _region(frame, region) -> tuple[int, int, int, int]:
    height, width = frame.shape[:2]
    x0, y0, x1, y1 = (int(round(v)) for v in region)
    return max(0, x0), max(0, y0), min(width, x1), min(height, y1)


class EvidenceExtractor:
    """在给定屏幕区域内提取证据并聚成候选簇；无状态（模板由 ``PlayerTemplates`` 持有）。"""

    def __init__(self, templates, params, *, learned_body=None):
        self.templates = templates
        self.params = params
        # 在线外观模板由 appearance 提供：((image, mask, offset, facing), ...)
        self.learned_body = learned_body or ()

    # ---- 对外 ----
    def clusters(self, frame: np.ndarray, region, levels=LEVELS) -> list[Cluster]:
        """区域内所有证据 → 候选簇（只有强簇或弱簇会保留）。"""
        evidences: list[Evidence] = []
        if 'name_full' in levels:
            evidences.extend(self._name_full(frame, region))
        if 'name_part' in levels:
            evidences.extend(self._name_part(frame, region))
        if 'medal' in levels:
            evidences.extend(self._medal(frame, region))
        if 'hat' in levels:
            evidences.extend(self._hat(frame, region))
        if 'body' in levels:
            evidences.extend(self._body(frame, region))
        return self._cluster(evidences)

    def strong_clusters(self, frame: np.ndarray, region) -> list[Cluster]:
        """只找整牌强证据；用于建立身份、挑战者扫描。"""
        clusters = self._cluster(self._name_full(frame, region))
        return [cluster for cluster in clusters if cluster.strong]

    # ---- 整牌强证据 ----
    def _name_full(self, frame: np.ndarray, region) -> list[Evidence]:
        """区域内所有达标的整牌峰（最多 ``acquire_peaks`` 个）。

        同一帧出现两个以上相距很远的整牌峰时，不作为“自己”的唯一证据——但那是
        ``IdentityMachine`` 的“多强簇不推进”（06A §6.2）该管的事；这里如实把每个峰都
        报出来，让上层看到“帧里有几个候选”，而不是自己悄悄丢掉。
        """
        template = self.templates.nametag
        glyph = self.templates.nametag_glyph_mask
        plate = self.templates.nametag_plate_mask
        if template is None or glyph is None or plate is None:
            return []
        x0, y0, x1, y1 = _region(frame, region)
        roi = frame[y0:y1, x0:x1]
        height, width = template.shape[:2]
        if roi.shape[0] < height or roi.shape[1] < width:
            return []
        response = cv2.matchTemplate(roi, template, cv2.TM_SQDIFF, mask=glyph)
        response = np.nan_to_num(response, nan=np.inf, posinf=np.inf, neginf=np.inf)
        glyph_count = int(np.count_nonzero(glyph))
        plate_count = int(np.count_nonzero(plate))
        radius = max(1, int(round(self.params.cluster_px)))
        evidences = []
        for _ in range(int(self.params.acquire_peaks)):
            error, _, (px, py), _ = cv2.minMaxLoc(response)
            if not math.isfinite(error):
                break
            score = _score(error, glyph_count)
            if score < self.params.name_strong_score:
                break
            # 底板颜色一致率：同一块底板才可能通过（别人的名牌文字不同，字形分已经很低）
            plate_score = self._plate_similarity(roi, px, py, plate) if plate_count else 1.
            if plate_score >= self.params.plate_color_min:
                center = (x0 + px + width / 2., y0 + py + height / 2.)
                evidences.append(Evidence('name_full', self._feet(center), score,
                                          box=(x0 + px, y0 + py, width, height),
                                          detail={'plate': round(plate_score, 3)}))
            response[max(0, py - radius):py + radius + 1,
                     max(0, px - radius):px + radius + 1] = np.inf
        return evidences

    def _plate_similarity(self, roi: np.ndarray, px: int, py: int, plate) -> float:
        """底板颜色一致率：带掩码的平方差（同色底板才拿高分）。

        不能用 CCORR_NORMED：亮色背景块也能拿到高相关，会把非名牌的亮斑当成强证据。
        """
        height, width = plate.shape
        patch = roi[py:py + height, px:px + width]
        template = self.templates.nametag
        if patch.shape[:2] != (height, width):
            return 0.
        # 一致率 = 底板像素上“最大通道差”的平均归一化（1 表示颜色完全一致）
        difference = np.abs(patch.astype(np.int16) - template.astype(np.int16)).max(axis=2)
        values = difference[plate.astype(bool)]
        if values.size == 0:
            return 0.
        return max(0., 1. - float(values.mean()) / 255.)

    # ---- 分段弱证据 ----
    def _name_part(self, frame: np.ndarray, region) -> list[Evidence]:
        template = self.templates.nametag
        glyph = self.templates.nametag_glyph_mask
        if template is None or glyph is None:
            return []
        rows, cols = np.nonzero(glyph)
        if len(cols) == 0:
            return []
        left, right = int(cols.min()), int(cols.max()) + 1
        total_glyph = int(len(cols))
        segment_width = max(1, (right - left) // 3)
        evidences = []
        for index in range(3):
            x_from = left + index * segment_width
            x_to = right if index == 2 else min(right, x_from + segment_width)
            if x_to - x_from < 2:
                continue
            part = template[:, x_from:x_to]
            mask = glyph[:, x_from:x_to]
            glyph_count = int(np.count_nonzero(mask))
            if glyph_count < max(1., total_glyph * PART_MIN_GLYPH_SHARE):
                continue
            found = self._match(frame, region, part, mask,
                               min_score=self.params.name_part_score)
            for score, px, py in found:
                # found 是“分段左上角”在帧里的位置；换算回整张名牌的左上角再加半张牌
                center = (px - x_from + template.shape[1] / 2.,
                          py + template.shape[0] / 2.)
                evidences.append(Evidence('name_part', self._feet(center), score,
                                          detail={'segment': index}))
        return evidences

    # ---- 勋章弱证据 ----
    def _medal(self, frame: np.ndarray, region) -> list[Evidence]:
        medal = self.templates.medal
        if medal is None or self.templates.medal_offset is None:
            return []
        height, width = medal.shape[:2]
        blocks = [((0, 0, width, height), (0, 0))]
        edge = max(2, int(round(width * .1)))
        if width >= edge * 4:
            blocks.append((((0, 0, edge, height)), (0, 0)))
            blocks.append(((((width - edge, 0, edge, height))), (width - edge, 0)))
        evidences = []
        for box, origin in blocks:
            part = medal[box[1]:box[1] + box[3], box[0]:box[0] + box[2]]
            mask = np.full(part.shape[:2], 255, np.uint8)
            found = self._match(frame, region, part, mask, min_score=self.params.medal_score)
            for score, px, py in found:
                # 勋章左上角 → 勋章中心 → 反推名牌中心
                center_x = px + origin[0] + width / 2.
                center_y = py + origin[1] + height / 2.
                nametag = (center_x - self.templates.medal_offset[0],
                           center_y - self.templates.medal_offset[1])
                evidences.append(Evidence('medal', self._feet(nametag), score,
                                          box=(px, py, part.shape[1], part.shape[0])))
        return evidences

    # ---- 帽子弱证据 ----
    def _hat(self, frame: np.ndarray, region) -> list[Evidence]:
        if not self.templates.feature:
            return []
        evidences = []
        for feature in self.templates.feature:
            found = self._match(frame, region, feature.image, feature.mask,
                               min_score=self.params.hat_score)
            for score, px, py in found:
                # 帽子裁剪左上角 + feature.offset = 名牌中心
                center = (px + feature.offset[0], py + feature.offset[1])
                evidences.append(Evidence('hat', self._feet(center), score,
                                          detail={'facing': feature.facing}))
        return evidences

    # ---- 整身弱证据 ----
    def body_templates(self):
        """静态整身模板 + 在线学习模板；镜像由 ``_match`` 各自匹配并取更优。"""
        templates = []
        if self.templates.body is not None and self.templates.body_mask is not None:
            templates.append((self.templates.body, self.templates.body_mask,
                              self.templates.body_offset))
        for image, mask, offset, _facing in self.learned_body:
            templates.append((image, mask, offset))
        return templates

    def _body(self, frame: np.ndarray, region) -> list[Evidence]:
        evidences = []
        for image, mask, offset in self.body_templates():
            height, width = mask.shape
            for mirrored in (False, True):
                part = cv2.flip(image, 1) if mirrored else image
                part_mask = cv2.flip(mask, 1) if mirrored else mask
                found = self._match(frame, region, part, part_mask,
                                    min_score=self.params.body_score)
                for score, px, py in found:
                    center = (px + (width - offset[0] if mirrored else offset[0]),
                              py + offset[1])
                    evidences.append(Evidence('body', self._feet(center), score,
                                              box=(px, py, width, height)))
        return evidences

    # ---- 通用匹配 ----
    def _match(self, frame, region, template, mask, *, min_score, peaks=2):
        """带掩码的平方差匹配，返回 (分数, 左上角x, 左上角y) 列表。"""
        x0, y0, x1, y1 = _region(frame, region)
        roi = frame[y0:y1, x0:x1]
        height, width = template.shape[:2]
        if roi.shape[0] < height or roi.shape[1] < width:
            return []
        response = cv2.matchTemplate(roi, template, cv2.TM_SQDIFF, mask=mask)
        response = np.nan_to_num(response, nan=np.inf, posinf=np.inf, neginf=np.inf)
        count = int(np.count_nonzero(mask))
        results = []
        radius = max(1, int(round(self.params.cluster_px)))
        for _ in range(peaks):
            error, _, (px, py), _ = cv2.minMaxLoc(response)
            if not math.isfinite(error):
                break
            score = _score(error, count)
            if score >= min_score:
                results.append((score, x0 + px, y0 + py))
            response[max(0, py - radius):py + radius + 1,
                     max(0, px - radius):px + radius + 1] = np.inf
        return results

    def _feet(self, nametag_center) -> tuple[float, float]:
        return self.templates.nametag_center_to_feet(nametag_center)

    # ---- 聚类 ----
    def _cluster(self, evidences: list[Evidence]) -> list[Cluster]:
        radius = self.params.cluster_px
        groups: list[list[Evidence]] = []
        for evidence in evidences:
            for group in groups:
                if any(math.dist(evidence.feet, other.feet) <= radius for other in group):
                    group.append(evidence)
                    break
            else:
                groups.append([evidence])
        clusters = []
        for group in groups:
            kinds = tuple(sorted({item.kind for item in group}))
            parts = sum(1 for item in group if item.kind == 'name_part')
            boxes = {item.kind: item.box for item in group if item.box is not None}
            cluster = Cluster(feet=group[0].feet, kinds=kinds, name_parts=parts,
                              score=max(item.score for item in group),
                              evidences=tuple(group), nametag_box=boxes.get('name_full'),
                              body_box=boxes.get('body'))
            if cluster.valid:
                clusters.append(cluster)
        clusters.sort(key=lambda c: (not c.strong, -c.score))
        return clusters
