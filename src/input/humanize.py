"""短按键的按住时长随机化（11-25）。

11-17 的 3.4 小时日志里，技能键（按住模式）按多久由怪什么时候死决定，本来就是散开的
（中位 257ms，5%~95% 为 63ms~1.1s）；瞬移键却 21 次里 20 次正好按住 60ms（±1ms）、方向键
领先瞬移键 10ms，跳跃键在代码里写死 80/100ms。这些点按的时长改成随机取。

分布用偏右的对数正态：取值 = 下限 + (中位 − 下限) × e^(σ·z)，z ~ N(0,1)。
- 中位数就是配置的中位；大部分落在中位附近，少数拖长，像人手。
- 永远不低于下限（游戏或防卡键要求的最短时长），超过上限就重抽，所以上限处不会堆出一个尖峰。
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
        self._lock = threading.Lock()    # random.Random.gauss 不是线程安全的（行走线程和战斗线程都会按键）
        self.samples: dict[str, list[float]] = {}   # 实际取到的毫秒数（每种最多留 SAMPLE_KEEP 个），收工统计用

    @classmethod
    def from_cfg(cls, c: dict | None, rng: random.Random | None = None) -> HoldSampler | None:
        """input.humanize；没配或 enabled: false 时返回 None（全部用原来的固定值）。"""
        if not c or not c.get("enabled", False):
            return None
        return cls(c.get("holds_ms") or {}, c.get("sigma", 0.5), rng)

    def seconds(self, name: str, default_s: float) -> float:
        r = self.ranges.get(name)
        if r is None:
            return default_s
        lo, med, hi = r
        if med <= lo or self.sigma == 0:
            return med / 1000
        with self._lock:
            v = hi
            for _ in range(_RESAMPLE):
                draw = lo + (med - lo) * math.exp(self.sigma * self.rng.gauss(0.0, 1.0))
                if draw <= hi:
                    v = draw
                    break
            kept = self.samples.setdefault(name, [])
            if len(kept) < SAMPLE_KEEP:
                kept.append(v)
        return v / 1000

    def summary(self) -> dict[str, dict]:
        """每种点按实际取到的时长：次数、最小 / p10 / 中位 / p90 / 最大（毫秒），及配置的 [下限, 中位, 上限]。"""
        with self._lock:
            out = {}
            for name, values in self.samples.items():
                v = sorted(values)
                q = lambda f: round(v[min(len(v) - 1, int(len(v) * f))], 1)    # noqa: E731
                out[name] = {'n': len(v), 'min': round(v[0], 1), 'p10': q(.1), 'p50': q(.5), 'p90': q(.9),
                             'max': round(v[-1], 1), 'config': list(self.ranges[name])}
            return out


def hold_s(driver, name: str, default_s: float) -> float:
    """按 driver.holds 取一次按住时长（秒）；驱动没装随机（测试替身、未开启）时返回 default_s。"""
    sampler = getattr(driver, "holds", None)
    return default_s if sampler is None else sampler.seconds(name, default_s)
