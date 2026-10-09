"""D7：字典序 Dijkstra（总耗时, 绳梯次数, 段数）+ 运行时失败惩罚。

状态 = (平台, 进入该平台时的 x)。每条边的代价 = 从当前 x 走到起跳区间最近点的时间 + 动作耗时，
因此同一平台上从不同位置出发会选出不同的最优边。
"""

from __future__ import annotations

import heapq
from collections.abc import Callable
from dataclasses import dataclass

from src.topology.model import Edge, TopologyGraph


@dataclass(frozen=True)
class PlanStep:
    edge: Edge
    walk_to_x: float       # 先走到这个 x（起跳区间内离当前位置最近的点）
    est_time: float        # 走路 + 动作


@dataclass(frozen=True)
class Plan:
    steps: list[PlanStep]
    total_time: float
    rope_count: int

    @property
    def platforms(self) -> list[int]:
        return [s.edge.source for s in self.steps] + ([self.steps[-1].edge.target] if self.steps else [])


def _clamp(x: float, lo: float, hi: float) -> float:
    return min(max(x, lo), hi)


def landing_x(edge: Edge, takeoff_x: float) -> float:
    """落点随起跳点平移：起跳区间与落点区间的中心偏移近似恒定（同方向同速度的抛物线）。"""
    shift = sum(edge.landing) / 2 - sum(edge.takeoff) / 2
    return _clamp(takeoff_x + shift, *edge.landing)


def find_path(graph: TopologyGraph, start_pid: int, start_x: float, goal_pid: int,
              walk_speed: float, goal_x: float | None = None,
              penalty: Callable[[Edge], float] | None = None,
              max_expansions: int = 20000) -> Plan | None:
    if start_pid == goal_pid:
        walk = 0.0 if goal_x is None else abs(goal_x - start_x) / walk_speed
        return Plan([], walk, 0)
    out: dict[int, list[Edge]] = {}
    for e in graph.edges:
        out.setdefault(e.source, []).append(e)

    counter = 0
    heap = [((0.0, 0, 0), counter, start_pid, start_x, ())]
    best: dict[tuple[int, int], tuple] = {}
    expansions = 0
    while heap and expansions < max_expansions:
        metric, _, pid, x, path = heapq.heappop(heap)
        expansions += 1
        if pid == goal_pid:
            if goal_x is not None:
                metric = (metric[0] + abs(goal_x - x) / walk_speed, metric[1], metric[2])
            return Plan(list(path), round(metric[0], 3), metric[1])
        for e in out.get(pid, []):
            tx = _clamp(x, *e.takeoff)
            walk = abs(tx - x) / walk_speed
            extra = penalty(e) if penalty else 0.0
            step_time = walk + e.cost
            nm = (metric[0] + step_time + extra, metric[1] + int(e.uses_rope), metric[2] + 1)
            land_x = landing_x(e, tx)
            key = (e.target, e.id)
            if key in best and best[key] <= nm:
                continue
            best[key] = nm
            counter += 1
            heapq.heappush(heap, (nm, counter, e.target, land_x,
                                  path + (PlanStep(e, tx, round(step_time, 3)),)))
    return None
