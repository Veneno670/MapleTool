"""石盘区域四向对称变换（防背板）及坐标正/逆映射。

仅对石盘 ROI 内部做水平镜像 / 垂直镜像 / 180° 旋转，窗口外框与界面文字保持正常；
四种变换均为对合变换（正变换 == 逆变换），把采集到的手玩坐标无损还原回原视频坐标系。
"""
from __future__ import annotations

import numpy as np

TRANSFORMS = ("none", "flip_h", "flip_v", "rot180")
TRANSFORM_LABELS = {
    "none": "原图",
    "flip_h": "水平镜像",
    "flip_v": "垂直镜像",
    "rot180": "180° 旋转",
}


def transform_point(x: float, y: float, roi: tuple[int, int, int, int] | list[int] | None,
                    mode: str) -> tuple[float, float]:
    """将客户区坐标 (x, y) 在 roi 内按 mode 映射（正/逆变换相同）。"""
    if mode == "none" or roi is None:
        return float(x), float(y)
    if mode not in TRANSFORMS:
        raise ValueError(f"未知变换模式：{mode}")
    x0, y0, w, h = (float(v) for v in roi)
    nx, ny = float(x), float(y)
    if mode in ("flip_h", "rot180"):
        nx = 2.0 * x0 + (w - 1.0) - nx
    if mode in ("flip_v", "rot180"):
        ny = 2.0 * y0 + (h - 1.0) - ny
    return nx, ny


def transform_frame(frame: np.ndarray, roi: tuple[int, int, int, int] | list[int] | None,
                    mode: str) -> np.ndarray:
    """对帧中的石盘 ROI 做对称变换，返回新数组（原帧不被修改）。"""
    if mode == "none" or roi is None:
        return frame
    if mode not in TRANSFORMS:
        raise ValueError(f"未知变换模式：{mode}")
    x0, y0, w, h = (int(v) for v in roi)
    fh, fw = frame.shape[:2]
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(fw, x0 + w), min(fh, y0 + h)
    if x1 <= x0 or y1 <= y0:
        return frame
    out = frame.copy()
    patch = out[y0:y1, x0:x1]
    if mode == "flip_h":
        out[y0:y1, x0:x1] = patch[:, ::-1]
    elif mode == "flip_v":
        out[y0:y1, x0:x1] = patch[::-1, :]
    elif mode == "rot180":
        out[y0:y1, x0:x1] = patch[::-1, ::-1]
    return out


def point_in_roi(x: float, y: float, roi: tuple[int, int, int, int] | list[int] | None) -> bool:
    if roi is None:
        return True
    x0, y0, w, h = roi
    return x0 <= x < x0 + w and y0 <= y < y0 + h
