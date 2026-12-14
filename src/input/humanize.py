"""短按键与动作间隔的偏右对数正态随机化。

分布：取值 = 下限 + (中位 − 下限) × e^(σ·z)，z ~ N(0,1)。
- 中位数等于配置中位（随 RhythmDrift 微幅慢漂）；
- 永远不低于下限；极少数超出上限时平滑回落到 (中位, 上限] 尾段，彻底消除硬截断在上限处堆积的机械尖峰。
"""
from __future__ import annotations

import math
import random
import threading

_RESAMPLE = 8
SAMPLE_KEEP = 20000


class HoldSampler:
    def __init__(self, ranges: dict[str, tuple[float, float, float]], sigma: float = 0.5,
                 rng: random.Random | None = None):
        self.ranges: dict[str, tuple[float, float, float]] = {}
        for name, r in ranges.items():
            lo, med, hi = (float(v) for v in r)
            if not (0 <= lo <= med <= hi) or not all(math.isfinite(v) for v in (lo, med, hi)):
                raise ValueError(f"按键随机 {name}：须满足 0 ≤ 下限 ≤ 中位 ≤ 上限，现在是 {list(r)}")
            self.ranges[str(name)] = (lo, med, hi)
        self.sigma = float(sigma)
        if not (math.isfinite(self.sigma) and self.sigma >= 0):
            raise ValueError("按键随机 sigma 须为非负数")
        self.rng = rng or random.Random()
        self.scale = 1.0            # 慢变节律漂移倍率（严格保持 [lo, hi] 安全边界）
        self._lock = threading.Lock()
        self.samples: dict[str, list[float]] = {}

    @classmethod
    def from_cfg(cls, c: dict | None, rng: random.Random | None = None) -> HoldSampler | None:
        if not c or not c.get("enabled", False):
            return None
        return cls(c.get("holds_ms") or {}, c.get("sigma", 0.5), rng)

    def _sample_raw(self, name: str, default_val: float) -> float:
        r = self.ranges.get(name)
        if r is None:
            return default_val
        lo, med, hi = r
        if med <= lo or self.sigma == 0 or hi <= lo:
            return med
        with self._lock:
            eff_med = min(lo + (hi - lo) * 0.92, lo + (med - lo) * max(0.5, float(self.scale)))
            v = None
            for _ in range(_RESAMPLE):
                draw = lo + (eff_med - lo) * math.exp(self.sigma * self.rng.gauss(0.0, 1.0))
                if draw <= hi:
                    v = draw
                    break
            if v is None:
                # 超界平滑落入上尾段，绝不硬钉死在 hi 造成边界尖峰
                v = hi - (hi - eff_med) * self.rng.uniform(0.02, 0.35)
            kept = self.samples.setdefault(name, [])
            if len(kept) < SAMPLE_KEEP:
                kept.append(v)
        return v

    def ms(self, name: str, default_ms: float) -> float:
        return self._sample_raw(name, default_ms)

    def seconds(self, name: str, default_s: float) -> float:
        if name not in self.ranges:
            return default_s
        return self._sample_raw(name, default_s * 1000.0) / 1000.0

    def summary(self) -> dict[str, dict]:
        with self._lock:
            out = {}
            for name, values in self.samples.items():
                v = sorted(values)
                q = lambda f: round(v[min(len(v) - 1, int(len(v) * f))], 1)    # noqa: E731
                out[name] = {'n': len(v), 'min': round(v[0], 1), 'p10': q(.1), 'p50': q(.5), 'p90': q(.9),
                             'max': round(v[-1], 1), 'config': list(self.ranges[name])}
            return out


def hold_s(driver, name: str, default_s: float) -> float:
    sampler = getattr(driver, "holds", None)
    return default_s if sampler is None else sampler.seconds(name, default_s)


def bounded_offset(rng: random.Random, span: float, sigma_ratio: float = 0.42) -> float:
    """在 [-span, +span] 内生成居中钟形偏移；超界重抽，消除 min/max 硬截断导致的端点堆积。"""
    span = float(span)
    if span <= 0:
        return 0.0
    sd = span * sigma_ratio
    for _ in range(8):
        v = rng.gauss(0.0, sd)
        if -span <= v <= span:
            return v
    return rng.triangular(-span * 0.95, span * 0.95, 0.0)


def bounded_point(center: float, lo: float, hi: float,
                  rng: random.Random | None = None, sigma_ratio: float = 0.42) -> float:
    """在 [lo, hi] 内围绕 center 生成有界集中采样点；超界重抽，回退三角分布防边界堆积。"""
    lo_f, hi_f = float(lo), float(hi)
    if lo_f >= hi_f:
        return lo_f
    r = rng if rng is not None else random
    c = min(max(float(center), lo_f), hi_f)
    half = (hi_f - lo_f) * 0.5
    if half <= 0:
        return c
    sd = half * sigma_ratio
    for _ in range(8):
        v = r.gauss(c, sd)
        if lo_f <= v <= hi_f:
            return v
    return r.triangular(lo_f, hi_f, c)
