"""指定平台巡逻的纯算法（M5_FIXED_PATROL_SPEC §3、§4.1、§4.2）：坐标换算、点选命中、单平台端点、路线文件。

不依赖 Qt 或桥接，供路线编辑界面、战斗循环和后续控制台共用；拓扑只读。
"""
from dataclasses import dataclass, field, replace
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import tempfile

from src.combat.approach import rope_safe_positions
from src.combat.sweep import SweepPoint

ROUTE_VERSION = 1
MODES = ('single', 'multi')
_BAD_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_RESERVED = {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)), *(f'LPT{i}' for i in range(1, 10))}


class RouteError(ValueError):
    """路线无效：原因写在消息中，界面和启动接口直接展示。"""


# ---- 坐标换算（scene.png / render-report 均为1:1世界坐标，scale为界面显示倍率） ----

def _check_view(bounds, scale):
    left, top, right, bottom = (float(v) for v in bounds)
    if not (all(math.isfinite(v) for v in (left, top, right, bottom)) and right > left and bottom > top):
        raise RouteError(f'世界边界无效：{bounds}')
    if not (math.isfinite(scale) and scale > 0):
        raise RouteError(f'显示倍率无效：{scale}')
    return left, top


def world_to_pixel(wx, wy, bounds, scale=1.):
    left, top = _check_view(bounds, scale)
    return (wx-left)*scale, (wy-top)*scale


def pixel_to_world(px, py, bounds, scale=1.):
    left, top = _check_view(bounds, scale)
    return px/scale+left, py/scale+top


# ---- 点选 → 平台 ----

def pick_platform(graph, wx, wy, cfg):
    """点击位置下方最近的平台表面；点在表面略下方也可命中，但权重加倍（人站在表面上方）。"""
    if not (math.isfinite(wx) and math.isfinite(wy)):
        return None
    settings = cfg['patrol_route']
    above, below = float(settings['pick_above_px']), float(settings['pick_below_px'])
    candidates = []
    for platform in graph.platforms.values():
        if not platform.x_min <= wx <= platform.x_max:
            continue
        surface = platform.surface_y_at(wx)
        if surface is None:
            continue
        d = surface-wy                      # 世界y向下为正；d>0 表示表面在点击位置下方
        if -above <= d <= below:
            candidates.append((d if d >= 0 else -d*2, platform.id))
    return min(candidates)[1] if candidates else None


# ---- 单平台两端点 ----

def _nearest_safe(x, platform, graph, cfg, lo, hi):
    safe = [c for c in rope_safe_positions([x], platform, graph, cfg) if lo <= c <= hi]
    return min(safe, key=lambda c: abs(c-x)) if safe else x


def single_platform_points(graph, platform_id, cfg, x_range=None, inset=(0., 0.)):
    """整个平台（扣防跌落边距、避开绳顶）两端往返；跨度不超过point_span_px时原地守点。

    inset 为防击落内缩（左、右，见 edge_guard），在 x_range 之内再往平台内侧收。
    """
    platform = graph.platforms.get(platform_id)
    if platform is None:
        raise RouteError(f'P{platform_id} 不在当前拓扑中')
    margin = cfg['motion']['edge_margin']
    lo, hi = platform.x_min+margin, platform.x_max-margin
    if lo > hi:
        raise RouteError(f'P{platform_id} 平台太窄（宽{platform.x_max-platform.x_min:g}px，两侧边距各{margin}px）')
    if x_range is not None:
        a, b = (float(v) for v in x_range)
        if not (math.isfinite(a) and math.isfinite(b) and a < b):
            raise RouteError(f'P{platform_id} 巡逻范围无效：{x_range}')
        lo, hi = max(lo, a), min(hi, b)
        if lo > hi:
            raise RouteError(f'P{platform_id} 巡逻范围 {x_range} 与平台可走区间不重叠，范围太窄')
    if inset[0] or inset[1]:
        # 内缩上限已保证跨度不低于守点阈值；x_range 很窄时内缩无处可收就保持原范围。
        if hi-lo-inset[0]-inset[1] >= 0:
            lo, hi = lo+inset[0], hi-inset[1]
    left = _nearest_safe(lo, platform, graph, cfg, lo, hi)
    right = _nearest_safe(hi, platform, graph, cfg, lo, hi)
    if right-left <= cfg['sweep'].get('point_span_px', 160.):
        mid = (lo+hi)/2
        return [SweepPoint(platform_id, _nearest_safe(mid, platform, graph, cfg, lo, hi))]
    return [SweepPoint(platform_id, left), SweepPoint(platform_id, right)]


