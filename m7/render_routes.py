"""Offline patrol preview. Only pure topology/config functions are reused; no executor."""
from dataclasses import asdict, dataclass
import hashlib
import json
import math
from pathlib import Path

import yaml
from src.common.config import derive_physics
from src.topology.builder import Physics, BuildParams, build_graph
from src.topology.cache import to_dict
from src.topology.model import Edge, TopologyGraph
from src.topology.planner import find_path, landing_x


@dataclass(frozen=True)
class MapBundle:
    path: Path
    graph: TopologyGraph
    walk_speed: float
    signature: str


def load_bundle(path, config=None):
    """Build in memory from map.json and explicit/default physics. Never write a cache."""
    path = Path(path).resolve()
    if path.stat().st_size > 4 * 2**20:
        raise ValueError("地图文件过大")
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or len(doc.get("footholds", [])) > 10000:
        raise ValueError("地图数据错误")
    config = Path(config) if config else Path(__file__).resolve().parents[1] / "config/default.yaml"
    cfg = yaml.safe_load(config.read_text(encoding="utf-8"))
    phys = Physics.from_cfg(derive_physics(cfg["physics"]))
    graph = build_graph(doc, phys, BuildParams.from_cfg(cfg["topology"]))
    validate_graph(graph, phys.walk_speed)
    digest = hashlib.sha256(json.dumps([to_dict(graph), asdict(phys)], sort_keys=True).encode()).hexdigest()
    return MapBundle(path, graph, phys.walk_speed, digest)


def validate_graph(graph, speed):
    if not math.isfinite(speed) or speed <= 0:
        raise ValueError("走速必须大于零")
    if not graph.platforms or len(graph.platforms) > 10000 or len(graph.edges) > 100000:
        raise ValueError("拓扑为空或过大")
    for p in graph.platforms.values():
        if not p.segments:
            raise ValueError("平台缺少地板")
        for s in p.segments:
            if not all(math.isfinite(v) for v in (s.x1, s.y1, s.x2, s.y2)) or s.x1 >= s.x2:
                raise ValueError("地板坐标无效")
        for a, b in zip(p.segments, p.segments[1:]):
            if (a.x2, a.y2) != (b.x1, b.y1):
                raise ValueError("平台地板不连续")
    ids = set()
    for e in graph.edges:
        if e.id in ids or e.source not in graph.platforms or e.target not in graph.platforms:
            raise ValueError("动作边编号或平台错误")
        ids.add(e.id)
        if e.action not in ("walk_off", "down_jump", "jump", "climb_up", "climb_down"):
            raise ValueError("动作边类型错误")
        if not all(math.isfinite(v) for v in (*e.takeoff, *e.landing, e.cost)) or e.cost < 0:
            raise ValueError("动作边耗时或坐标错误")
        if e.takeoff[0] > e.takeoff[1] or e.landing[0] > e.landing[1]:
            raise ValueError("动作边区间错误")
        # walk_off trigger may deliberately extend beyond a platform endpoint.
        if graph.platforms[e.target].surface_y_at(landing_x(e, e.takeoff[0])) is None:
            raise ValueError("动作边落点不在平台上")


def surface_points(p, start, end):
    """Include every intermediate slope vertex, in travel order."""
    sy, ey = p.surface_y_at(start), p.surface_y_at(end)
    if sy is None or ey is None:
        raise ValueError(f"P{p.id} 步行范围超出地板")
    lo, hi = sorted((start, end))
    xs = sorted({s.x2 for s in p.segments if lo < s.x2 < hi}, reverse=end < start)
    return ((start, sy), *((x, p.surface_y_at(x)) for x in xs), (end, ey))


@dataclass(frozen=True)
class Action:
    leg: int
    kind: str
    source: int
    target: int
    points: tuple
    seconds: float
    edge_id: int | None = None
    closure: bool = False


@dataclass(frozen=True)
class PatrolPlan:
    platforms: tuple
    actions: tuple
    closed: bool
    error: str = ""

    @property
    def seconds(self):
        return sum(a.seconds for a in self.actions)


