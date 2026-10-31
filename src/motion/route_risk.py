"""导航规划的额外代价：路上的怪（清怪耗时、被击退掉下窄平台）和动作的实测额外耗时。

拓扑边的 ``cost`` 只是理想的物理耗时（起跳、滞空、爬绳速度），10-31 实测普遍比它多 1s 左右，
而且不知道路上有没有怪。200010111 上 P17→P20→P19→P18 规划 4.3s、P17→P15→P11→P18 规划 8.6s，
规划器总走前者；可前者经过 P20、P19 两块 90px 宽的平台，P18 的怪从右端掉下来正好落在这里，
当天 P20→P19 只成功 1/5，每次清怪约 2.2s、被推下去要从 P24/P28 重来。后者一个刷怪点都没有。

这里只算代价，不改拓扑（改 ``src/topology`` 会让已保存路线的拓扑签名失配），由 Navigator 加进规划的
惩罚项。每个平台的怪物估计：

* 地图刷怪点（``map.json`` 的 life）；
* 从更高的平台走出端点掉下来的怪：沿「走出平台」边按 ``drain_share`` 往下传（10-31 回位时 P19 没有刷怪点，
  却有 25% 的帧看到怪，平均 0.27 只）；
* 规划那一刻画面里实际看到站在该平台上的怪。
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Callable

ACTIONS = ("jump", "walk_off", "down_jump", "climb_up", "climb_down")


@dataclass(frozen=True)
class RouteRiskParams:
    enabled: bool = True
    clear_s: float = 2.2            # 一次途中清怪（放技能 + 收招 + 重新定位），10-31 实测
    density_px: float = 500.        # 怪按这么宽摊开算：宽平台上怪不一定在路上
    presence_rate: float = .15      # 估计怪数 → 路过时遇到怪的概率：1 - exp(-rate × 怪数)
    live_rate: float = 1.           # 画面里看到的怪数 → 遇到概率
    drain_share: float = .2         # 高处平台的怪有多大比例会走出端点掉到下面
    knockback_px: float = 100.      # 被怪推开的距离（10-31 实测 64–97px）
    fall_s: float = 20.             # 从窄平台被推下去的代价（掉到 P24/P28 要从头再跳一遍）
    overhead_s: dict = field(default_factory=lambda: {
        "jump": .8, "walk_off": 1.3, "down_jump": .8, "climb_up": 1., "climb_down": 1.})

    @classmethod
    def from_cfg(cls, c: dict | None) -> "RouteRiskParams":
        c = dict(c or {})
        overhead = {**cls().overhead_s, **{k: float(v) for k, v in (c.pop("overhead_s", None) or {}).items()}}
        known = {k: (bool(v) if k == "enabled" else float(v)) for k, v in c.items()
                 if k in cls.__dataclass_fields__}
        return cls(**known, overhead_s=overhead)


def spawn_counts(graph, doc: dict, tolerance: float = 20.) -> dict[int, int]:
    """每个平台上的刷怪点数（life 里 type=m 的条目，按脚底所在平台归类）。"""
    counts: dict[int, int] = defaultdict(int)
    for life in (doc or {}).get("life") or ():
        if str(life.get("type", "m")) != "m":
            continue
        try:
            x, y = float(life["x"]), float(life.get("cy", life.get("y")))
        except (KeyError, TypeError, ValueError):
            continue
        p = graph.platform_below(x, y - 5, tolerance=tolerance)
        if p is not None:
            counts[p.id] += 1
    return dict(counts)


class RouteRisk:
    def __init__(self, graph, doc: dict | None, params: RouteRiskParams,
                 live_mobs: Callable[[], list] | None = None):
        self.graph, self.p = graph, params
        self.live_mobs = live_mobs
        self.spawns = spawn_counts(graph, doc or {})
        self.mobs = self._expected_mobs()

    def _expected_mobs(self) -> dict[int, float]:
        """刷怪点 + 从高处走出端点掉下来的怪（走出边总是往下，按高度从上往下传一遍）。"""
        mobs = {pid: float(self.spawns.get(pid, 0)) for pid in self.graph.platforms}
        drains = defaultdict(set)
        for e in self.graph.edges:
            if e.action == "walk_off":
                drains[e.source].add(e.target)

        def height(pid):
            p = self.graph.platforms[pid]
            return p.surface_y_at((p.x_min + p.x_max) / 2) or 0.

        for pid in sorted(self.graph.platforms, key=height):        # Y 越小越高，先处理
            for target in drains.get(pid, ()):
                mobs[target] += self.p.drain_share * mobs[pid]
        return mobs

    def live_counts(self) -> dict[int, int]:
        """画面里此刻站在各平台上的活怪数。"""
        counts: dict[int, int] = defaultdict(int)
        try:
            mobs = list(self.live_mobs() or ()) if self.live_mobs else []
        except Exception:
            return {}
        for m in mobs:
            world = m.get("world")
            if not world:
                continue
            x, y = float(world[0]), float(world[1])
            p = self.graph.platform_below(x, y - 5, tolerance=15)
            if p is not None and abs(p.surface_y_at(x) - y) <= 15:
                counts[p.id] += 1
        return dict(counts)

    def presence(self, live: dict[int, int] | None = None) -> dict[int, float]:
        """路过各平台时遇到怪的概率。"""
        live = live or {}
        out = {}
        for pid, p in self.graph.platforms.items():
            width = max(1., p.x_max - p.x_min)
            seen = self.mobs.get(pid, 0.) * min(1., self.p.density_px / width)
            prob = 1 - math.exp(-self.p.presence_rate * seen)
            if live.get(pid):
                prob = max(prob, 1 - math.exp(-self.p.live_rate * live[pid]))
            out[pid] = prob
        return out

    def snapshot(self) -> Callable:
        """规划前取一次：返回 edge → 额外代价（秒）。实时怪物只在这一刻读一次。"""
        if not self.p.enabled:
            return lambda e: 0.
        presence = self.presence(self.live_counts())
        costs = {}
        for pid, p in self.graph.platforms.items():
            narrow = max(0., 1 - (p.x_max - p.x_min) / (2 * self.p.knockback_px))
            q = presence[pid]
            costs[pid] = self.p.clear_s * q + narrow * q * self.p.fall_s

        def cost(e):
            return self.p.overhead_s.get(e.action, 0.) + costs.get(e.target, 0.)
        return cost