# ---- 路线文件 ----

@dataclass(frozen=True)
class PatrolPlatform:
    platform_id: int
    pick: tuple
    x_range: tuple | None = None


@dataclass(frozen=True)
class PatrolRoute:
    version: int
    map_id: str
    name: str
    patrol_mode: str
    topology_signature: str
    platforms: tuple
    created_at: str


@dataclass
class ResolvedRoute:
    """按当前拓扑解析后的路线；points 为 SweepRoute 路线点。"""
    route: PatrolRoute
    platform_ids: list
    x_ranges: list
    points: list
    remapped: bool = False
    warnings: list = field(default_factory=list)
    plan: object = None          # PatrolRoutePlan；固定平台模式为单点计划


def new_route(map_id, name, patrol_mode, topology_signature, platforms):
    route = PatrolRoute(ROUTE_VERSION, str(map_id), name, patrol_mode, topology_signature,
                        tuple(platforms), datetime.now().astimezone().isoformat(timespec='seconds'))
    validate_route(route)
    return route


def _finite_pair(value, what):
    if (not isinstance(value, (list, tuple)) or len(value) != 2
            or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in value)):
        raise RouteError(f'{what}必须是两个有限数字：{value!r}')
    return float(value[0]), float(value[1])


def check_name(name):
    if (not isinstance(name, str) or not name.strip() or name != name.strip() or name in ('.', '..')
            or _BAD_NAME.search(name) or name.rstrip('.') != name or name.upper() in _RESERVED):
        raise RouteError(f'路线名不能用作文件名：{name!r}')
    return name


def validate_route(route):
    """结构与模式校验；不依赖拓扑。"""
    if route.version != ROUTE_VERSION:
        raise RouteError(f'不支持的路线版本：{route.version}')
    if not isinstance(route.map_id, str) or not route.map_id:
        raise RouteError('路线缺少地图ID')
    check_name(route.name)
    if route.patrol_mode not in MODES:
        raise RouteError(f'巡逻模式必须是 single 或 multi：{route.patrol_mode!r}（全图巡逻不需要路线文件）')
    if not isinstance(route.topology_signature, str):
        raise RouteError('拓扑签名必须是字符串')
    if not route.platforms:
        raise RouteError('路线没有选择平台')
    for entry in route.platforms:
        if isinstance(entry.platform_id, bool) or not isinstance(entry.platform_id, int):
            raise RouteError(f'平台编号必须是整数：{entry.platform_id!r}')
        _finite_pair(entry.pick, '点选位置')
        if entry.x_range is not None:
            a, b = _finite_pair(entry.x_range, '巡逻范围')
            if a >= b:
                raise RouteError(f'P{entry.platform_id} 巡逻范围左端必须小于右端：{entry.x_range}')
    count = len(route.platforms)
    if route.patrol_mode == 'single' and count != 1:
        raise RouteError(f'固定平台模式必须恰好选择1个平台，当前{count}个')
    if route.patrol_mode == 'multi' and count < 2:
        raise RouteError(f'多平台模式至少选择2个平台，当前{count}个')
    ids = [entry.platform_id for entry in route.platforms]
    if len(set(ids)) != len(ids):
        raise RouteError(f'平台重复：{ids}')
    return route


