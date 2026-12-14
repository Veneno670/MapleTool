"""纯 CPU：透明模板局部锚点粗检、原尺度精检和跨种类 NMS。"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
import json
import logging
from pathlib import Path
import time
from typing import Iterable
import warnings

import cv2
import numpy as np

log = logging.getLogger(__name__)


class UnmatchableFrame(ValueError):
    """Valid pixels with too little visible structure for template matching."""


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


def _same_feet(a, b, anchor_px) -> bool:
    """同一种怪、落脚点几乎重合：同一只怪被不同动作的模板各认了一次（如带大片光效的攻击帧框更大，IoU 去不掉）。"""
    if anchor_px is None or a.mob_id != b.mob_id or a.anchor is None or b.anchor is None:
        return False
    return abs(a.anchor[0] - b.anchor[0]) <= anchor_px[0] and abs(a.anchor[1] - b.anchor[1]) <= anchor_px[1]


def nms(detections, threshold=0.35, anchor_px=None) -> list[MobDetection]:
    kept = []
    for detection in sorted(detections, key=lambda d: d.score, reverse=True):
        if all(iou(detection.bbox, old.bbox) <= threshold and not _same_feet(detection, old, anchor_px)
               for old in kept):
            kept.append(detection)
    return kept


class _ColorIndex:
    """整帧颜色索引：搜索区内（扣掉 UI 排除区）调色板命中的像素，按颜色码稳定排序。

    这是 sparse_parts 每帧最贵的一步（逐像素编码 + 查表 + 排序，约占怪物检测 2/3），整帧并行，
    适合放显卡；之后按种子颜色核验少量候选仍在 CPU。CPU 与 torch 设备两种实现输出逐位相同。"""

    def __init__(self, palette, cfg):
        # cfg 是检测器自己的配置字典；搜索框/排除区每帧现读，改了配置缓存自动失效
        self.palette, self.cfg = palette, cfg
        self._static = {}

    def static_mask(self, shape):
        """搜索框内、UI 排除区外为 True；按画面尺寸与当前配置缓存。"""
        excluded = tuple(tuple(int(v) for v in box) for box in self.cfg.get("exclude", []))
        key = (shape, self.bounds(shape), excluded)
        mask = self._static.get(key)
        if mask is None:
            height, width = shape
            sx, sy, ex, ey = key[1]
            mask = np.zeros((height, width), bool)
            mask[sy:ey, sx:ex] = True
            for x, y, w, h in excluded:
                mask[max(0, y):min(height, y+h), max(0, x):min(width, x+w)] = False
            if len(self._static) > 8:
                self._static.clear()
            self._static[key] = mask = self._store(mask)
        return mask

    def bounds(self, shape):
        height, width = shape
        sx, sy, sw, sh = map(int, self.cfg.get("search_box", [0, 0, width, height]))
        return max(0, sx), max(0, sy), min(width, sx+sw), min(height, sy+sh)

    def _store(self, mask):
        return mask

    def build(self, frame):
        """返回 (flat, values)：命中像素的展平下标与颜色码，按颜色码升序、同色按下标升序。"""
        codes = MobDetector._color_codes(frame)
        usable = self.palette[codes] & self.static_mask(frame.shape[:2])
        flat = np.flatnonzero(usable)
        values = codes.ravel()[flat]
        order = np.argsort(values, kind='stable')
        return flat[order], values[order]


class _TorchColorIndex(_ColorIndex):
    """同 _ColorIndex，在 torch 设备（cuda / xpu）上算，只把命中像素的下标与颜色码传回 CPU。"""

    def __init__(self, palette, cfg, device):
        import torch
        super().__init__(palette, cfg)
        self.torch, self.device = torch, torch.device(device)
        self.palette_t = torch.from_numpy(palette).to(self.device)

    def _store(self, mask):
        return self.torch.from_numpy(mask).to(self.device)

    def build(self, frame):
        torch = self.torch
        with warnings.catch_warnings():     # WGC 帧是只读视图；这里只读不写
            warnings.simplefilter('ignore', UserWarning)
            pixels = torch.from_numpy(frame).to(self.device, non_blocking=True)
        colors = pixels.to(torch.int32) >> 2
        codes = colors[..., 0] + (colors[..., 1] << 6) + (colors[..., 2] << 12)
        usable = self.palette_t[codes] & self.static_mask(frame.shape[:2])
        flat = torch.nonzero(usable.reshape(-1)).squeeze(1)
        values, order = torch.sort(codes.reshape(-1)[flat], stable=True)
        return flat[order].cpu().numpy(), values.cpu().numpy()


def _torch_device(requested):
    """accelerator 配置 → torch 设备名；auto 自动检测 CUDA / Intel XPU。不可用时返回 (None, 原因)。"""
    requested = str(requested or 'cpu').lower()
    if requested == 'cpu':
        return None, ''
    try:
        import torch
    except ImportError:
        return None, '未安装 torch'
    if requested in ('auto', 'cuda') and torch.cuda.is_available():
        return 'cuda', ''
    xpu = getattr(torch, 'xpu', None)
    if requested in ('auto', 'xpu') and xpu is not None and xpu.is_available():
        return 'xpu', ''
    return None, '' if requested == 'auto' else f'{requested} 不可用'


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

        # 启用 OpenCL 加速（如果可用）
        self._opencl_enabled = False
        if self.cfg.get("enable_opencl", True):
            try:
                if cv2.ocl.haveOpenCL():
                    cv2.ocl.setUseOpenCL(True)
                    device = cv2.ocl.Device.getDefault()
                    self._opencl_enabled = True
                    log.info("MobDetector OpenCL 已启用: %s", device.name())
            except Exception as e:
                log.warning("MobDetector OpenCL 初始化失败: %s", e)

        self.last_ms = 0.
        self.last_error = ""
        self.asset_warnings = []
        self.templates: list[_Template] = []
        self._animation_templates: dict[tuple[str, str], list[_Template]] = {}
        errors = []
        for mob_id in dict.fromkeys(str(i) for i in mob_ids):
            try:
                self._load(Path(template_root), mob_id, errors)
                if not any(t.mob_id == mob_id and not t.action.startswith("die") for t in self.templates):
                    errors.append(f"{mob_id}: 缺少可用存活怪物模板")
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
        self._parts = []
        self._palette = np.zeros(1 << 18, bool)
        self._index = None
        self.accelerator = 'cpu'
        if self.cfg.get("proposal_mode") == "sparse_parts":
            self._build_parts()
            self._index = self._make_index()

    def _make_index(self):
        device, problem = _torch_device(self.cfg.get("accelerator", "cpu"))
        if device is not None:
            try:
                index = _TorchColorIndex(self._palette, self.cfg, device)
                index.build(np.zeros((8, 8, 3), np.uint8))      # 首次调用含内核编译，放到加载时
                self.accelerator = device
                return index
            except Exception as exc:     # 显卡初始化失败不影响识别，退回 CPU
                problem = f'{device} 初始化失败：{exc}'
        if problem:
            self.asset_warnings.append(f'怪物检测显卡加速未启用（{problem}），使用 CPU')
        return _ColorIndex(self._palette, self.cfg)

    @cached_property
    def attack_overlap_area(self):
        """Reference bot threshold in screen pixels, across all loaded frames."""
        areas = (t.gray.shape[0] * t.gray.shape[1]
                 for frames in self._animation_templates.values() for t in frames)
        return min(1500, min(areas, default=1500))

    @staticmethod
    def _color_codes(pixels):
        # 每通道六位，索引仅用于提名；接受前仍核对原始 BGR。
        colors = pixels.astype(np.int32) >> 2
        return colors[..., 0] + (colors[..., 1] << 6) + (colors[..., 2] << 12)

    def _build_parts(self):
        """各动画的分散 Sobel 锚点共享颜色索引，不增加整图模板扫描。"""
        seen = set()
        radius = int(self.cfg.get("part_probe_radius", 2))
        tolerance = int(self.cfg.get("part_seed_tolerance", 2))
        grids = self.cfg.get("part_grid_by_id", {})
        for siblings in self._animation_templates.values():
            for template in siblings:
                key = (template.mob_id, template.bgr.shape, template.bgr.tobytes(),
                       template.mask.tobytes(), template.origin, template.action.startswith("die"))
                if key in seen:
                    continue
                seen.add(key)
                h, w = template.gray.shape
                if min(h, w) <= radius * 2:
                    continue
                interior = cv2.erode(template.mask, np.ones((radius * 2 + 1,) * 2, np.uint8)) > 0
                energy = cv2.magnitude(cv2.Sobel(template.gray, cv2.CV_32F, 1, 0),
                                       cv2.Sobel(template.gray, cv2.CV_32F, 0, 1))
                codes = self._color_codes(template.bgr)
                counts = np.bincount(codes[template.mask > 0], minlength=len(self._palette))
                rank = energy / np.sqrt(np.maximum(1, counts[codes]))
                rank[~interior] = 0
                chroma = self.cfg.get("part_chroma_min_by_id", {}).get(
                    template.mob_id, self.cfg.get("part_chroma_min", 40))
                rank[np.ptp(template.bgr.astype(np.int16), axis=2) < chroma] = 0
                rank[:radius] = rank[-radius:] = 0
                rank[:, :radius] = rank[:, -radius:] = 0
                grid = grids.get(template.mob_id) if not template.action.startswith("die") else None
                budget = (int(grid[0]) * int(grid[1]) if grid else int(self.cfg.get(
                    "part_death_seeds" if template.action.startswith("die") else "part_seeds", 2 if template.action.startswith("die") else 8)))
                if not grid and not template.action.startswith("die"):
                    budget = max(1, int(self.cfg.get("part_seeds_by_id", {}).get(template.mob_id, budget)))
                seeds = []
                for index in range(budget):
                    if grid:
                        cols, rows = map(int, grid)
                        gx, gy = index % cols, index // cols
                        x0, x1 = gx * w // cols, (gx + 1) * w // cols
                        y0, y1 = gy * h // rows, (gy + 1) * h // rows
                        _, value, _, (x, y) = cv2.minMaxLoc(rank[y0:y1, x0:x1])
                        x, y = x + x0, y + y0
                    else:
                        _, value, _, (x, y) = cv2.minMaxLoc(rank)
                    if value <= 0:
                        continue
                    patch = template.bgr[y-radius:y+radius+1, x-radius:x+radius+1]
                    if template.gray[y-radius:y+radius+1, x-radius:x+radius+1].std() < float(self.cfg.get("part_std_min", 5)):
                        continue
                    b, g, r = template.bgr[y, x].astype(int)
                    keys = np.array([bb + (gg << 6) + (rr << 12)
                        for bb in range(max(0, b-tolerance) >> 2, (min(255, b+tolerance) >> 2)+1)
                        for gg in range(max(0, g-tolerance) >> 2, (min(255, g+tolerance) >> 2)+1)
                        for rr in range(max(0, r-tolerance) >> 2, (min(255, r+tolerance) >> 2)+1)])
                    self._palette[keys] = True
                    seeds.append((x, y, keys, patch.reshape(-1, 3).astype(np.int16), patch.tobytes()))
                    gap = int(self.cfg.get("part_seed_spacing", 8))
                    rank[max(0, y-gap):y+gap+1, max(0, x-gap):x+gap+1] = 0
                self._parts.append((template, seeds, int(np.count_nonzero(template.mask))))

    def _detect_parts(self, frame, ts):
        """局部提名 → 原尺寸颜色/连续纹理核验；裁切只截取可见模板区域。"""
        # WGC Client Area 是带行间距的视图；每种颜色再reshape会重复拷贝整帧。
        # 一次转连续BGR，所有种类/部件共享，避免线上与PNG回放的耗时分叉。
        frame = np.ascontiguousarray(frame[:, :, :3])
        flat_pixels = frame.reshape(-1, 3)
        height, width = frame.shape[:2]
        sx, sy, ex, ey = self._index.bounds((height, width))
        excluded = self.cfg.get("exclude", [])
        flat, values = self._index.build(frame)
        radius = int(self.cfg.get("part_probe_radius", 2))
        seed_tolerance = int(self.cfg.get("part_seed_tolerance", 2))
        tolerance = int(self.cfg.get("part_pixel_tolerance", 12))
        offsets = np.array([(dx, dy) for dy in range(-radius, radius+1) for dx in range(-radius, radius+1)])
        patches, colors, detections = {}, {}, []
        for template, seeds, opaque_count in self._parts:
            th, tw = template.gray.shape
            candidates = set()
            for x, y, keys, target_patch, signature in seeds:
                if signature not in patches:
                    color = template.bgr[y, x]
                    color_key = color.tobytes()
                    if color_key not in colors:
                        # 只为种子用到的颜色码二分查找区间，不再对全部 2^18 个码做 searchsorted
                        lo, hi = np.searchsorted(values, keys), np.searchsorted(values, keys+1)
                        ids = np.concatenate([flat[a:b] for a, b in zip(lo, hi)])
                        pixels = flat_pixels[ids]
                        target = color.astype(int)
                        good = np.all((pixels >= np.maximum(0, target-seed_tolerance)) &
                                      (pixels <= np.minimum(255, target+seed_tolerance)), axis=1)
                        colors[color_key] = ids[good]
                    ids = colors[color_key]
                    yy, xx = ids // width, ids % width
                    valid = (xx >= sx+radius) & (xx < ex-radius) & (yy >= sy+radius) & (yy < ey-radius)
                    xx, yy = xx[valid], yy[valid]
                    # 先筛两角再核对整块，柱子上的单个近色像素无法通过。
                    for dx, dy in [(-radius, -radius), (radius, radius)]:
                        difference = np.max(np.abs(frame[yy+dy, xx+dx, :3].astype(np.int16) -
                                                   template.bgr[y+dy, x+dx].astype(np.int16)), axis=1)
                        valid = difference <= tolerance
                        xx, yy = xx[valid], yy[valid]
                    if len(xx):
                        pixels = frame[yy[:, None]+offsets[:, 1], xx[:, None]+offsets[:, 0], :3]
                        difference = np.max(np.abs(pixels.astype(np.int16)-target_patch), axis=2)
                        valid = np.mean(difference <= tolerance, axis=1) >= float(self.cfg.get("part_probe_fraction", .8))
                        xx, yy = xx[valid], yy[valid]
                    patches[signature] = xx, yy
                xx, yy = patches[signature]
                candidates.update(zip((xx-x).tolist(), (yy-y).tolist()))
            # 排序后遍历：检测顺序（以及 NMS 同分时的取舍）不随集合插入顺序变化
            for bx, by in sorted(candidates):
                # UI 策略仍检查完整反推框；负坐标不是截掉标签或缩小输出框。
                if any(bx < x+ew and bx+tw > x and by < y+eh and by+th > y for x, y, ew, eh in excluded):
                    continue
                x0, y0, x1, y1 = max(sx, bx), max(sy, by), min(ex, bx+tw), min(ey, by+th)
                if x1 <= x0 or y1 <= y0:
                    continue
                tx, ty = x0-bx, y0-by
                mask = template.mask[ty:ty+y1-y0, tx:tx+x1-x0] > 0
                difference = cv2.absdiff(frame[y0:y1, x0:x1, :3], template.bgr[ty:ty+y1-y0, tx:tx+x1-x0])
                good = (cv2.inRange(difference, (0, 0, 0), (tolerance,)*3) > 0) & mask
                visible = np.count_nonzero(good) / opaque_count
                floor = self.cfg.get("part_death_visible_fraction", .6) if template.action.startswith("die") else self.cfg.get("part_visible_fraction", .12)
                if visible < float(floor):
                    continue
                size = int(self.cfg.get("part_support_size", 8))
                support = cv2.boxFilter(good.astype(np.float32), -1, (size, size), normalize=False, borderType=cv2.BORDER_CONSTANT)
                if support.max() < size*size*float(self.cfg.get("part_support_fraction", .875)):
                    continue
                detections.append(MobDetection(template.mob_id, (float(bx), float(by), float(tw), float(th)),
                    float(visible), template.action, float(ts), (bx+template.origin[0], by+template.origin[1])))
        return nms(detections, float(self.cfg.get("nms_iou", .35)), self._anchor_px())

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
                if not action.startswith(self._actions()):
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
                        raise UnmatchableFrame("Alpha 掩码为空")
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
                message = f"{mob_id}/{filename}: {exc}"
                if (isinstance(exc, UnmatchableFrame) and isinstance(record, dict)
                        and str(record.get("action", "")).startswith("die")):
                    self.asset_warnings.append(message)
                else:
                    errors.append(message)

    def _actions(self):
        """要加载的动作（前缀匹配），见配置 perception.mobs.actions。"""
        return tuple(str(a) for a in self.cfg.get("actions", ("stand", "move", "hit", "die", "jump", "attack")))

    def _anchor_px(self):
        value = self.cfg.get("nms_anchor_px")
        return None if not value else (float(value[0]), float(value[1]))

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
            raise UnmatchableFrame("锚点梯度能量不足")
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
            if self.cfg.get("proposal_mode") == "sparse_parts" and frame.ndim == 3:
                return self._detect_parts(frame, ts)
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
            return nms(detections, float(self.cfg.get("nms_iou", .35)), self._anchor_px())
        except (ValueError, TypeError, cv2.error) as exc:
            self.last_error = str(exc)
            return []
        finally:
            self.last_ms = (time.perf_counter() - started) * 1000
