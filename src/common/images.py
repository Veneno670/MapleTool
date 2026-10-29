"""图像文件读写的小工具。"""
from __future__ import annotations

from pathlib import Path

import cv2


def save_png(path: Path, image) -> None:
    ok, buf = cv2.imencode(".png", image, [cv2.IMWRITE_PNG_COMPRESSION, 1])
    if not ok:
        raise RuntimeError(f"PNG 编码失败: {path}")
    buf.tofile(str(path))  # 兼容中文路径
