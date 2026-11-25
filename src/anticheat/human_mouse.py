"""用户 human_mouse.py 的 Mode B：OU 漂移、非线性增益和三次 Bézier 追踪。

保留 B 的轨迹公式与参数，采用原版外部发送模式的逐帧进场；不 sleep、
不调用 Win32 或发送输入。MouseFollower 提供屏幕坐标及光标反馈，负责权限、
中断与 Win32/ESP32 分发。超过 250ms 未更新时重新进场，不沿用旧速度。
"""
from __future__ import annotations

import math
import random

import numpy as np


class HumanPursuitFilter:
    """每次 step 计算一个屏幕位置；调度频率由现有检测循环决定。"""

    def __init__(self, rng=None):
        self.rng = rng if rng is not None else random
        self.reset()

    def reset(self) -> None:
        self.drift = np.zeros(2, dtype=np.float64)
        self.velocity = np.zeros(2, dtype=np.float64)
        self.last_pos = self.prev_target_raw = self.last_time = None
        self.active_tracking = False
        self.arc_phase = self.rng.uniform(0.0, 2.0 * math.pi)

    def step(self, target_screen_point, current_time: float,
             cursor=None) -> tuple[float, float]:
        """cursor 为实际屏幕光标位置；无法读取时用上次输出。"""
        now = float(current_time)
        if self.last_time is not None:
            if now <= self.last_time:
                return tuple(float(v) for v in self.last_pos)
            if now - self.last_time > 0.25:
                self.reset()
        dt = 0.016 if self.last_time is None else max(0.001, min(0.1, now - self.last_time))
        self.last_time = now
        was_active = self.active_tracking
        g_raw = np.array(target_screen_point, dtype=np.float64)
        target_speed = (0.0 if self.prev_target_raw is None else
                        min(1200.0, float(np.linalg.norm(g_raw - self.prev_target_raw)) / dt))
        self.prev_target_raw = g_raw.copy()
        stationary = target_speed < 30.0

        if not was_active:
            self.drift.fill(0.0)
            self.velocity.fill(0.0)
        else:
            theta, sigma, max_drift = (3.0, 0.85, 1.5) if stationary else (2.2, 2.4, 5.0)
            eta = np.array([self.rng.gauss(0.0, 1.0), self.rng.gauss(0.0, 1.0)])
            self.drift += -theta * self.drift * dt + sigma * math.sqrt(dt) * eta
            drift_norm = float(np.linalg.norm(self.drift))
            if drift_norm > max_drift:
                self.drift *= max_drift / drift_norm
        g = g_raw + self.drift
        if cursor is not None:
            c0 = np.array(cursor, dtype=np.float64)
        elif self.last_pos is not None:
            c0 = self.last_pos.copy()
        else:
            c0 = g_raw.copy()
        error = g - c0
        dist = float(np.linalg.norm(error))
        self.active_tracking = True

        # 原版 apply_cursor=False 分支：每帧滑入一步，避免在检测线程里等待。
        if not was_active and dist > 24.0:
            # 原版 max(48, ...) 在距目标 24~48px 时可能越过终点，故限制到 dist。
            cap = min(dist, max(48.0, min(dist * 0.42, 2400.0 * dt)))
            direction = error / dist
            normal = np.array([-direction[1], direction[0]])
            pos = c0 + cap * direction + 0.04 * cap * math.sin(self.arc_phase) * normal
            return self._finish(pos)

        if dist < (1.6 if stationary else 1.2):
            self.velocity *= 0.2 if stationary else 0.6
            return self._finish(c0)

        if stationary:
            self.velocity *= 0.20
            if dist > 60.0:
                cap = max(55.0, min(dist * 0.48, 2600.0 * dt))
                self.velocity.fill(0.0)
                return self._finish(c0 + cap * error / dist)

        if dist < 10.0:
            alpha = 0.30 + 0.16 * dist / 10.0
        elif dist <= 65.0:
            alpha = 0.46 + 0.39 * (dist - 10.0) / 55.0
        else:
            alpha = min(0.92, 0.85 + 0.07 * (dist - 65.0) / 100.0)
        u = max(0.0, min(1.0, 10.0 * alpha**3 - 15.0 * alpha**4 + 6.0 * alpha**5))

        direction = error / dist
        normal = np.array([-direction[1], direction[0]])
        s = 0.0 if stationary else math.sin(now * 1.6 + self.arc_phase)
        tangent = 0.33 * self.velocity * dt
        forward = max(0.0, min(0.45 * dist, float(np.dot(tangent, direction))))
        lat_cap = min(0.18 * dist, 12.0)
        lateral = max(-lat_cap, min(lat_cap, float(np.dot(tangent, normal))))
        p1 = c0 + forward * direction + (lateral + s * 0.05 * dist) * normal
        p2 = c0 + 0.72 * error + s * 0.025 * dist * normal
        pos = ((1.0 - u)**3 * c0 + 3.0 * (1.0 - u)**2 * u * p1
               + 3.0 * (1.0 - u) * u**2 * p2 + u**3 * g)

        raw_vel = (pos - c0) / dt
        vel_cap = 180.0 if stationary else max(900.0, 1.5 * target_speed)
        raw_speed = float(np.linalg.norm(raw_vel))
        if raw_speed > vel_cap:
            raw_vel *= vel_cap / raw_speed
        self.velocity = 0.35 * self.velocity + 0.65 * raw_vel
        return self._finish(pos)

    def _finish(self, pos) -> tuple[float, float]:
        self.last_pos = pos.copy()
        return float(pos[0]), float(pos[1])
