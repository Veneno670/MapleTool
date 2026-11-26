"""瞬移上一级台阶（11-26）：导航时临时加的「teleport」边，不写进拓扑文件（改拓扑会让已保存路线的签名失配）。

实测依据：
- 200000000 P71→P69（向上 60px 的墙）：离墙 10/30/50/70px 共 16/16 爬上 P69，水平仍约 150px。
- 200010111 P20（用户实地）：左侧、中间按方向+瞬移完全不动——落点在 P18，要连上两级（120px）；
  只有最右侧能瞬移到 P19 最左侧。所以落点只能比起点高一级，落点越过那一级碰到更高的台阶就不按。

边的含义：在 takeoff 区间里朝 direction 瞬移，落到紧挨着的高一级平台 landing 区间。
"""

from __future__ import annotations

from dataclasses import dataclass

from src.topology.model import Edge, Platform, TopologyGraph

EDGE_ID_BASE = 100_000      # 运行时边的编号从这里起，和拓扑里的边不重叠
JOINT_PX = 2.               # 两平台端点 x 相差不超过这么多算紧挨着（拓扑里台阶是同一 x 的竖直墙）


@dataclass(frozen=True)
class StepTeleportParams:
    teleport_px: float = 150.       # 瞬移水平距离
    max_rise_px: float = 60.        # 只上一级：落点平台比起点高不超过这么多（实测 60 可以、120 不行）
    landing_margin_px: float = 15.  # 落点离墙两侧至少这么远（瞬移距离读数 144–163，留一点余量）
    fall_margin_px: float = 80.     # 落点朝前方向是跌落边时留的击飞余量（同 motion.teleport_fall_margin_px）
    edge_margin_px: float = 20.     # 落点朝前方向是普通墙时留的边距（同 motion.edge_margin）
    cost_s: float = .4              # 动作耗时：按键→跳变约 0.12s + 跳变后等一帧 0.1s + 落地确认


def end_is_fall(graph: TopologyGraph, platform: Platform, end: float) -> bool:
    """平台这一端是不是跌落边：端点处没有向上的墙挡着（向下的墙=悬崖，也算跌落）。"""
    sy = platform.surface_y_at(end)
    return sy is None or not any(abs(w.x1 - end) <= JOINT_PX and abs(w.x2 - end) <= JOINT_PX
                                 and min(w.y1, w.y2) <= sy - 20 and max(w.y1, w.y2) >= sy - 2
                                 for w in getattr(graph, 'walls', ()))


def higher_neighbor(graph: TopologyGraph, platform: Platform, side: int) -> tuple[Platform, float] | None:
    """platform 朝 side（+1 右 / -1 左）那一端紧挨着、更高的平台及高差（端点是向上的墙）。"""
    end = platform.x_max if side > 0 else platform.x_min
    sy = platform.surface_y_at(end)
    if sy is None or end_is_fall(graph, platform, end):
        return None
    best = None
    for other in graph.platforms.values():
        if other.id == platform.id:
            continue
        near = other.x_min if side > 0 else other.x_max
        if abs(near - end) > JOINT_PX:
            continue
        oy = other.surface_y_at(near)
        if oy is None or oy >= sy:
            continue
        rise = sy - oy
        if best is None or rise < best[1]:
            best = (other, rise)
    return best


def step_edges(graph: TopologyGraph, p: StepTeleportParams) -> list[Edge]:
    """所有「从平台瞬移上紧挨着的高一级平台」的边；落点必须整个落在那一级上。"""
    edges, n = [], 0
    for source in sorted(graph.platforms.values(), key=lambda q: q.id):
        for side in (1, -1):
            found = higher_neighbor(graph, source, side)
            if found is None:
                continue
            target, rise = found
            if rise > p.max_rise_px + 4:
                continue
            wall = source.x_max if side > 0 else source.x_min
            far = target.x_max if side > 0 else target.x_min
            # 落点前方：跌落边留击飞余量；再高一级的墙（瞬移会失败）或普通墙留边距
            far_margin = p.fall_margin_px if end_is_fall(graph, target, far) else max(p.edge_margin_px, p.landing_margin_px)
            if side > 0:
                land_lo, land_hi = wall + p.landing_margin_px, far - far_margin
            else:
                land_lo, land_hi = far + far_margin, wall - p.landing_margin_px
            shift = side * p.teleport_px
            lo, hi = max(source.x_min, land_lo - shift), min(source.x_max, land_hi - shift)
            if land_lo > land_hi or lo > hi:
                continue
            n += 1
            edges.append(Edge(id=EDGE_ID_BASE + n, source=source.id, target=target.id, action='teleport',
                              direction='right' if side > 0 else 'left',
                              takeoff=(round(lo, 1), round(hi, 1)),
                              landing=(round(lo + shift, 1), round(hi + shift, 1)),
                              cost=p.cost_s, note=f'step_teleport rise={rise:.0f}'))
    return edges


def with_step_edges(graph: TopologyGraph, p: StepTeleportParams) -> TopologyGraph:
    """拓扑的副本，多了瞬移上台阶的边（平台、绳、墙共用同一份对象）。"""
    return TopologyGraph(graph.map_id, graph.platforms, graph.ropes, graph.walls,
                         list(graph.edges) + step_edges(graph, p))
