"""右上角状态栏读增益剩余时间（docs/backlog/MOB_CHASE.md §4.9「吃花」）：只读截图，不按键。

图标位置会随其他增益增减和刷新换格，每次都在整条栏里找。剩余时间按图标「从下往上变灰」的行数估：
11-03 录像（.runtime/recordings/buffbar/20261103-195353）里灰行数与已过时间成正比，32 行≈加成时长，
误差约 ±4 秒；刷新后灰行归零。图标找不到视为加成已经不在。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
DEFAULTS = {'skill_id': '2311003', 'duration_s': 120., 'roi': [700, 0, 666, 44], 'min_score': .62,
            'dark_ratio': .75}


@dataclass(frozen=True)
class BuffReading:
    found: bool
    remaining_s: float          # 找不到时为 0
    score: float = 0.
    x: int | None = None        # 图标左上角屏幕 x
    dark_rows: int = 0
    timestamp: float | None = None

    def brief(self):
        return {'found': self.found, 'remaining_s': round(self.remaining_s, 1), 'score': round(self.score, 3),
                'x': self.x, 'dark_rows': self.dark_rows}


class BuffReader:
    def __init__(self, cfg=None, template=None):
        self.opts = {**DEFAULTS, **(cfg or {})}
        if template is None:
            path = ROOT/'data'/'templates'/'buffs'/f"{self.opts['skill_id']}.png"
            template = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
            if template is None:
                raise FileNotFoundError(f'缺少增益图标模板：{path}')
        bgr = template[:, :, :3] if template.ndim == 3 else cv2.cvtColor(template, cv2.COLOR_GRAY2BGR)
        self.gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY).astype(np.float32)
        self.rows = self.gray.shape[0]
        self.top = cv2.convertScaleAbs(self.gray[:min(18, self.rows)])    # 只用上部：左下角是倒计时数字
        width = self.gray.shape[1]
        self.columns = slice(width//2, width-2)                           # 右半边：避开数字

    def read(self, image, timestamp=None):
        x0, y0, w, h = (int(v) for v in self.opts['roi'])
        height, width = image.shape[:2]
        x0, y0 = max(0, min(x0, width-1)), max(0, min(y0, height-1))
        crop = image[y0:min(height, y0+h), x0:min(width, x0+w)]
        if crop.shape[0] < self.rows or crop.shape[1] < self.gray.shape[1]:
            return BuffReading(False, 0., timestamp=timestamp)
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop
        result = cv2.matchTemplate(gray, self.top, cv2.TM_CCOEFF_NORMED)
        _, score, _, (x, y) = cv2.minMaxLoc(result)
        if score < self.opts['min_score']:
            return BuffReading(False, 0., float(score), timestamp=timestamp)
        patch = gray[y:y+self.rows, x:x+self.gray.shape[1]].astype(np.float32)
        rows = min(patch.shape[0], self.rows)
        ratio = (patch[:rows, self.columns].mean(axis=1)+1)/(self.gray[:rows, self.columns].mean(axis=1)+1)
        dark = int((ratio < self.opts['dark_ratio']).sum())
        remaining = float(self.opts['duration_s'])*max(0., 1.-dark/self.rows)
        return BuffReading(True, remaining, float(score), x0+int(x), dark, timestamp)
