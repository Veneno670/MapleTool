"""角色模板截取用的掩码工具：帽子多边形掩码、整身 GrabCut 前景。

模板的读取与识别在 ``src.player.standalone.templates``。
"""

from __future__ import annotations

import math

import cv2
import numpy as np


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
