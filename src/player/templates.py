"""角色模板：加载名牌/勋章/整身/帽子模板，派生字形与底板掩码，并提供截取流程用的掩码工具。

模板目录由调用方按 ``character.template_dir`` 解析并做越界检查（见 ``PerceptionEngine``）；
本文件只读文件、只校验内容。任何一个必需文件缺失或数值非法都让 ``ready`` 为假或直接抛
``ValueError``，绝不替调用方猜默认值。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

# 整身前景分割（GrabCut）的迭代次数上限：越大越慢，4 次已能让测试与截取流程稳定收敛。
FOREGROUND_ITERATIONS = 4
FOREGROUND_PAD = 8


def _read_image(path: Path, flags: int):
    """按中文路径安全读图；缺失或解码失败返回 None（调用方决定这是否致命）。"""
    if not path.is_file():
        return None
    try:
        image = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), flags)
    except (OSError, cv2.error):
        return None
    return image if image is not None and image.size else None


def _offset(value, label: str) -> tuple[float, float] | None:
    """模板偏移必须是两个有限实数；存在但非法时失败关闭。"""
    if value is None:
        return None
    try:
        x, y = (float(v) for v in value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f'模板 {label} 必须是两个实数') from None
    if not (math.isfinite(x) and math.isfinite(y)):
        raise ValueError(f'模板 {label} 必须是有限数')
    return (x, y)


def _segments_cross(a, b, c, d) -> bool:
    """两条线段是否真正相交（端点接触不算）：用叉积判定各自跨过对方所在直线。"""
    def cross(p, q, r):
        return (float(q[0]) - float(p[0])) * (float(r[1]) - float(p[1])) \
            - (float(q[1]) - float(p[1])) * (float(r[0]) - float(p[0]))
    return cross(a, b, c) * cross(a, b, d) < 0 and cross(c, d, a) * cross(c, d, b) < 0


def _check_polygon(points, width: int, height: int) -> np.ndarray:
    try:
        vertices = np.asarray(points, dtype=float)
    except (TypeError, ValueError):
        raise ValueError('帽子多边形至少需要三个有效顶点，且必须位于全身图片内') from None
    if (vertices.ndim != 2 or vertices.shape[1] != 2 or len(vertices) < 3
            or not np.isfinite(vertices).all()):
        raise ValueError('帽子多边形至少需要三个有效顶点，且必须位于全身图片内')
    if (vertices < 0).any() or (vertices[:, 0] >= width).any() or (vertices[:, 1] >= height).any():
        raise ValueError('帽子多边形顶点必须位于全身图片内')
    pixels = np.rint(vertices).astype(np.int32)
    count = len(pixels)
    for i in range(count):
        for j in range(i + 2, count):
            if (j + 1) % count == i:      # 相邻边共用顶点，不算交叉
                continue
            if _segments_cross(pixels[i], pixels[(i + 1) % count],
                               pixels[j], pixels[(j + 1) % count]):
                raise ValueError('帽子多边形边线不能交叉')
    if cv2.contourArea(pixels) < 16:
        raise ValueError('帽子多边形面积过小')
    return pixels


def polygon_mask(points, width: int, height: int) -> np.ndarray:
    """把多边形顶点画成 ``(height, width)`` 的 0/255 掩码。

    顶点数不足、越界、边线交叉或面积过小都抛中文 ``ValueError``——截取流程需要用户重新框选。
    """
    if not isinstance(width, int) or not isinstance(height, int) or width <= 0 or height <= 0:
        raise ValueError('帽子多边形的目标图片尺寸必须为正整数')
    pixels = _check_polygon(points, width, height)
    mask = np.zeros((height, width), np.uint8)
    cv2.fillPoly(mask, [pixels], 255)
    return mask


def foreground_mask(image: np.ndarray, rect, iterations: int = FOREGROUND_ITERATIONS) -> np.ndarray:
    """用 GrabCut 把 ``rect`` 内的角色从背景里分出来，返回 rect 尺寸的 0/255 掩码。"""
    if not isinstance(image, np.ndarray) or image.ndim != 3 or image.shape[2] != 3:
        raise ValueError('整身前景分割需要 BGR 三通道图像')
    try:
        x, y, w, h = (int(v) for v in rect)
    except (TypeError, ValueError):
        raise ValueError('整身框必须是 (x, y, w, h) 四个整数') from None
    if w <= 0 or h <= 0:
        raise ValueError('整身框的宽高必须为正')
    if x < 0 or y < 0 or x + w > image.shape[1] or y + h > image.shape[0]:
        raise ValueError('整身框必须位于游戏画面内')
    # 四周留出背景边带，GrabCut 才知道框外属于背景；返回时再裁掉边带。
    x0, y0 = max(0, x - FOREGROUND_PAD), max(0, y - FOREGROUND_PAD)
    x1 = min(image.shape[1], x + w + FOREGROUND_PAD)
    y1 = min(image.shape[0], y + h + FOREGROUND_PAD)
    crop = np.ascontiguousarray(image[y0:y1, x0:x1])
    mask = np.zeros(crop.shape[:2], np.uint8)
    background = np.zeros((1, 65), np.float64)
    foreground = np.zeros((1, 65), np.float64)
    cv2.grabCut(crop, mask, (x - x0, y - y0, w, h), background, foreground,
                int(iterations), cv2.GC_INIT_WITH_RECT)
    keep = np.where((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)
    return keep[y - y0:y - y0 + h, x - x0:x - x0 + w]


@dataclass(frozen=True)
class FeatureTemplate:
    """帽子多边形模板（原图与水平镜像各一份，朝向随之取反）。"""

    image: np.ndarray
    mask: np.ndarray
    offset: tuple          # 帽子裁剪左上角 → 名牌中心
    facing: str            # 截取时的角色朝向


class PlayerTemplates:
    """角色模板集合；``ready`` 表示名牌、勋章与偏移都齐备，可供人物识别使用。"""

    def __init__(self, directory, cfg: dict | None = None):
        self.directory = Path(directory)
        cfg = dict(cfg or {})
        self.glyph_s_max = float(cfg.get('glyph_s_max', 60))
        self.glyph_v_min = float(cfg.get('glyph_v_min', 170))
        self.meta: dict = {}
        self.missing: list[str] = []
        self.nametag = None
        self.nametag_glyph_mask = None
        self.nametag_plate_mask = None
        self.medal = None
        self.body = None
        self.body_mask = None
        self.body_offset = None
        self.feature: list[FeatureTemplate] = []
        self.feet_offset = None
        self.medal_offset = None
        self._load()

    # ---- 加载 ----
    def _load(self) -> None:
        self._load_meta()
        self.nametag = _read_image(self.directory / 'nametag.png', cv2.IMREAD_COLOR)
        self.medal = _read_image(self.directory / 'medal.png', cv2.IMREAD_COLOR)
        for name, image in (('nametag', self.nametag), ('medal', self.medal)):
            if image is None or min(image.shape[:2]) < 2:
                self.missing.append(name)
        if self.nametag is not None and min(self.nametag.shape[:2]) >= 2:
            self._split_nametag()
        self._load_body()
        self._load_feature()

    def _load_meta(self) -> None:
        path = self.directory / 'meta.json'
        if not path.is_file():
            self.missing.append('meta')
            return
        try:
            meta = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            self.missing.append('meta')
            return
        if not isinstance(meta, dict):
            raise ValueError('角色模板 meta.json 必须是对象')
        self.meta = meta
        self.feet_offset = _offset(meta.get('feet_offset'), 'feet_offset')
        self.medal_offset = _offset(meta.get('medal_offset'), 'medal_offset')
        if self.feet_offset is None:
            self.missing.append('feet_offset')
        if self.medal_offset is None:
            self.missing.append('medal_offset')

    def _split_nametag(self) -> None:
        """名牌拆成字形掩码（白字）与底板掩码（其余像素，供底板颜色核对）。"""
        hsv = cv2.cvtColor(self.nametag, cv2.COLOR_BGR2HSV)
        saturation, value = hsv[..., 1], hsv[..., 2]
        glyph = (saturation <= self.glyph_s_max) & (value >= self.glyph_v_min)
        self.nametag_glyph_mask = np.where(glyph, 255, 0).astype(np.uint8)
        self.nametag_plate_mask = np.where(glyph, 0, 255).astype(np.uint8)
        if int(self.nametag_glyph_mask.sum()) == 0:
            # 字形掩码为空说明阈值与这张名牌不匹配：模板按不可用处理，不猜默认值也不崩溃
            self.nametag_glyph_mask = self.nametag_plate_mask = None
            self.missing.append('glyph')

    def _load_body(self) -> None:
        body = _read_image(self.directory / 'body.png', cv2.IMREAD_COLOR)
        if body is None:
            return
        mask = _read_image(self.directory / 'body_mask.png', cv2.IMREAD_GRAYSCALE)
        if mask is None or mask.shape != body.shape[:2]:
            mask = np.full(body.shape[:2], 255, np.uint8)
        offset = _offset(self.meta.get('body_offset'), 'body_offset')
        if offset is None:
            return      # 没有偏移就无法反推名牌中心，整身模板不参与
        self.body, self.body_mask, self.body_offset = body, mask, offset

    def _load_feature(self) -> None:
        meta = self.meta.get('feature')
        if not isinstance(meta, dict):
            return
        image = _read_image(self.directory / 'feature.png', cv2.IMREAD_COLOR)
        mask = _read_image(self.directory / 'feature_mask.png', cv2.IMREAD_GRAYSCALE)
        if image is None or mask is None or image.shape[:2] != mask.shape or int(mask.sum()) == 0:
            raise ValueError('帽子模板图片或掩码无效，请重新截取角色模板')
        offset = _offset(meta.get('offset'), '帽子偏移')
        facing = meta.get('facing')
        if offset is None or facing not in ('left', 'right'):
            raise ValueError('帽子模板缺少偏移或朝向，请重新截取角色模板')
        for mirrored in (False, True):
            img = cv2.flip(image, 1) if mirrored else image
            msk = cv2.flip(mask, 1) if mirrored else mask
            off = (image.shape[1] - offset[0], offset[1]) if mirrored else offset
            face = {'left': 'right', 'right': 'left'}[facing] if mirrored else facing
            self.feature.append(FeatureTemplate(img, msk, off, face))

    # ---- 查询 ----
    @property
    def ready(self) -> bool:
        return (self.nametag is not None and self.medal is not None and bool(self.meta)
                and self.nametag_glyph_mask is not None
                and self.feet_offset is not None and self.medal_offset is not None)

    def nametag_center_to_feet(self, center) -> tuple[float, float]:
        """名牌中心 → 脚底屏幕坐标。"""
        if self.feet_offset is None:
            raise ValueError('角色模板缺少 feet_offset，无法换算脚底坐标')
        return (float(center[0]) + self.feet_offset[0], float(center[1]) + self.feet_offset[1])

    def nametag_center_to_medal(self, center) -> tuple[float, float]:
        if self.medal_offset is None:
            raise ValueError('角色模板缺少 medal_offset，无法反推勋章位置')
        return (float(center[0]) + self.medal_offset[0], float(center[1]) + self.medal_offset[1])
