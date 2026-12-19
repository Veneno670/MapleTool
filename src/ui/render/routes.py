"""Offline patrol preview. Planning is delegated to the production patrol planner; no executor."""
import copy
from dataclasses import dataclass
import json
import math
from pathlib import Path

import yaml
from src.combat.patrol.multi_plan import plan_multi_platform
from src.common.config import derive_physics, load_config
from src.topology.builder import Physics, BuildParams, build_graph
from src.topology.cache import signature
from src.topology.model import TopologyGraph
from src.topology.planner import find_path, landing_x


@dataclass(frozen=True)
class MapBundle:
    path: Path
    graph: TopologyGraph
    walk_speed: float
    signature: str
    cfg: dict | None = None
    guard: object = None    # src.combat.patrol.edge_guard.GuardContext：与控制台同口径的出生点


def load_bundle(path, config=None):
    """Build in memory from map.json and the merged runtime config. Never write a cache.

    物理参数取 default.yaml 叠加 local.yaml（与控制台一致），签名也用控制台的
    src.topology.cache.signature，这样编辑器写出的路线控制台无需重新定位即可执行。
    """
    path = Path(path).resolve()
    if path.stat().st_size > 4 * 2**20:
        raise ValueError("地图文件过大")
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or len(doc.get("footholds", [])) > 10000:
        raise ValueError("地图数据错误")
    cfg = (copy.deepcopy(config) if isinstance(config,dict) else load_config() if config is None
           else yaml.safe_load(Path(config).read_text(encoding="utf-8")))
    phys = Physics.from_cfg(derive_physics(cfg["physics"]))
    params = BuildParams.from_cfg(cfg["topology"])
    graph = build_graph(doc, phys, params)
    validate_graph(graph, phys.walk_speed)
    from src.combat.patrol.edge_guard import context_from_map
    try:
        guard = context_from_map(doc, graph, cfg)
    except ValueError:
        guard = None    # 出生点无法归属平台时与控制台一样不内缩
    return MapBundle(path, graph, phys.walk_speed, signature(path, phys, params), cfg, guard)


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
        if e.action not in ("walk_off", "down_jump", "jump", "climb_up", "climb_down", "climb_jump"):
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
    loop_seconds: float = 0.
    legs: tuple = ()
    guards: tuple = ()      # patrol_route.guard_summary：每平台两端防击落内缩
    anchor: dict | None = None   # 单平台：patrol_route.SinglePlan.summary()

    @property
    def seconds(self):
        return sum(a.seconds for a in self.actions)

    @property
    def transition_seconds(self):
        """跨平台移动耗时（不含平台内往返），来自生产规划器。"""
        return sum(getattr(leg, "seconds", 0.) for leg in self.legs)


def planner_config(speed, bundle=None, cfg=None):
    """规划器配置：走速用传入值，其余取地图绑定配置（含 local.yaml 叠加）。"""
    base = copy.deepcopy(cfg if cfg is not None else (bundle.cfg if bundle and bundle.cfg else load_config()))
    base.setdefault("physics", {})["walk_speed"] = speed
    return base


def _first_unreachable(graph, ids, speed, cfg):
    """P2 拒绝成环时定位第一段断点，沿用 M7 原有的分段措辞。

    成环失败意味着不存在任何方向组合能让整圈连通，所以对每一段只要四种端点组合
    都不可达，该段就是断点（守卫点平台两端相同，组合会自然去重）。
    """
    from src.combat.patrol.platform_plan import single_platform_points
    ends = []
    for pid in ids:
        pts = single_platform_points(graph, pid, cfg, None)
        ends.append((pts[0], pts[-1]))
    for index in range(len(ids)):
        nxt = ids[(index+1) % len(ids)]
        here, there = ends[index], ends[(index+1) % len(ids)]
        if any(endpoint_reachable(graph, a, b, speed) for a in here for b in there):
            continue
        closing = index == len(ids)-1
        return f"P{ids[index]} → P{nxt} 不可达" + ("（末段闭环）" if closing else "")
    return "环线无法闭合"


def endpoint_reachable(graph, a, b, speed):
    from src.topology.planner import find_path
    return find_path(graph, a.platform_id, a.x, b.platform_id, speed, goal_x=b.x) is not None