def route_to_dict(route):
    return {'version': route.version, 'map_id': route.map_id, 'name': route.name,
            'patrol_mode': route.patrol_mode, 'topology_signature': route.topology_signature,
            'platforms': [{'platform_id': p.platform_id, 'pick': list(p.pick),
                           'x_range': None if p.x_range is None else list(p.x_range)} for p in route.platforms],
            'created_at': route.created_at}


def route_from_dict(data):
    try:
        platforms = []
        for entry in data['platforms']:
            if not isinstance(entry, dict):
                raise RouteError(f'平台条目格式错误：{entry!r}')
            x_range = entry.get('x_range')
            platforms.append(PatrolPlatform(entry['platform_id'], _finite_pair(entry['pick'], '点选位置'),
                                            None if x_range is None else _finite_pair(x_range, '巡逻范围')))
        # M7编辑器草稿没有created_at，且带editor_source/preview等附加字段；附加字段只读忽略。
        route = PatrolRoute(data['version'], data['map_id'], data['name'], data['patrol_mode'],
                            data['topology_signature'], tuple(platforms), data.get('created_at', ''))
    except (KeyError, TypeError) as exc:
        raise RouteError(f'路线文件缺少字段或格式错误：{exc}') from exc
    if not isinstance(route.created_at, str):
        raise RouteError('created_at 必须是字符串')
    return validate_route(route)


def route_path(name, directory):
    return Path(directory)/f'{check_name(name)}.json'


def save_route(route, directory):
    """校验后原子写入 <directory>/<name>.json，已存在则覆盖。"""
    validate_route(route)
    path = route_path(route.name, directory)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(route_to_dict(route), ensure_ascii=False, indent=2, allow_nan=False)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, suffix='.tmp', delete=False) as stream:
        temporary = stream.name
        stream.write(payload)
    try:
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return path


def load_route(source, directory=None):
    """source 为路线文件路径，或配合 directory 的路线名。"""
    path = Path(source) if directory is None or isinstance(source, Path) else route_path(source, directory)
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except OSError as exc:
        raise RouteError(f'无法读取路线文件 {path}：{exc}') from exc
    except ValueError as exc:
        raise RouteError(f'路线文件不是有效JSON {path}：{exc}') from exc
    if not isinstance(data, dict):
        raise RouteError(f'路线文件格式错误：{path}')
    return route_from_dict(data)


def topology_signature(map_dir, cfg):
    """与拓扑缓存相同的签名；只读调用 M3 拓扑模块。"""
    from src.topology.builder import BuildParams, Physics
    from src.topology.cache import signature
    return signature(Path(map_dir)/'map.json', Physics.from_cfg(cfg['physics']), BuildParams.from_cfg(cfg['topology']))


def resolve_route(route, graph, map_id, signature, cfg, guard=None):
    """按当前地图和拓扑解析路线；签名变化时用点选位置重新定位平台。"""
    validate_route(route)
    if route.map_id != str(map_id):
        raise RouteError(f'路线属于地图 {route.map_id}，当前地图为 {map_id}')
    remapped = route.topology_signature != signature
    ids = []
    for entry in route.platforms:
        if remapped:
            pid = pick_platform(graph, entry.pick[0], entry.pick[1], cfg)
            if pid is None:
                raise RouteError(f'拓扑已变化，点选位置 {entry.pick} 无法重新定位到平台（原P{entry.platform_id}）')
        else:
            pid = entry.platform_id
            if pid not in graph.platforms:
                raise RouteError(f'P{pid} 不在当前拓扑中')
        ids.append(pid)
    if len(set(ids)) != len(ids):
        raise RouteError(f'平台重复：{ids}' + ('（重新定位后）' if remapped else ''))
    ranges = [entry.x_range for entry in route.platforms]
    resolved = ResolvedRoute(route, ids, ranges, [], remapped)
    plan = _plan_route(graph, route, ids, ranges, cfg, guard=guard)
    if plan.errors:
        raise RouteError('；'.join(plan.errors))
    resolved.points = list(plan.points)
    resolved.plan = plan
    resolved.warnings.extend(plan.warnings)
    if remapped:
        resolved.warnings.append('拓扑签名已变化，平台按点选位置重新定位，请在编辑界面核对')
    return resolved


