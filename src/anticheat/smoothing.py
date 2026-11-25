"""测谎小游戏鼠标目标点的自适应平滑（One Euro 滤波 + 跟随整形）。

跟踪器每帧给出的图形中心有 1~3px 的来回抖动（29 局 lie-mouse 记录里约 29% 的帧方向反复）。
One Euro 按速度调截止频率：图形慢时强平滑去抖，快时放开跟手，不引入可见延迟。
2026-11-18 用 29 局记录离线评测：min_cutoff 4Hz、beta 0.02 时方向反复 29%→10%，
对中心化参考轨迹的偏差 p90 6.4→6.3px（不变）；再加限速缓冲只会拉大找回后的偏差，故不加。

2026-11-19 在 One Euro 之后加三层整形（PursuitFilter，思路参考外部工具的跟随滤波，只取跟踪质量部分，
不加漂移/手抖等拟人化扰动）：
- 静止死区：目标几乎不动时，小于 deadzone_px 的位移不发，压掉剩下的 1~3px 来回抖；
- 横向限幅：目标在走时，把这一步拆成沿速度方向和垂直方向，只限垂直分量的速度，前进方向不限；
- 进场滑入：开局或隔太久重新找到目标时，从光标/上次落点用 entry_s 平滑过去，不一下跳到目标上。
"""
from __future__ import annotations

import math


def _alpha(cutoff_hz: float, dt: float) -> float:
    r = 2.0 * math.pi * cutoff_hz * dt
    return r / (r + 1.0)


class OneEuroFilter2D:
    def __init__(self, min_cutoff_hz: float = 4.0, beta: float = 0.02, d_cutoff_hz: float = 1.0,
                 max_dt: float = 0.25):
        self.min_cutoff, self.beta, self.d_cutoff = float(min_cutoff_hz), float(beta), float(d_cutoff_hz)
        self.max_dt = max_dt     # 隔太久（暂停/中断后）不沿用旧状态，直接从新点开始
        self.reset()

    def reset(self) -> None:
        self._t = self._x = self._y = None
        self._dx = self._dy = 0.0

    @property
    def velocity(self) -> tuple[float, float]:
        """当前速度估计（px/s，已低通）。"""
        return self._dx, self._dy

    def __call__(self, x: float, y: float, t: float) -> tuple[float, float]:
        if self._t is None or t - self._t > self.max_dt:
            self._t, self._x, self._y, self._dx, self._dy = t, float(x), float(y), 0.0, 0.0
            return self._x, self._y
        if t <= self._t:         # 同一时刻重复调用：不更新
            return self._x, self._y
        dt = t - self._t
        a = _alpha(self.d_cutoff, dt)
        self._dx += a * ((x - self._x) / dt - self._dx)
        self._dy += a * ((y - self._y) / dt - self._dy)
        a = _alpha(self.min_cutoff + self.beta * math.hypot(self._dx, self._dy), dt)
        self._x += a * (x - self._x)
        self._y += a * (y - self._y)
        self._t = t
        return self._x, self._y


class PursuitFilter:
    """One Euro 之后的跟随整形：静止死区、横向限幅、进场滑入。各项设 0 即关闭。"""

    def __init__(self, euro: OneEuroFilter2D | None = None, deadzone_px: float = 1.5,
                 still_speed: float = 40.0, lateral_speed: float = 0.0, moving_speed: float = 120.0,
                 entry_s: float = 0.0, max_dt: float = 0.25):
        self.euro = euro or OneEuroFilter2D(max_dt=max_dt)
        self.deadzone_px = float(deadzone_px)    # 静止时小于这个位移不动
        self.still_speed = float(still_speed)    # 速度估计低于此（px/s）算静止
        self.lateral_speed = float(lateral_speed)  # 走动时垂直方向最快 px/s；0=不限
        self.moving_speed = float(moving_speed)  # 速度估计高于此（px/s）才有可信的前进方向
        self.entry_s = float(entry_s)            # 进场滑入时长；0=直接跳到目标
        self.max_dt = float(max_dt)
        self.reset()

    # 供 MouseFollower/core 读取与测试
    @property
    def min_cutoff(self) -> float:
        return self.euro.min_cutoff

    @property
    def beta(self) -> float:
        return self.euro.beta

    def reset(self) -> None:
        self.euro.reset()
        self._t = None
        self._out: tuple[float, float] | None = None
        self._entry: tuple[float, float, float] | None = None   # (起点 x, 起点 y, 开始时刻)

    def __call__(self, x: float, y: float, t: float,
                 origin: tuple[float, float] | None = None) -> tuple[float, float]:
        """origin：开局时光标所在的客户区坐标（用于进场滑入）；重新找回时用上次落点。"""
        if self._t is not None and t <= self._t:
            return self._out
        fresh = self._t is None or t - self._t > self.max_dt
        dt = 0.0 if fresh else t - self._t
        fx, fy = self.euro(x, y, t)
        self._t = t
        if fresh:
            start = self._out if self._out is not None else origin
            self._entry = None
            if start is not None and self.entry_s > 0:
                self._entry = (float(start[0]), float(start[1]), t)
                self._out = (float(start[0]), float(start[1]))
            else:
                self._out = (fx, fy)
                return self._out
        if self._entry is not None:
            sx, sy, t0 = self._entry
            w = (t - t0) / self.entry_s
            if w < 1.0:
                w = w * w * (3 - 2 * w)          # smoothstep：起止都缓
                self._out = (sx + (fx - sx) * w, sy + (fy - sy) * w)
                return self._out
            self._entry = None
        ox, oy = self._out
        ddx, ddy = fx - ox, fy - oy
        vx, vy = self.euro.velocity
        speed = math.hypot(vx, vy)
        if self.deadzone_px > 0 and speed < self.still_speed and math.hypot(ddx, ddy) < self.deadzone_px:
            return self._out
        if self.lateral_speed > 0 and speed >= self.moving_speed and dt > 0:
            ux, uy = vx / speed, vy / speed
            along = ddx * ux + ddy * uy
            lx, ly = ddx - along * ux, ddy - along * uy
            lat, cap = math.hypot(lx, ly), self.lateral_speed * dt
            if lat > cap:
                lx, ly = lx * cap / lat, ly * cap / lat
            ddx, ddy = along * ux + lx, along * uy + ly
        self._out = (ox + ddx, oy + ddy)
        return self._out