def generate(graph, selected, speed, mode="multi", margin=20, cfg=None, guard=None, anchor=None,
             flower=None, chase=True, x_range=None, merge_steps=True):
    """用生产规划器（P2）决定进入方向与可达性，再展开为可播放的动作段。

    方向选择、每圈秒数与"哪一段不通"都来自 src.combat.patrol.route.plan_multi_platform，
    与战斗循环实际执行的路线完全一致；这里只额外把每段拆成走位/跳跃动作供预览播放。
    """
    validate_graph(graph, speed)
    ids = tuple(selected)
    if len(set(ids)) != len(ids) or any(n not in graph.platforms for n in ids):
        raise ValueError("平台选择无效或重复")
    if not ((mode in ("single", "anchor") and len(ids) == 1) or (mode == "multi" and 2 <= len(ids) <= 32)):
        raise ValueError("单平台选 1 个，多平台选 2–32 个")
    if not math.isfinite(margin) or margin < 0:
        raise ValueError("平台端点留距无效")
    planning = planner_config(speed, cfg=cfg)
    single = mode in ("single", "anchor")
    work = None
    if single:
        # 单平台只守工作范围（MOB_CHASE §4.11）：预览的往返线也画在范围内
        from src.combat.patrol.platform_plan import RouteError, working_range
        try:
            lo, hi, _ = working_range(graph.platforms[ids[0]], x_range,
                                      guard.spawn_xs.get(ids[0], []) if guard else [], planning)
        except RouteError as exc:
            return PatrolPlan(ids, (), False, str(exc))
        work = (lo, hi)
    plan = plan_multi_platform(graph, ids, planning, [work] if single else None, guard=guard,
                               mode='single' if single else mode)
    if plan.errors:
        return PatrolPlan(ids, (), False, _first_unreachable(graph, ids, speed, planning))
    bounds = {}
    for index, pid in enumerate(ids):
        pts = [p.x for p in plan.points if p.platform_id == pid]
        # 端点在路线点里已按所选方向排好；这里保留其最小/最大以便画范围。
        bounds[pid] = (min(pts), max(pts))
    actions = []

    def walk(pid, a, b, leg, kind="walk", closure=False):
        if abs(a-b) > 1e-6:
            actions.append(Action(leg, kind, pid, pid, surface_points(graph.platforms[pid], a, b), abs(a-b)/speed, closure=closure))

    ordered = []
    for pid in ids:
        ordered.append([p for p in plan.points if p.platform_id == pid])
    for index, pid in enumerate(ids):
        legs = ordered[index]
        leg, closing = index+1, index == len(ids)-1
        # 平台内横扫按规划器选定的方向往返。
        walk(pid, legs[0].x, legs[-1].x, leg, "sweep", closing)
        target = ids[(index+1) % len(ids)]
        goal = ordered[(index+1) % len(ids)][0].x
        current, x = pid, legs[-1].x
        path = find_path(graph, pid, x, target, speed, goal_x=goal)
        if path is None:
            return PatrolPlan(ids, tuple(actions), False, f"P{pid} → P{target} 不可达" + ("（末段闭环）" if closing else ""))
        for step in path.steps:
            e, tx = step.edge, step.walk_to_x
            # walk_off triggers can be outside the surface; walk to the edge, then show fall.
            p = graph.platforms[current]
            surface_tx = min(max(tx, p.x_min), p.x_max)
            walk(current, x, surface_tx, leg, closure=closing)
            lx = landing_x(e, tx)
            y = graph.platforms[e.target].surface_y_at(lx)
            # 落点动作只计动作本身的时间：走到起跳区已由上面的 walk 计过，
            # 触发区在平台外时人物是走出边缘下落，不存在额外的走位时间。
            actions.append(Action(leg, e.action, e.source, e.target,
                                  ((surface_tx, p.surface_y_at(surface_tx)), (lx, y)),
                                  e.cost, e.id, closing))
            current, x = e.target, lx
        walk(target, x, goal, leg, closure=closing)
        if len(actions) > 5000:
            raise ValueError("预览超过 5000 段，请减少平台数量")
    start = (ordered[0][0].x, graph.platforms[ids[0]].surface_y_at(ordered[0][0].x))
    if not actions:
        # 全部平台都折叠为守点时不需要移动，闭环天然成立。
        closed = True
    else:
        closed = bool(actions[-1].target == ids[0] and actions[-1].points[-1] == start)
    from src.combat.patrol.route import check_anchor, check_flower, guard_summary
    from src.combat.patrol.platform_plan import RouteError, single_plan
    summary = None
    if mode in ("single", "anchor"):
        # 与控制台 resolve_route 同一口径：端点、定点、容差与吃花参数都来自生产代码。
        try:
            if anchor is not None:
                check_anchor(anchor)
            if flower is not None:
                check_flower(flower, mode)
            # 定点开时端点不叠加防击落内缩，与 route_single_plan 一致
            summary = single_plan(graph, ids[0], planning, x_range, anchor_on=True,
                                  anchor=anchor, chase=chase, flower=flower,
                                  spawn_xs=guard.spawn_xs.get(ids[0], []) if guard else [],
                                  step_spawns=guard.spawn_xs if guard else None,
                                  steam_xs=guard.steam_xs.get(ids[0], []) if guard and hasattr(guard, "steam_xs") else (),
                                  spawn_levels=guard.spawn_levels if guard and hasattr(guard, "spawn_levels") else None,
                                  merge_steps=merge_steps).summary()
        except RouteError as exc:
            return PatrolPlan(ids, tuple(actions), False, str(exc), loop_seconds=plan.loop_seconds)
    elif mode == "multi" and flower is not None:
        try:
            check_flower(flower, mode)
            if flower.get("enabled") and flower.get("platform_id") not in ids:
                raise RouteError("跨台吃花位必须在已选的两个平台之一上")
        except RouteError as exc:
            return PatrolPlan(ids, tuple(actions), False, str(exc), loop_seconds=plan.loop_seconds)
    return PatrolPlan(ids, tuple(actions), closed, "" if closed else "闭环终点不匹配",
                      loop_seconds=plan.loop_seconds, legs=tuple(plan.legs), guards=tuple(guard_summary(plan)),
                      anchor=summary)


ACTION_NAMES = {"sweep": "平台内巡逻", "walk": "步行到目标", "jump": "跳跃", "down_jump": "下跳",
                "walk_off": "走出平台下落", "climb_up": "向上爬绳", "climb_down": "向下爬绳",
                "climb_jump": "爬绳顶端侧跳"}