def endpoint_path(graph, pid, x, target, goal, speed):
    """Use existing Dijkstra with a virtual terminal to price the final walk *before* ranking.

    The virtual edge exists only in this temporary graph and is stripped from the preview.
    Production planner's incoming-edge state approximation remains; no global optimum claim.
    """
    if pid == target:
        return find_path(graph, pid, x, target, speed, goal)
    virtual = min([0, *graph.platforms]) - 1
    edge_id = min([0, *(e.id for e in graph.edges)]) - 1
    terminal = Edge(edge_id, target, virtual, "preview_terminal", "none", (goal, goal), (goal, goal), 0)
    temp = TopologyGraph(graph.map_id, graph.platforms, graph.ropes, graph.walls, [*graph.edges, terminal])
    plan = find_path(temp, pid, x, virtual, speed)
    if plan is None:
        return None
    from src.topology.planner import Plan
    return Plan(plan.steps[:-1], plan.total_time, plan.rope_count)


def generate(graph, selected, speed, mode="multi", margin=20):
    validate_graph(graph, speed)
    ids = tuple(selected)
    if len(set(ids)) != len(ids) or any(n not in graph.platforms for n in ids):
        raise ValueError("平台选择无效或重复")
    if not ((mode == "single" and len(ids) == 1) or (mode == "multi" and 2 <= len(ids) <= 32)):
        raise ValueError("单平台选 1 个，多平台选 2–32 个")
    if not math.isfinite(margin) or margin < 0:
        raise ValueError("平台端点留距无效")
    bounds = {}
    for pid in ids:
        p = graph.platforms[pid]
        inset = min(margin, (p.x_max - p.x_min) / 4)
        bounds[pid] = (p.x_min + inset, p.x_max - inset)
    actions = []

    def walk(pid, a, b, leg, kind="walk", closure=False):
        if abs(a-b) > 1e-6:
            actions.append(Action(leg, kind, pid, pid, surface_points(graph.platforms[pid], a, b), abs(a-b)/speed, closure=closure))

    for index, pid in enumerate(ids):
        left, right = bounds[pid]
        walk(pid, left, right, index+1, "sweep")
        target = ids[(index+1) % len(ids)]
        goal = bounds[target][0]
        closing = index == len(ids)-1
        plan = endpoint_path(graph, pid, right, target, goal, speed)
        if plan is None:
            return PatrolPlan(ids, tuple(actions), False, f"P{pid} → P{target} 不可达" + ("（末段闭环）" if closing else ""))
        current, x = pid, right
        for step in plan.steps:
            e, tx = step.edge, step.walk_to_x
            # walk_off triggers can be outside the surface; walk to the edge, then show fall.
            p = graph.platforms[current]
            surface_tx = min(max(tx, p.x_min), p.x_max)
            walk(current, x, surface_tx, index+1, closure=closing)
            lx = landing_x(e, tx)
            y = graph.platforms[e.target].surface_y_at(lx)
            actions.append(Action(index+1, e.action, e.source, e.target,
                                  ((surface_tx, p.surface_y_at(surface_tx)), (lx, y)),
                                  e.cost + abs(tx-surface_tx)/speed, e.id, closing))
            current, x = e.target, lx
        walk(target, x, goal, index+1, closure=closing)
        if len(actions) > 5000:
            raise ValueError("预览超过 5000 段，请减少平台数量")
    start = (bounds[ids[0]][0], graph.platforms[ids[0]].surface_y_at(bounds[ids[0]][0]))
    closed = bool(actions and actions[-1].target == ids[0] and actions[-1].points[-1] == start)
    return PatrolPlan(ids, tuple(actions), closed, "" if closed else "闭环终点不匹配")


ACTION_NAMES = {"sweep": "平台内巡逻", "walk": "步行到目标", "jump": "跳跃", "down_jump": "下跳", "walk_off": "走出平台下落", "climb_up": "向上爬绳", "climb_down": "向下爬绳"}
