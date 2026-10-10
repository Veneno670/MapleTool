"""纯 CPU：透明模板局部锚点粗检、原尺度精检和跨种类 NMS。"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import time
from typing import Iterable

import cv2
import numpy as np


@dataclass(frozen=True)
class MobDetection:
    mob_id: str
    bbox: tuple[float, float, float, float]
    score: float
    action: str
    ts: float
    anchor: tuple[float, float] | None = None


def iou(a_xywh, b_xywh) -> float:
    ax, ay, aw, ah = a_xywh
    bx, by, bw, bh = b_xywh
    intersection = max(0., min(ax + aw, bx + bw) - max(ax, bx)) * max(0., min(ay + ah, by + bh) - max(ay, by))
    union = max(0., aw) * max(0., ah) + max(0., bw) * max(0., bh) - intersection
    return intersection / union if union > 0 else 0.


def nms(detections, threshold=0.35) -> list[MobDetection]:
    kept = []
    for detection in sorted(detections, key=lambda d: d.score, reverse=True):
        if all(iou(detection.bbox, old.bbox) <= threshold for old in kept):
            kept.append(detection)
    return kept


@dataclass
class _Template:
    mob_id: str
    action: str
    gray: np.ndarray
    bgr: np.ndarray
    mask: np.ndarray
    origin: tuple[float, float]
    anchor_xy: tuple[int, int]
    anchor_gray: np.ndarray
    anchor_mask: np.ndarray
    coarse_gray: np.ndarray
    coarse_mask: np.ndarray
    coarse_opaque: bool
    alias_sensitive: bool
    sample_x: np.ndarray
    sample_y: np.ndarray
    sample_bgr: np.ndarray
    sample_gray: np.ndarray
    coarse_visible: np.ndarray
    coarse_values: np.ndarray
    coarse_norm: float
    coarse_centered: np.ndarray
    coarse_centered_norm: float


class MobDetector:
    def __init__(self, template_root: Path, mob_ids: Iterable[str], cfg: dict):
        self.cfg = dict(cfg)
        self.method = self.cfg.get("method", "ccorr")
        if self.method not in ("ccorr", "ccoeff"):
            raise ValueError("method 必须为 ccorr / ccoeff")
        self._method = cv2.TM_CCORR_NORMED if self.method == "ccorr" else cv2.TM_CCOEFF_NORMED
        self.scale = float(self.cfg.get("scale", 1.0))
        self.coarse_scale = float(self.cfg.get("coarse_scale", .5))
        if self.scale <= 0 or not 0 < self.coarse_scale <= 1:
            raise ValueError("模板/金字塔比例无效")
        self.last_ms = 0.
        self.last_error = ""
        self.templates: list[_Template] = []
        self._animation_templates: dict[tuple[str, str], list[_Template]] = {}
        errors = []
        for mob_id in dict.fromkeys(str(i) for i in mob_ids):
            try:
                self._load(Path(template_root), mob_id, errors)
            except (OSError, ValueError, KeyError, TypeError, cv2.error) as exc:
                errors.append(f"{mob_id}: {exc}")
        self._asset_error = "; ".join(errors)
        self.last_error = self._asset_error
        # stand/move 常共用同一张图；保留动画覆盖最多的代表，不重复生成相同粗候选。
        representatives = {}
        for template in sorted(self.templates, key=lambda item: len(self._animation_templates[(item.mob_id, item.action)]), reverse=True):
            key = (template.mob_id, template.action.startswith("die"), template.bgr.shape,
                   template.bgr.tobytes(), template.mask.tobytes(), template.origin)
            representatives.setdefault(key, template)
        self._coarse_templates = list(representatives.values())

    def _load(self, root, mob_id, errors):
        if not mob_id.isdigit():
            raise ValueError("非法 Mob ID")
        directory = (root / mob_id).resolve()
        meta = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
        counts = {}
        limit = max(1, int(self.cfg.get("max_templates_per_action", 2)))
        for record in meta["frames"]:
            try:
                if not isinstance(record, dict):
                    raise ValueError("帧记录必须为对象")
                action = str(record["action"])
                if not action.startswith(("stand", "move", "hit", "die")):
                    continue
                if action.startswith("die") and not self.cfg.get("include_death", True):
                    continue
                # 只把实景证明会漏提名的特定帧补进粗层，避免全动画的整图扫描成本。
                extra = self.cfg.get("extra_coarse_frames", {}).get(mob_id, {}).get(action, [])
                coarse_enabled = counts.get(action, 0) < limit or str(record["frame"]) in {str(v) for v in extra}
                path = (directory / record["file"]).resolve()
                if not path.is_relative_to(directory):
                    raise ValueError("模板路径越界")
                rgba = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
                if rgba is None or rgba.ndim != 3 or rgba.shape[2] != 4:
                    raise ValueError("模板不是 RGBA 图")
                if list(rgba.shape[1::-1]) != list(record["size"]):
                    raise ValueError("模板尺寸不符")
                if self.scale != 1:
                    rgba = cv2.resize(rgba, None, fx=self.scale, fy=self.scale, interpolation=cv2.INTER_NEAREST)
                origin = tuple(float(v) * self.scale for v in record["origin"])
                if len(origin) != 2 or not np.isfinite(origin).all():
                    raise ValueError("模板原点无效")
                for flip in (False, True):
                    pixels = rgba[:, ::-1].copy() if flip else rgba
                    gray = cv2.cvtColor(pixels[:, :, :3], cv2.COLOR_BGR2GRAY)
                    mask = np.uint8(pixels[:, :, 3] >= int(self.cfg.get("alpha_min", 32))) * 255
                    if np.count_nonzero(mask) < 4:
                        raise ValueError("Alpha 掩码为空")
                    ax, ay, ag, am = self._anchor(gray, mask)
                    coarse_size = tuple(max(2, int(round(v * self.coarse_scale))) for v in ag.shape[::-1])
                    cg = cv2.resize(ag, coarse_size, interpolation=cv2.INTER_AREA)
                    cm = cv2.resize(am, coarse_size, interpolation=cv2.INTER_NEAREST)
                    ox = gray.shape[1] - 1 - origin[0] if flip else origin[0]
                    contrast_ratio = float(cg.std()) / max(1e-6, float(ag.std()))
                    alias_sensitive = contrast_ratio < float(self.cfg.get("coarse_alias_ratio", .65))
                    # 少量全身可见像素参与粗候选排序，避免局部纹理相似的场景占满区域预算。
                    stride = max(1, int(round(2 / self.coarse_scale)))
                    sample_mask = cv2.erode(mask, np.ones((3, 3), np.uint8))
                    sample_y, sample_x = np.nonzero(sample_mask[::stride, ::stride])
                    if not len(sample_x):
                        sample_y, sample_x = np.nonzero(mask)
                    else:
                        sample_x, sample_y = sample_x * stride, sample_y * stride
                    sample_bgr = cv2.blur(pixels[:, :, :3], (3, 3))[sample_y, sample_x].astype(np.int16)
                    sample_gray = cv2.blur(gray, (3, 3))[sample_y, sample_x].astype(np.int16)
                    coarse_visible = cm > 0
                    coarse_values = cg[coarse_visible].astype(np.float32)
                    coarse_centered = coarse_values - coarse_values.mean()
                    template = _Template(mob_id, action, gray, pixels[:, :, :3], mask, (ox, origin[1]), (ax, ay), ag, am, cg, cm, bool(np.all(cm)), alias_sensitive,
                                         sample_x, sample_y, sample_bgr, sample_gray, coarse_visible, coarse_values,
                                         float(np.linalg.norm(coarse_values)), coarse_centered, float(np.linalg.norm(coarse_centered)))
                    self._animation_templates.setdefault((mob_id, action), []).append(template)
                    if coarse_enabled:
                        self.templates.append(template)
                counts[action] = counts.get(action, 0) + 1
            except (OSError, ValueError, KeyError, TypeError, cv2.error) as exc:
                filename = record.get("file", "?") if isinstance(record, dict) else "?"
                errors.append(f"{mob_id}/{filename}: {exc}")

    def _anchor(self, gray, mask):
        h, w = gray.shape
        requested = self.cfg.get("anchor_size", [24, 24])
        aw, ah = min(w, max(2, int(requested[0]))), min(h, max(2, int(requested[1])))
        interior = cv2.erode(mask, np.ones((3, 3), np.uint8)) > 0
        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1)
        energy = cv2.magnitude(gx, gy) * interior
        sums = cv2.boxFilter(energy, -1, (aw, ah), normalize=False, anchor=(0, 0))
        valid = sums[:max(1, min(h - ah + 1, int(h * .75) - ah + 1)), :w - aw + 1]
        _, value, _, (x, y) = cv2.minMaxLoc(valid)
        if value / (aw * ah) < float(self.cfg.get("anchor_energy_floor", 1.)):
            raise ValueError("锚点梯度能量不足")
        # 在高能量块内寻找最大全不透明矩形；粗层省去等价的全 1 mask FFT。
        block = mask[y:y + ah, x:x + aw] > 0
        best = (0, 0, aw, ah)
        best_area = 0
        columns = np.zeros(aw, np.int32)
        for row in range(ah):
            columns = np.where(block[row], columns + 1, 0)
            for left in range(aw):
                rect_h = ah
                for right in range(left, aw):
                    rect_h = min(rect_h, int(columns[right]))
                    rect_w = right - left + 1
                    if rect_w >= 8 and rect_h >= 8 and rect_w * rect_h > best_area:
                        best_area = rect_w * rect_h
                        best = left, row - rect_h + 1, rect_w, rect_h
        if best_area:
            dx, dy, aw, ah = best
            x, y = x + dx, y + dy
        return x, y, gray[y:y + ah, x:x + aw], mask[y:y + ah, x:x + aw]

    def _match(self, image, template, mask, *, coarse=False, opaque=False):
        # 粗层用去均值的原始相关提名峰值，避免亮背景的 CCORR 高基线；
        # 仅对峰值算归一化 CCORR 门限与 CCOEFF 排序，省去逐模板整图归一化。
        if coarse:
            image = image.astype(np.float32, copy=False)
            template = template.astype(np.float32)
            if opaque:
                # CCOEFF = I 与去均值 T 的相关；无需对整图重复计算局部均值。
                template -= template.mean()
                response = cv2.matchTemplate(image, template, cv2.TM_CCORR)
            else:
                response = cv2.matchTemplate(image, template, cv2.TM_CCOEFF, mask=mask)
        else:
            response = cv2.matchTemplate(image, template, self._method, mask=mask)
        # 空图与低方差模板在 OpenCV 掩码归一化中可能产生 NaN / Inf。
        response[~np.isfinite(response)] = -1
        return response

    def _refine(self, frame, gray, template, bounds, excluded, threshold, ts):
        x0, y0, x1, y1 = bounds
        roi = gray[y0:y1, x0:x1]
        h, w = template.gray.shape
        if roi.shape[0] < h or roi.shape[1] < w:
            return None
        ax, ay = template.anchor_xy
        fine = self._match(roi, template.gray, template.mask)
        _, score, _, (fx, fy) = cv2.minMaxLoc(fine)
        if score < threshold:
            # 第二通道实际参与定位：全身受遮挡时才执行局部锚点精检。
            anchor_roi = roi[ay:roi.shape[0] - h + ay + template.anchor_gray.shape[0],
                             ax:roi.shape[1] - w + ax + template.anchor_gray.shape[1]]
            response = self._match(anchor_roi, template.anchor_gray, template.anchor_mask)
            _, score, _, (fx, fy) = cv2.minMaxLoc(response)
        if score < threshold:
            return None
        bx, by = x0 + fx, y0 + fy
        if any(bx < x + ew and bx + w > x and by < y + eh and by + h > y for x, y, ew, eh in excluded):
            return None
        if frame.ndim == 3:
            difference = np.max(np.abs(frame[by:by + h, bx:bx + w, :3].astype(np.int16) - template.bgr.astype(np.int16)), axis=2)
        else:
            difference = np.abs(roi[fy:fy + h, fx:fx + w].astype(np.int16) - template.gray.astype(np.int16))
        visible = difference[template.mask > 0] <= float(self.cfg.get("visible_pixel_tolerance", 32))
        visible_floor = self.cfg.get("min_visible_fraction_by_id", {}).get(
            template.mob_id, self.cfg.get("min_visible_fraction", .6))
        if float(visible.mean()) < float(visible_floor):
            return None
        return MobDetection(template.mob_id, (float(bx), float(by), float(w), float(h)),
                            min(1., float(score)), template.action, float(ts),
                            (bx + template.origin[0], by + template.origin[1]))

    def detect(self, frame, ts: float) -> list[MobDetection]:
        started = time.perf_counter()
        self.last_error = self._asset_error
        try:
            if frame is None or frame.ndim not in (2, 3) or frame.dtype != np.uint8:
                raise ValueError("frame 必须为 uint8 BGR/灰度图")
            if not self.templates:
                return []
            gray = cv2.cvtColor(frame[:, :, :3], cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame.copy()
            sample_frame = cv2.blur(frame[:, :, :3] if frame.ndim == 3 else frame, (3, 3))
            height, width = gray.shape
            sx, sy, sw, sh = self.cfg.get("search_box", [0, 0, width, height])
            sx, sy = max(0, int(sx)), max(0, int(sy))
            ex, ey = min(width, sx + int(sw)), min(height, sy + int(sh))
            if ex <= sx or ey <= sy:
                return []
            excluded = self.cfg.get("exclude", [])
            for x, y, w, h in excluded:
                gray[max(0, int(y)):min(height, int(y + h)), max(0, int(x)):min(width, int(x + w))] = 0
            small = cv2.resize(gray[sy:ey, sx:ex], None, fx=self.coarse_scale, fy=self.coarse_scale, interpolation=cv2.INTER_AREA).astype(np.float32)
            detections = []
            max_candidates = max(1, int(self.cfg.get("max_candidates", 8)))
            threshold = float(self.cfg.get("match_threshold", .88))
            margin = max(2, int(self.cfg.get("roi_margin", 8)))
            proposals = []
            response_cache = {}
            for template in self._coarse_templates:
                if small.shape[0] < template.coarse_gray.shape[0] or small.shape[1] < template.coarse_gray.shape[1]:
                    continue
                key = (template.coarse_gray.shape, template.coarse_gray.tobytes(), template.coarse_mask.tobytes())
                if key not in response_cache:
                    response_cache[key] = self._match(small, template.coarse_gray, template.coarse_mask, coarse=True, opaque=template.coarse_opaque)
                response = response_cache[key].copy()
                h, w = template.gray.shape
                ax, ay = template.anchor_xy
                # 下采样损失大量对比度的细碎锚点才补小间距峰，防止遮挡边缘挤掉候选。
                peak_budget = max_candidates * (2 if template.alias_sensitive else 1)
                for peak_index in range(peak_budget):
                    if peak_index == max_candidates:
                        response = response_cache[key].copy()
                    _, score, _, (cx, cy) = cv2.minMaxLoc(response)
                    if score <= 0:
                        break
                    # 局部锚点候选换算回全身左上角，再只精检附近小窗口。
                    px, py = sx + cx / self.coarse_scale - ax, sy + cy / self.coarse_scale - ay
                    x0, y0 = max(sx, int(px) - margin), max(sy, int(py) - margin)
                    x1, y1 = min(ex, int(px) + w + margin + 1), min(ey, int(py) + h + margin + 1)
                    radius = max(2, int(min(w, h) * self.coarse_scale / 2)) if peak_index < max_candidates else max(2, int(min(template.anchor_gray.shape) * self.coarse_scale / 4))
                    response[max(0, cy - radius):cy + radius + 1, max(0, cx - radius):cx + radius + 1] = -1
                    if x1 - x0 < w or y1 - y0 < h:
                        continue
                    if any(px < x + ew and px + w > x and py < y + eh and py + h > y for x, y, ew, eh in excluded):
                        continue
                    # CCORR 门限仅对已排序的局部候选算一次，仍使用真实 alpha。
                    ch, cw = template.coarse_gray.shape
                    pv = small[cy:cy + ch, cx:cx + cw][template.coarse_visible].astype(np.float32)
                    squared_norm = float(np.dot(pv, pv))
                    denominator = np.sqrt(squared_norm) * template.coarse_norm
                    raw_score = float(np.dot(pv, template.coarse_values)) / denominator if denominator > 0 else 0
                    if raw_score < float(self.cfg.get("coarse_threshold", .75)):
                        continue
                    # 只对少量峰值算去均值相关作为排序，避免亮天空挤掉目标。
                    denominator = np.sqrt(max(0., squared_norm - float(pv.sum()) ** 2 / len(pv))) * template.coarse_centered_norm
                    rank = float(np.dot(pv, template.coarse_centered)) / denominator if denominator > 0 else 0
                    sample_x = int(round(px)) + template.sample_x
                    sample_y = int(round(py)) + template.sample_y
                    valid = (sample_x >= 0) & (sample_x < width) & (sample_y >= 0) & (sample_y < height)
                    if not np.any(valid):
                        continue
                    if frame.ndim == 3:
                        difference = np.max(np.abs(sample_frame[sample_y[valid], sample_x[valid], :3].astype(np.int16) - template.sample_bgr[valid]), axis=1)
                    else:
                        difference = np.abs(sample_frame[sample_y[valid], sample_x[valid]].astype(np.int16) - template.sample_gray[valid])
                    rank *= float(np.mean(difference <= float(self.cfg.get("visible_pixel_tolerance", 32))))
                    proposals.append((rank, template, x0, y0, x1, y1))
            # 全帧候选区域预算；每区保留少量不同像素模板，避免粗锚点左右眼混淆。
            chosen = []
            regions = []
            for proposal in sorted(proposals, key=lambda p: p[0], reverse=True):
                _, template, x0, y0, x1, y1 = proposal
                bbox = (x0, y0, x1 - x0, y1 - y0)
                group = next((items for old_bbox, items in regions if iou(bbox, old_bbox) > float(self.cfg.get("nms_iou", .35))), None)
                if group is None:
                    if len(regions) >= max_candidates:
                        continue
                    group = []
                    regions.append((bbox, group))
                if len(group) >= max(1, int(self.cfg.get("max_templates_per_candidate", 2))):
                    continue
                if any(np.array_equal(template.gray, old[1].gray) and template.origin == old[1].origin for old in group):
                    continue
                group.append(proposal)
                chosen.append(proposal)
            for rank, template, x0, y0, x1, y1 in chosen:
                bounds = (x0, y0, x1, y1)
                detection = self._refine(frame, gray, template, bounds, excluded, threshold, ts)
                # 其余动画帧只在有颜色支持的候选 ROI 内搜索，粗层成本不随动画帧数增加。
                if detection is None and rank >= float(self.cfg.get("animation_refine_threshold", .2)):
                    siblings = self._animation_templates.get((template.mob_id, template.action), [])
                    budget = max(0, int(self.cfg.get("max_animation_templates", 8)))
                    for sibling in siblings:
                        if sibling is template:
                            continue
                        if budget <= 0:
                            break
                        budget -= 1
                        detection = self._refine(frame, gray, sibling, bounds, excluded, threshold, ts)
                        if detection is not None:
                            break
                if detection is not None:
                    detections.append(detection)
            return nms(detections, float(self.cfg.get("nms_iou", .35)))
        except (ValueError, TypeError, cv2.error) as exc:
            self.last_error = str(exc)
            return []
        finally:
            self.last_ms = (time.perf_counter() - started) * 1000
