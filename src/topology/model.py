"""拓扑数据结构。坐标均为 Foothold 世界坐标（Y 向下为正）。"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Foothold:
    id: int
    layer: int
    group: int
    x1: float
    y1: float
    x2: float
    y2: float
    prev: int
    next: int
    forbid_fall_down: bool = False

    @property
    def is_wall(self) -> bool:
        return self.x1 == self.x2

    @property
    def is_floor(self) -> bool:
        return self.x1 < self.x2

    def y_at(self, x: float) -> float | None:
        if not self.is_floor or not (self.x1 <= x <= self.x2):
            return None
        return self.y1 + (x - self.x1) * (self.y2 - self.y1) / (self.x2 - self.x1)


@dataclass
class Platform:
    id: int
    segments: list[Foothold]
    layer: int = 0

    @property
    def x_min(self) -> float:
        return self.segments[0].x1

    @property
    def x_max(self) -> float:
        return self.segments[-1].x2

    @property
    def y(self) -> float:
        """长度加权平均表面高度（仅用于排序/启发，判定一律用 surface_y_at）。"""
        total = sum(s.x2 - s.x1 for s in self.segments)
        return sum((s.y1 + s.y2) / 2 * (s.x2 - s.x1) for s in self.segments) / total

    def surface_y_at(self, x: float) -> float | None:
        for s in self.segments:
            y = s.y_at(x)
            if y is not None:
                return y
        return None

    def forbid_fall_down_at(self, x: float) -> bool:
        return any(s.forbid_fall_down and s.x1 <= x <= s.x2 for s in self.segments)


@dataclass(frozen=True)
class LadderRope:
    id: int
    x: float
    y1: float              # 顶端（数值小）
    y2: float              # 底端
    is_ladder: bool
    upper_exit: bool       # uf：顶端可出绳


@dataclass(frozen=True)
class Edge:
    id: int
    source: int
    target: int
    action: str            # walk_off / down_jump / jump / climb_up / climb_down
    direction: str         # left / right / up / down / none
    takeoff: tuple[float, float]   # 可触发区间 [lo, hi]（世界 X）
    landing: tuple[float, float]   # 预计落点区间
    cost: float            # 预计动作耗时（秒，不含走到起跳区的时间）
    rope_id: int | None = None
    note: str = ""

    @property
    def uses_rope(self) -> bool:
        return self.action in ("climb_up", "climb_down", "climb_jump")


@dataclass
class TopologyGraph:
    map_id: str
    platforms: dict[int, Platform]
    ropes: list[LadderRope]
    walls: list[Foothold]
    edges: list[Edge] = field(default_factory=list)

    def out_edges(self, pid: int) -> list[Edge]:
        return [e for e in self.edges if e.source == pid]

    def platform_below(self, x: float, y: float, exclude: int | None = None,
                       tolerance: float = 0.0) -> Platform | None:
        """x 处表面高度 >= y - tolerance 的平台中最高（Y 最小）的一个。"""
        best, best_y = None, None
        for p in self.platforms.values():
            if p.id == exclude:
                continue
            sy = p.surface_y_at(x)
            if sy is not None and sy >= y - tolerance and (best_y is None or sy < best_y):
                best, best_y = p, sy
        return best

    def locate(self, x: float, y: float, tolerance: float = 12.0) -> Platform | None:
        """站立定位：x 处表面与 y 最接近且误差不超过 tolerance 的平台。"""
        best, best_d = None, tolerance
        for p in self.platforms.values():
            sy = p.surface_y_at(x)
            if sy is not None and abs(sy - y) <= best_d:
                best, best_d = p, abs(sy - y)
        return best