def loop_seconds(points, graph, cfg):
    """闭环每段按规划耗时累加；返回(整圈秒数, 跨平台移动秒数)，任一段无路径为inf。"""
    from src.topology.planner import find_path
    speed = cfg['physics']['walk_speed']
    total = transition = 0.
    if len(points) < 2:
        return 0., 0.
    for a, b in zip(points, points[1:]+points[:1]):
        plan = find_path(graph, a.platform_id, a.x, b.platform_id, speed, goal_x=b.x)
        seconds = math.inf if plan is None else plan.total_time
        total += seconds
        if a.platform_id != b.platform_id:
            transition += seconds
    return total, transition


# ---- 多平台环线：进入方向DP与可达性（规格§4.3） ----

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


def plan_multi_platform(graph, platform_ids, cfg, x_ranges=None, cost=None, guard=None):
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
                from src.combat.edge_guard import platform_guard
                pg = platform_guard(graph, pid, cfg, pids, guard)
                plan.guards[pid] = pg
                inset = (pg.left.inset, pg.right.inset)
            ends.append(_endpoint_directions(single_platform_points(graph, pid, cfg, x_range, inset)))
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
        if 'climb_up' in actions or 'climb_down' in actions:
            plan.warnings.append(f'P{pid} → P{pids[nxt]} 使用绳梯')
        plan.legs.append(PatrolLeg(pid, a.x, pids[nxt], b.x, round(seconds, 3),
                                   tuple(platforms), actions))
        plan.transition_seconds += seconds
    if plan.errors:
        plan.points = []
        return plan
    plan.transition_seconds = round(plan.transition_seconds, 3)
    plan.loop_seconds = plan.walk_seconds + plan.transition_seconds
    return plan


def _plan_route(graph, route, ids, ranges, cfg, cost=None, guard=None):
    """single 与 multi 共用同一规划：单平台时方向DP退化为固定 L→R 往返。"""
    return plan_multi_platform(graph, ids, cfg, ranges, cost=cost, guard=guard)


def list_routes(directory, graph, map_id, signature, cfg, guard=None):
    """列出目录下全部路线及其在当前拓扑上的校验结果；损坏文件也列出原因。"""
    result = []
    for path in sorted(Path(directory).glob('*.json')) if Path(directory).is_dir() else []:
        entry = {'name': path.stem, 'file': str(path)}
        try:
            route = load_route(path)
            resolved = resolve_route(route, graph, map_id, signature, cfg, guard)
            seconds, _ = loop_seconds(resolved.points, graph, cfg)
            entry.update(name=route.name, patrol_mode=route.patrol_mode, platforms=resolved.platform_ids,
                         remapped=resolved.remapped, valid=True, executable=True,
                         loop_seconds=round(seconds, 3) if math.isfinite(seconds) else None,
                         legs=[{'from_platform': leg.from_platform, 'to_platform': leg.to_platform,
                                'seconds': leg.seconds, 'via': list(leg.platforms)}
                               for leg in (resolved.plan.legs if resolved.plan else [])],
                         edge_guard=guard_summary(resolved.plan),
                         warnings=resolved.warnings)
        except RouteError as exc:
            entry.update(valid=False, executable=False, error=str(exc))
        result.append(entry)
    return result


def guard_entry(pid, guard):
    return {'platform_id': pid, 'cap': guard.cap,
            'left': {'inset': guard.left.inset, 'reason': guard.left.reason},
            'right': {'inset': guard.right.inset, 'reason': guard.right.reason}}


def guard_summary(plan):
    """各平台两端内缩，供 /patrol/routes、状态和编辑器显示。"""
    return [guard_entry(pid, g) for pid, g in plan.guards.items()] if plan is not None else []


def with_platforms(route, platforms):
    """编辑界面修改平台后生成新路线对象（仍须通过校验）。"""
    return validate_route(replace(route, platforms=tuple(platforms)))
