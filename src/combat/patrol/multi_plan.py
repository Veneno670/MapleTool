"""指定多平台巡逻的路线规划（M5_FIXED_PATROL_SPEC §4.2）：按导航代价排平台顺序、生成往返路线点
（从 route.py 拆出，11-27）。进入方向 DP 与可达性见规格 §4.3。"""
from dataclasses import dataclass, field
import math

from src.combat.patrol.platform_plan import RouteError, single_platform_points


@dataclass
class PatrolLeg:
    """环线的一段移动；platforms/actions 为该段规划的实际途经平台与动作。"""
    from_platform: int
    from_x: float
    to_platform: int
    to_x: float
    seconds: float
    platforms: tuple = ()
    actions: tuple = ()


@dataclass
class PatrolRoutePlan:
    """环线规划结果；errors 非空时 points 为空，界面直接展示原因。"""
    points: list = field(default_factory=list)
    legs: list = field(default_factory=list)
    walk_seconds: float = 0.
    transition_seconds: float = 0.
    loop_seconds: float = 0.
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    guards: dict = field(default_factory=dict)   # pid -> edge_guard.PlatformGuard


def leg_cost(graph, cfg, a, b, cost=None):
    """a→b 的预计耗时；无路径返回inf。带CostModel时用其预测值，与自动规划口径一致。"""
    if isinstance(cost, dict):
        key = ((a.platform_id, a.x), (b.platform_id, b.x))
        if key not in cost:
            cost[key] = leg_cost(graph, cfg, a, b)
        return cost[key]
    if cost is not None and hasattr(cost, 'predict_leg'):
        value = cost.predict_leg(a.platform_id, a.x, b.platform_id, b.x)
        return math.inf if value is None or not math.isfinite(float(value)) else float(value)
    if callable(cost):
        value = cost(a, b)
        return math.inf if value is None or not math.isfinite(float(value)) else float(value)
    from src.topology.planner import find_path
    path = find_path(graph, a.platform_id, a.x, b.platform_id, cfg['physics']['walk_speed'], goal_x=b.x)
    return math.inf if path is None else path.total_time


def _endpoint_directions(points):
    """单个平台的两种进入方向；守点平台只有一个点时两个方向相同。"""
    if len(points) == 1:
        return (tuple(points), tuple(points))
    return (tuple(points), tuple(reversed(points)))


def _leg_detail(graph, cfg, a, b):
    """一段移动的途经平台与动作；用于界面画虚线和说明使用了绳梯。"""
    from src.topology.planner import find_path
    if a.platform_id == b.platform_id:
        return (a.platform_id, b.platform_id), ()
    path = find_path(graph, a.platform_id, a.x, b.platform_id, cfg['physics']['walk_speed'], goal_x=b.x)
    if path is None:
        return (), ()
    platforms = (a.platform_id, *[step.edge.target for step in path.steps])
    return platforms, tuple(step.edge.action for step in path.steps)


