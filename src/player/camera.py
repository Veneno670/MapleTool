"""镜头模型：视觉锚点 + 背景位移 → 屏幕↔世界换算与误差预算（06A §7.1、§7.3）。

记 ``C`` 为屏幕原点对应的世界坐标，``k`` 为世界像素/屏幕像素：

    世界 = C + 屏幕 × k        屏幕 = (世界 − C) / k

接受视觉证据的那一帧建立锚点；之后 ``C_t = C_ref − B_t × k``，``B_t`` 是相对背景参考画面的
位移（场景向右移为正）。镜头位置只由视觉锚点和背景位移决定，不假设镜头线性跟随人物——
镜头实际是死区跟随，到地图边缘还会被夹住。
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class CameraEstimate:
    feet: tuple[float, float]
    error: tuple[float, float]
    origin: tuple[float, float]       # 本帧屏幕原点的世界坐标 C_t
    terms: dict                        # 误差分量（诊断）

    @property
    def radius(self) -> float:
        return max(self.error)


class CameraModel:
    def __init__(self, params, scale: float):
        if not (isinstance(scale, (int, float)) and math.isfinite(scale) and scale > 0):
            raise ValueError('perception.screen_to_world 必须是正的有限数')
        self.p, self.k = params, float(scale)
        self.reset()

    def reset(self):
        self._origin = None       # 背景参考画面时刻的 C（即 B=0 时的 C）
        self._world0 = None
        self._anchor_error = 0.
        self._chain0 = self._residual0 = 0.
        self.strong = False

    @property
    def anchored(self) -> bool:
        return self._origin is not None

    def anchor(self, feet_screen, feet_world, strong: bool, shift=None):
        """用本帧接受的视觉脚底建立锚点。

        ``shift`` 为本帧相对背景参考的测量结果；为空表示调用方刚把本帧设为新参考（B=0）。
        """
        k = self.k
        bx, by = (shift.dx, shift.dy) if shift is not None else (0., 0.)
        self._origin = (feet_world[0]-feet_screen[0]*k+bx*k, feet_world[1]-feet_screen[1]*k+by*k)
        self._world0 = (float(feet_world[0]), float(feet_world[1]))
        self.strong = bool(strong)
        self._anchor_error = self.p.anchor_error_strong_px if strong else self.p.anchor_error_weak_px
        self._chain0 = shift.chain_error if shift is not None else 0.
        self._residual0 = shift.residual if shift is not None else 0.

    @property
    def anchor_error(self) -> float:
        return self._anchor_error

    def origin(self, shift):
        k = self.k
        return (self._origin[0]-shift.dx*k, self._origin[1]-shift.dy*k)

    def to_screen(self, world, shift):
        cx, cy = self.origin(shift)
        return ((world[0]-cx)/self.k, (world[1]-cy)/self.k)

    def estimate(self, world, shift, step) -> CameraEstimate | None:
        """本帧自己的屏幕脚底估计与每轴误差；镜头未锚定或背景未测出时返回 ``None``。"""
        if self._origin is None or shift is None or not shift.ok:
            return None
        k, p = self.k, self.p
        feet = self.to_screen(world, shift)
        if step is None or len(step) != 2 or not all(math.isfinite(v) and v > 0 for v in step):
            return None
        scene = max(0., shift.chain_error-self._chain0)+shift.residual+self._residual0
        terms = {'anchor': self._anchor_error,
                 'quantum': (step[0]/2/k, step[1]/2/k), 'scene': scene,
                 'scale': (p.scale_error_ratio*abs(world[0]-self._world0[0])/k,
                           p.scale_error_ratio*abs(world[1]-self._world0[1])/k)}
        error = tuple(self._anchor_error+terms['quantum'][i]+scene+terms['scale'][i] for i in range(2))
        if not all(math.isfinite(v) for v in (*feet, *error)):
            return None
        return CameraEstimate(feet, error, self.origin(shift), terms)
