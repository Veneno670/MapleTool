"""镜头模型与位置估计（06A §7）：锚点 + 背景位移 → 屏幕↔世界换算与误差预算。

世界 = C + 屏幕 × k，屏幕 = (世界 − C) / k；C 是屏幕原点对应的世界坐标（镜头位置）。
锚点那一帧由视觉证据给出 ``C0 = W0 − S0 × k``，之后 ``C_t = C0 − B_t × k``，其中 ``B_t`` 是
当前帧相对锚点参考画面的背景位移。**不使用“镜头线性跟随”的假设**：镜头是死区跟随 + 地图边缘
夹住，线性模型会把正确的自己判成误检（06A §7.1）。

误差按轴独立累加：锚点误差 + 小地图量化 + 参考链/本帧残差 + 比例误差。
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class CameraEstimate:
    """一帧的估计位置与误差；``usable=False`` 时坐标仍给出，但不得用于攻击几何。"""

    feet_screen: tuple
    error: tuple          # (ex, ey) 屏幕像素半宽
    usable: bool
    reason: str = ''

    def brief(self) -> dict:
        return {'feet_screen': [round(v, 2) for v in self.feet_screen],
                'error_screen': [round(v, 2) for v in self.error],
                'usable': self.usable, 'reason': self.reason}


class CameraModel:
    """视觉锚点 + 背景位移的位置换算器；一个锚点对应一次 ``anchor()``。"""

    def __init__(self, params, screen_to_world: float):
        try:
            scale = float(screen_to_world)
        except (TypeError, ValueError, OverflowError):
            raise ValueError('屏幕↔世界比例必须是实数') from None
        if not math.isfinite(scale) or scale <= 0:
            raise ValueError('屏幕↔世界比例必须是有限正数')
        self.params = params
        self.scale = scale
        self._origin = None      # C0：屏幕原点对应的世界坐标
        self._world = None       # W0
        self._screen = None      # S0
        self._error = None       # 锚点误差（每轴）
        self.ts = None

    @property
    def anchored(self) -> bool:
        return self._origin is not None

    @property
    def world(self):
        return self._world

    def reset(self) -> None:
        self._origin = self._world = self._screen = self._error = None
        self.ts = None

    # ---- 锚点 ----
    def anchor(self, world, screen, ts: float, *, strong: bool) -> None:
        """用一次视觉证据重建锚点；``strong`` 决定锚点误差预算。"""
        world = (float(world[0]), float(world[1]))
        screen = (float(screen[0]), float(screen[1]))
        if not all(math.isfinite(v) for v in (*world, *screen, float(ts))):
            raise ValueError('视觉锚点必须是有限数值')
        error = self.params.anchor_error_strong_px if strong else self.params.anchor_error_weak_px
        self._world, self._screen = world, screen
        self._origin = (world[0] - screen[0] * self.scale,
                        world[1] - screen[1] * self.scale)
        self._error = (float(error), float(error))
        self.ts = float(ts)

    def origin(self, shift) -> tuple[float, float]:
        """本帧镜头位置 C_t = C0 − B × k（``shift`` 是 (dx, dy) 屏幕位移）。"""
        if self._origin is None:
            raise ValueError('尚未建立视觉锚点')
        return (self._origin[0] - float(shift[0]) * self.scale,
                self._origin[1] - float(shift[1]) * self.scale)

    # ---- 估计 ----
    def estimate(self, world, shift, *, pose_step=None, scene_residual: float = 0.0,
                 frame_size=None) -> CameraEstimate:
        """由本帧世界坐标与背景位移给出自己的屏幕位置与误差（每轴半宽）。"""
        if self._origin is None:
            raise ValueError('尚未建立视觉锚点')
        try:
            world = (float(world[0]), float(world[1]))
            dx, dy = float(shift[0]), float(shift[1])
            residual = float(scene_residual)
        except (TypeError, ValueError, IndexError, OverflowError):
            return CameraEstimate((0., 0.), (math.inf, math.inf), False, 'invalid_input')
        if not all(math.isfinite(v) for v in (*world, dx, dy, residual)) or residual < 0:
            return CameraEstimate((0., 0.), (math.inf, math.inf), False, 'invalid_input')
        origin = self.origin((dx, dy))
        screen = ((world[0] - origin[0]) / self.scale, (world[1] - origin[1]) / self.scale)
        quantum_x, quantum_y = self._quantum(pose_step)
        travel = math.dist(world, self._world) / self.scale
        scale_error = self.params.scale_error_ratio * travel
        scene_error = scene_residual      # 参考链累计残差 + 本帧残差，由调用方合并且非负
        ex = self._error[0] + quantum_x + scene_error + scale_error
        ey = self._error[1] + quantum_y + scene_error + scale_error
        reason = ''
        usable = True
        if max(ex, ey) > self.params.max_error_px:
            usable, reason = False, 'error_over_limit'
        elif frame_size is not None and not (0 <= screen[0] < frame_size[0]
                                             and 0 <= screen[1] < frame_size[1]):
            usable, reason = False, 'outside_frame'
        return CameraEstimate(screen, (ex, ey), usable, reason)

    def _quantum(self, pose_step) -> tuple[float, float]:
        """小地图量化：半个 canvas 像素对应的屏幕像素（看不出来的细小位移）。"""
        if pose_step is None:
            return (0., 0.)
        try:
            step_x, step_y = (float(v) for v in pose_step)
        except (TypeError, ValueError, OverflowError):
            return (0., 0.)
        if not (math.isfinite(step_x) and math.isfinite(step_y)) or min(step_x, step_y) < 0:
            return (0., 0.)
        return (step_x / 2. / self.scale, step_y / 2. / self.scale)

    # ---- 一致性检查 ----
    def world_jumped(self, previous, current) -> bool:
        """相邻帧世界坐标跳变超过上限说明定位异常（06A §7.4 第 6 条）。"""
        if previous is None or current is None:
            return False
        try:
            distance = math.dist((float(previous[0]), float(previous[1])),
                                 (float(current[0]), float(current[1])))
        except (TypeError, ValueError, IndexError, OverflowError):
            return False
        return math.isfinite(distance) and distance > self.params.max_world_jump_px

    def error_ok(self, error) -> bool:
        """误差是否在可用上限内（每轴独立）。"""
        try:
            ex, ey = (float(v) for v in error)
        except (TypeError, ValueError, OverflowError):
            return False
        return (math.isfinite(ex) and math.isfinite(ey) and 0 <= max(ex, ey)
                <= self.params.max_error_px)
