"""角色模板加载与模板截取用的掩码工具（06A §5.1）。

模板目录由 ``character.template_dir`` 指定（越界检查在 ``PerceptionEngine``）。偏移量全部以
**名牌中心**为基准，见 06A §4。本文件只做读取与派生掩码，不做匹配。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

REQUIRED = ('nametag', 'medal', 'meta')


def polygon_mask(points, w: int, h: int) -> np.ndarray:
    """多边形 → ``h×w`` 的 0/255 掩码；给帽子模板截取用。非法多边形抛中文 ``ValueError``。"""
    if isinstance(w, bool) or isinstance(h, bool) or not isinstance(w, int) or not isinstance(h, int) \
            or w <= 0 or h <= 0:
        raise ValueError('掩码尺寸必须是正整数')
    try:
        pts = [(float(x), float(y)) for x, y in points]
    except (TypeError, ValueError):
        raise ValueError('多边形顶点必须是 (x, y) 坐标') from None
    if len(pts) < 3:
        raise ValueError('多边形至少需要 3 个顶点')
    if not all(math.isfinite(x) and math.isfinite(y) for x, y in pts):
        raise ValueError('多边形顶点必须是有限数')
    if not all(0 <= x <= w and 0 <= y <= h for x, y in pts):
        raise ValueError('多边形顶点超出图片范围')
    if _self_intersects(pts):
        raise ValueError('多边形的边不能交叉')
    mask = np.zeros((h, w), np.uint8)
    cv2.fillPoly(mask, [np.round(np.asarray(pts)).astype(np.int32)], 255)
    if np.count_nonzero(mask) < 16:
        raise ValueError('多边形面积太小（至少 16 像素）')
    return mask


def _self_intersects(pts) -> bool:
    def cross(o, a, b):
        return (a[0]-o[0])*(b[1]-o[1]) - (a[1]-o[1])*(b[0]-o[0])

    def proper(p1, p2, q1, q2):
        d1, d2 = cross(q1, q2, p1), cross(q1, q2, p2)
        d3, d4 = cross(p1, p2, q1), cross(p1, p2, q2)
        return d1*d2 < 0 and d3*d4 < 0

    edges = [(pts[i], pts[(i+1) % len(pts)]) for i in range(len(pts))]
    for i, (a1, a2) in enumerate(edges):
        for j in range(i+1, len(edges)):
            # 相邻边共享顶点，不算交叉
            if j == i+1 or (i == 0 and j == len(edges)-1):
                continue
            if proper(a1, a2, *edges[j]):
                return True
    return False


def foreground_mask(image: np.ndarray, rect) -> np.ndarray:
    """在 ``rect`` 内用 GrabCut 分离角色前景，返回 rect 尺寸的 0/255 掩码。"""
    if not isinstance(image, np.ndarray) or image.dtype != np.uint8 or image.ndim != 3 or image.shape[2] != 3:
        raise ValueError('截图必须是 BGR uint8')
    try:
        x, y, w, h = (int(v) for v in rect)
    except (TypeError, ValueError):
        raise ValueError('前景框必须是 (x, y, w, h)') from None
    H, W = image.shape[:2]
    if w < 4 or h < 4 or x < 0 or y < 0 or x+w > W or y+h > H:
        raise ValueError('前景框超出图片或太小')
    # 给 GrabCut 留一圈背景：框外 8 像素（贴图边时就少留）
    pad = 8
    x0, y0, x1, y1 = max(0, x-pad), max(0, y-pad), min(W, x+w+pad), min(H, y+h+pad)
    crop = image[y0:y1, x0:x1]
    mask = np.zeros(crop.shape[:2], np.uint8)
    inner = (x-x0, y-y0, w, h)
    bgd, fgd = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
    try:
        cv2.grabCut(crop, mask, inner, bgd, fgd, 3, cv2.GC_INIT_WITH_RECT)
    except cv2.error:
        return np.zeros((h, w), np.uint8)
    fg = np.where((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)
    return np.ascontiguousarray(fg[y-y0:y-y0+h, x-x0:x-x0+w])


def glyph_mask(image: np.ndarray, s_max: float, v_min: float) -> np.ndarray:
    """名牌/勋章上的白色文字像素。

    装饰名牌两端的云朵也是白色，而且是同款名牌共用的装饰，没有区分度；所以只保留
    **不接触模板边界**的白色连通域。全部接触边界（极少见）时退回全部白色像素。
    """
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    white = ((hsv[..., 1] <= s_max) & (hsv[..., 2] >= v_min)).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(white, connectivity=8)
    h, w = white.shape
    keep = np.zeros_like(white, bool)
    for i in range(1, count):
        x, y, bw, bh = stats[i, :4]
        if x > 0 and y > 0 and x+bw < w and y+bh < h:
            keep |= labels == i
    return keep if keep.any() else white.astype(bool)


@dataclass(frozen=True)
class TextTemplate:
    """名牌或勋章上“文字区域”的匹配模板：灰度文字块 + 底板像素与颜色。"""
    gray: np.ndarray            # 文字框内灰度（float32）
    color: np.ndarray           # 文字框内 BGR
    plate: np.ndarray           # 文字框内底板像素（非字形）布尔掩码
    box: tuple[int, int, int, int]   # 文字框在整张模板里的 (x, y, w, h)
    columns: tuple[tuple[int, int], ...]   # 三段分段在文字框内的列区间 [x0, x1)


def text_template(image: np.ndarray, s_max: float, v_min: float) -> TextTemplate | None:
    """没有任何白色文字像素时返回 ``None``：这样的模板没有区分度，不能用来确认身份。"""
    glyph = glyph_mask(image, s_max, v_min)
    if np.count_nonzero(glyph) < 4:
        return None
    ys, xs = np.nonzero(glyph)
    h, w = glyph.shape
    x0, x1 = max(0, int(xs.min())-1), min(w, int(xs.max())+2)
    y0, y1 = max(0, int(ys.min())-1), min(h, int(ys.max())+2)
    crop = image[y0:y1, x0:x1]
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY).astype(np.float32)
    plate = ~glyph[y0:y1, x0:x1]
    # 三段按字形像素的列分布等分，保证每段都含有文字而不是只有底板
    cols = np.nonzero(glyph[y0:y1, x0:x1].any(axis=0))[0]
    edges = [int(cols[min(len(cols)-1, round(i*len(cols)/3))]) for i in range(3)] + [x1-x0]
    edges[0] = 0
    columns = tuple((edges[i], max(edges[i]+2, edges[i+1])) for i in range(3))
    return TextTemplate(gray, crop.copy(), plate, (x0, y0, x1-x0, y1-y0), columns)


def _image(path: Path, flags=cv2.IMREAD_COLOR):
    if not path.is_file():
        return None
    data = np.fromfile(str(path), np.uint8)
    image = cv2.imdecode(data, flags) if data.size else None
    return image


def _offset(meta: dict, key: str):
    value = meta.get(key)
    if (isinstance(value, (list, tuple)) and len(value) == 2
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                    for v in value)):
        return float(value[0]), float(value[1])
    return None


class PlayerTemplates:
    """一个角色的全部模板。``ready`` 为假时人物识别每帧输出 ``templates_missing``。"""

    def __init__(self, directory: Path, glyph_s_max: float, glyph_v_min: float):
        self.directory = Path(directory).resolve()
        self.missing: list[str] = []
        self.nametag = _image(self.directory/'nametag.png')
        self.medal = _image(self.directory/'medal.png')
        meta = {}
        meta_path = self.directory/'meta.json'
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                meta = None
        else:
            meta = None
        self.meta = meta if isinstance(meta, dict) else {}
        self.feet_offset = _offset(self.meta, 'feet_offset')
        self.medal_offset = _offset(self.meta, 'medal_offset')
        if self.nametag is None or min(self.nametag.shape[:2]) < 4:
            self.missing.append('nametag'); self.nametag = None
        if self.medal is None or min(self.medal.shape[:2]) < 4:
            self.missing.append('medal'); self.medal = None
        if meta is None or self.feet_offset is None or self.medal_offset is None:
            self.missing.append('meta')
        self.name_text = self.medal_text = None
        if self.nametag is not None:
            self.name_text = text_template(self.nametag, glyph_s_max, glyph_v_min)
            if self.name_text is None:
                self.missing.append('nametag_glyph')
        if self.medal is not None:
            self.medal_text = text_template(self.medal, glyph_s_max, glyph_v_min)
            if self.medal_text is None:
                self.missing.append('medal_glyph')

        # 可选：整身模板（带前景掩码）
        self.body = _image(self.directory/'body.png')
        self.body_mask = _image(self.directory/'body_mask.png', cv2.IMREAD_GRAYSCALE)
        self.body_offset = _offset(self.meta, 'body_offset')
        if (self.body is None or self.body_mask is None or self.body_offset is None
                or self.body.shape[:2] != self.body_mask.shape[:2]
                or np.count_nonzero(self.body_mask) < 16):
            self.body = self.body_mask = self.body_offset = None
        # 可选：帽子多边形
        self.feature = _image(self.directory/'feature.png')
        self.feature_mask = _image(self.directory/'feature_mask.png', cv2.IMREAD_GRAYSCALE)
        feature = self.meta.get('feature') if isinstance(self.meta.get('feature'), dict) else {}
        self.feature_offset = _offset(feature, 'offset')
        self.feature_facing = feature.get('facing') if feature.get('facing') in ('left', 'right') else None
        if (self.feature is None or self.feature_mask is None or self.feature_offset is None
                or self.feature.shape[:2] != self.feature_mask.shape[:2]
                or np.count_nonzero(self.feature_mask) < 16):
            self.feature = self.feature_mask = self.feature_offset = None
            self.feature_facing = None

    @property
    def ready(self) -> bool:
        return not self.missing