def plan_multi_platform(graph, platform_ids, cfg, x_ranges=None, cost=None, guard=None, mode="multi"):
    """按点选顺序为每个平台选进入方向，使环线 A→B→…→A 移动总时间最短（规格§4.3）。

    DP状态 best[i][o] 表示覆盖前i个平台且第i个平台按方向o结束的最小移动耗时；
    平台内部横扫与方向无关，因此只需决定每台从哪一端进入。复杂度O(4n)。
    guard 为 edge_guard.GuardContext 时按出生点与掉落代价内缩端点；None 保持原端点。
    """
    pids = list(platform_ids)
    ranges = list(x_ranges) if x_ranges is not None else [None]*len(pids)
    plan = PatrolRoutePlan()
    if not pids:
        plan.errors.append('路线没有选择平台')
        return plan
    ends = []
    for pid, x_range in zip(pids, ranges):
        if pid not in graph.platforms:
            plan.errors.append(f'P{pid} 不在当前拓扑中')
            continue
        try:
            inset = (0., 0.)
            if guard is not None:
                from src.combat.patrol.edge_guard import platform_guard
                pg = platform_guard(graph, pid, cfg, pids, guard)
                plan.guards[pid] = pg
                inset = (pg.left.inset, pg.right.inset)
            ends.append(_endpoint_directions(single_platform_points(graph, pid, cfg, x_range, inset,
                spawn_xs=guard.spawn_xs.get(pid, []) if guard else [],
                short_walk=mode == "single", avoid_rope=mode != "single")))
        except RouteError as exc:
            plan.errors.append(str(exc))
    if plan.errors:
        return plan
    if len(ends) == 1:
        # 单平台没有方向可优化：固定按[左,右]往返；一圈=去+回两段。
        points = list(ends[0][0])
        plan.points = points
        if len(points) < 2:
            return plan
        speed = cfg['physics']['walk_speed']
        plan.walk_seconds = abs(points[-1].x-points[0].x)/speed
        plan.legs.append(PatrolLeg(pids[0], points[-1].x, pids[0], points[0].x,
                                   round(plan.walk_seconds, 3), (pids[0],), ()))
        # 同平台往返不计跨平台移动，与 loop_seconds 口径一致。
        plan.loop_seconds = 2*plan.walk_seconds
        return plan

    cache = {}
    n = len(ends)
    best = [[math.inf]*2 for _ in range(n)]
    parent = [[None]*2 for _ in range(n)]
    best[0] = [0., 0.]
    for i in range(1, n):
        for o in (0, 1):
            start = ends[i][o][0]
            for po in (0, 1):
                if best[i-1][po] == math.inf:
                    continue
                step = leg_cost(graph, cfg, ends[i-1][po][-1], start, cache)
                if best[i-1][po]+step < best[i][o]:
                    best[i][o] = best[i-1][po]+step
                    parent[i][o] = po
    totals = []
    for first in (0, 1):
        for o in (0, 1):
            if best[n-1][o] == math.inf:
                continue
            back = leg_cost(graph, cfg, ends[n-1][o][-1], ends[0][first][0], cache)
            totals.append((best[n-1][o]+back, first, o))
    if not totals:
        plan.errors.append(f'环线无法闭合：{" → ".join(f"P{p}" for p in pids)} 之间没有可用路径')
        return plan
    total, first, last = min(totals)
    chosen = [last]
    for i in range(n-1, 0, -1):
        chosen.append(parent[i][chosen[-1]])
    chosen.reverse()
    chosen[0] = first

    for i, (pid, o) in enumerate(zip(pids, chosen)):
        plan.points.extend(ends[i][o])
        if len(ends[i][o]) > 1:
            plan.walk_seconds += abs(ends[i][o][-1].x-ends[i][o][0].x)/cfg['physics']['walk_speed']
    for i, pid in enumerate(pids):
        nxt = (i+1) % n
        a, b = ends[i][chosen[i]][-1], ends[nxt][chosen[nxt]][0]
        seconds = leg_cost(graph, cfg, a, b, cache)
        if not math.isfinite(seconds):
            plan.errors.append(f'P{pid} → P{pids[nxt]} 无路径（可能只能下跳不能上去）')
            continue
        platforms, actions = _leg_detail(graph, cfg, a, b)
        if any(act in actions for act in ('climb_up', 'climb_down', 'climb_jump')):
            plan.warnings.append(f'P{pid} → P{pids[nxt]} 使用绳梯/锁链')
        plan.legs.append(PatrolLeg(pid, a.x, pids[nxt], b.x, round(seconds, 3),
                                   tuple(platforms), actions))
        plan.transition_seconds += seconds
    if plan.errors:
        plan.points = []
        return plan
    plan.transition_seconds = round(plan.transition_seconds, 3)
    plan.loop_seconds = plan.walk_seconds + plan.transition_seconds
    return plan
