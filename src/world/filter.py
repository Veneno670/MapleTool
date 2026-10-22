"""InputAwareHorizontalKalman（设计 01 §7）：状态 [x, vx]，方向键作为控制输入，小地图量化观测按区间处理。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class KalmanParams:
    v_max: float
    push_accel: float
    drag_accel: float
    process_accel_noise: float
    measurement_noise_floor: float
    max_dt: float
    reanchor_min: float
    reanchor_steps: float
    stationary_s: float

    @classmethod
    def from_cfg(cls, c: dict, phys: dict, map_doc: dict | None = None) -> KalmanParams:
        """v_max / push_accel / drag_accel 为 0 时取客户端走速、walkForce/mass、walkDrag/mass。"""
        from src.topology.builder import Physics
        p = Physics.from_cfg(phys, map_doc)
        derived = {"v_max": p.walk_speed, "push_accel": p.walk_accel, "drag_accel": p.walk_decel}
        return cls(**{k: float(c.get(k) or derived[k]) if k in derived else float(c[k])
                      for k in cls.__dataclass_fields__})


class InputAwareHorizontalKalman:
    def __init__(self, params: KalmanParams, step_px: float):
        self.p = params
        self.step = float(step_px)            # 小地图 1px 对应的世界 px（量化步长）
        self.x: float | None = None
        self.v = 0.0
        self.P = [[0.0, 0.0], [0.0, 0.0]]
        self.direction = 0                    # -1 左 / 0 / +1 右
        self.t: float | None = None
        self._stable_since: float | None = None
        self._last_raw: float | None = None

    def set_direction(self, direction: int, t: float) -> None:
        self.predict(t)
        self.direction = direction

    def predict(self, t: float) -> None:
        if self.x is None or self.t is None:
            self.t = t
            return
        dt = min(max(t - self.t, 0.0), self.p.max_dt)
        self.t = t
        if dt == 0:
            return
        if self.direction:
            target = self.direction * self.p.v_max
            dv = self.p.push_accel * dt
            self.v = min(self.v + dv, target) if self.v < target else max(self.v - dv, target)
        else:
            dv = self.p.drag_accel * dt
            self.v = max(self.v - dv, 0.0) if self.v > 0 else min(self.v + dv, 0.0)
        self.x += self.v * dt
        q = self.p.process_accel_noise ** 2
        p00, p01, p11 = self.P[0][0], self.P[0][1], self.P[1][1]
        p00 = p00 + dt * (2 * p01 + dt * p11) + q * dt ** 4 / 4
        p01 = p01 + dt * p11 + q * dt ** 3 / 2
        p11 = p11 + q * dt ** 2
        self.P = [[p00, p01], [p01, p11]]

    def correct(self, raw_x: float, t: float) -> float:
        """输入一次原始世界 X（量化），返回滤波后的连续 X。"""
        if self.x is None:
            self.x, self.v, self.t = float(raw_x), 0.0, t
            self.P = [[self.step ** 2, 0.0], [0.0, 0.0]]
            self._last_raw, self._stable_since = raw_x, t
            return self.x
        self.predict(t)
        half = self.step / 2
        lo, hi = raw_x - half, raw_x + half
        innovation = 0.0 if lo <= self.x <= hi else (lo - self.x if self.x < lo else hi - self.x)
        if abs(innovation) >= max(self.p.reanchor_min, self.step * self.p.reanchor_steps):
            # 传送、坠落或被强制位移：直接重锚
            self.x, self.v = float(raw_x), 0.0
            self.P = [[self.step ** 2, 0.0], [0.0, 0.0]]
        elif innovation:
            r = max(self.p.measurement_noise_floor, (self.step ** 2) / 12)
            s = self.P[0][0] + r
            k0, k1 = self.P[0][0] / s, self.P[0][1] / s
            self.x += k0 * innovation
            self.v += k1 * innovation
            p00, p01, p11 = self.P[0][0], self.P[0][1], self.P[1][1]
            self.P = [[(1 - k0) * p00, (1 - k0) * p01], [(1 - k0) * p01, p11 - k1 * p01]]
            self.x = min(max(self.x, lo), hi)
        # 松键且观测稳定：速度归零（保留格内位置）
        if raw_x != self._last_raw:
            self._last_raw, self._stable_since = raw_x, t
        elif not self.direction and t - (self._stable_since or t) >= self.p.stationary_s:
            self.v = 0.0
        return self.x

    def reset(self) -> None:
        self.x, self.v, self.t = None, 0.0, None
