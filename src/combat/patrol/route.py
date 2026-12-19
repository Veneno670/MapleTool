"""指定平台巡逻的路线文件（M5_FIXED_PATROL_SPEC §3）：读写、校验、按当前拓扑解析、列出路线。

单平台规划在 platform_plan.py，多平台规划在 multi_plan.py。不依赖 Qt 或桥接，供路线编辑界面、
战斗循环和控制台共用；拓扑只读。
"""
from dataclasses import dataclass, field
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import tempfile

from src.combat.patrol.multi_plan import plan_multi_platform
from src.combat.patrol.platform_plan import RouteError, SinglePlan, pick_platform, single_plan

ROUTE_VERSION = 1
MODES = ('single', 'multi', 'anchor')
ANCHOR_KEYS = ('x', 'tolerance_px')
# 旧定点路线的字段：offset_px 仍用于换算没有 x 的旧定点；定时巡逻与旧小步追开关读入时忽略，保存时不再写出。
LEGACY_ANCHOR_KEYS = ('offset_px', 'interval_factor', 'interval_s', 'sweep_laps', 'chase_on_platform')
FLOWER_KEYS = ('enabled', 'lead_s', 'max_wait_s', 'retry_s', 'tolerance_px', 'x', 'platform_id')
_BAD_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_RESERVED = {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)), *(f'LPT{i}' for i in range(1, 10))}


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
    anchor: dict | None = None    # 单平台站点参数（x、容差）；None / 缺 x 时站点取刷新点中点
    chase_on_platform: bool | None = None   # 单平台追怪开关；None 按开（旧路线一律按开读入）
    flower: dict | None = None    # 吃花参数（MOB_CHASE §4.9）；x 为吃花位，旧定点路线没有 x 时用定点
    merge_steps: bool | None = None   # 单平台合并相邻小台阶开关；None 按开（旧路线一律按开读入）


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
    single: SinglePlan | None = None   # 单平台的追怪范围、站点、追怪与吃花参数
    multi_flower: dict | None = None   # 多平台（双台）吃花配置：{'platform_id', 'x', 'tolerance_px', 'opts'}


def new_route(map_id, name, patrol_mode, topology_signature, platforms, anchor=None, chase_on_platform=None,
              flower=None, merge_steps=None):
    route = PatrolRoute(ROUTE_VERSION, str(map_id), name, patrol_mode, topology_signature,
                        tuple(platforms), datetime.now().astimezone().isoformat(timespec='seconds'),
                        None if anchor is None else dict(anchor), chase_on_platform,
                        None if flower is None else dict(flower), merge_steps)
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
        raise RouteError(f'巡逻模式必须是 single、multi 或 anchor：{route.patrol_mode!r}（全图巡逻不需要路线文件）')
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
    if route.patrol_mode == 'anchor' and count != 1:
        raise RouteError(f'单平台定点模式必须恰好选择1个平台，当前{count}个')
    if route.anchor is not None:
        if route.patrol_mode == 'multi':
            raise RouteError('anchor 参数只用于单平台模式')
        check_anchor(route.anchor)
    if route.chase_on_platform is not None and not isinstance(route.chase_on_platform, bool):
        raise RouteError(f'chase_on_platform 必须是 true/false：{route.chase_on_platform!r}')
    if route.merge_steps is not None:
        if route.patrol_mode == 'multi':
            raise RouteError('merge_steps 参数只用于单平台模式')
        if not isinstance(route.merge_steps, bool):
            raise RouteError(f'merge_steps 必须是 true/false：{route.merge_steps!r}')
    if route.flower is not None:
        check_flower(route.flower, route.patrol_mode)
    ids = [entry.platform_id for entry in route.platforms]
    if len(set(ids)) != len(ids):
        raise RouteError(f'平台重复：{ids}')
    return route


def _number(value):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def check_anchor(anchor):
    """定点参数的结构校验；与平台相关的范围（x 在可走区间内）由 resolve_anchor 检查。"""
    if not isinstance(anchor, dict):
        raise RouteError(f'anchor 必须是对象：{anchor!r}')
    unknown = set(anchor)-set(ANCHOR_KEYS)-set(LEGACY_ANCHOR_KEYS)
    if unknown:
        raise RouteError(f'anchor 含未知字段：{sorted(unknown)}')
    for key in ('x', 'offset_px'):
        if anchor.get(key) is not None and not _number(anchor[key]):
            raise RouteError(f'anchor.{key} 必须是有限数字或 null：{anchor[key]!r}')
    if anchor.get('x') is not None and anchor.get('offset_px'):
        raise RouteError('定点偏移不能与绝对坐标 x 同时设置')
    if anchor.get('tolerance_px') is not None and not (_number(anchor['tolerance_px']) and anchor['tolerance_px'] > 0):
        raise RouteError(f'anchor.tolerance_px 必须是正数：{anchor["tolerance_px"]!r}')
    return anchor


def check_flower(flower, mode):
    """吃花参数的结构校验；位置是否在平台上由 single_plan 检查。"""
    if not isinstance(flower, dict):
        raise RouteError(f'flower 必须是对象：{flower!r}')
    unknown = set(flower)-set(FLOWER_KEYS)
    if unknown:
        raise RouteError(f'flower 含未知字段：{sorted(unknown)}')
    if not isinstance(flower.get('enabled', False), bool):
        raise RouteError(f'flower.enabled 必须是 true/false：{flower.get("enabled")!r}')
    for key in ('lead_s', 'max_wait_s', 'retry_s', 'tolerance_px'):
        if flower.get(key) is not None and not (_number(flower[key]) and flower[key] > 0):
            raise RouteError(f'flower.{key} 必须是正数：{flower[key]!r}')
    if flower.get('x') is not None and not _number(flower['x']):
        raise RouteError(f'flower.x 必须是有限数字：{flower["x"]!r}')
    if flower.get('platform_id') is not None and (isinstance(flower['platform_id'], bool) or not isinstance(flower['platform_id'], int)):
        raise RouteError(f'flower.platform_id 必须是整数：{flower["platform_id"]!r}')
    if flower.get('enabled') and mode in ('single', 'multi') and flower.get('x') is None:
        raise RouteError('吃花需要在平台上选择位置')
    return flower


def route_to_dict(route):
    data = {'version': route.version, 'map_id': route.map_id, 'name': route.name,
            'patrol_mode': route.patrol_mode, 'topology_signature': route.topology_signature,
            'platforms': [{'platform_id': p.platform_id, 'pick': list(p.pick),
                           'x_range': None if p.x_range is None else list(p.x_range)} for p in route.platforms],
            'created_at': route.created_at}
    if route.anchor is not None:
        data['anchor'] = {k: v for k, v in route.anchor.items()
                          if k in ANCHOR_KEYS or (k == 'offset_px' and route.anchor.get('x') is None and v)}
    if route.chase_on_platform is not None:
        data['chase_on_platform'] = route.chase_on_platform
    if route.merge_steps is not None:
        data['merge_steps'] = route.merge_steps
    if route.flower is not None:
        data['flower'] = dict(route.flower)
    return data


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
        anchor, flower = data.get('anchor'), data.get('flower')
        route = PatrolRoute(data['version'], data['map_id'], data['name'], data['patrol_mode'],
                            data['topology_signature'], tuple(platforms), data.get('created_at', ''),
                            None if anchor is None else dict(anchor) if isinstance(anchor, dict) else anchor,
                            data.get('chase_on_platform'),
                            None if flower is None else dict(flower) if isinstance(flower, dict) else flower,
                            data.get('merge_steps'))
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
    if route.patrol_mode in ('single', 'anchor'):
        resolved.single = route_single_plan(route, graph, ids[0], ranges[0], cfg, plan.points, guard)
        if route.patrol_mode == 'single':
            resolved.points = list(resolved.single.endpoints)     # 合并小台阶、吃花限制后的巡逻端点
        if resolved.single.point_source == 'legacy_auto':
            resolved.warnings.append('旧定点路线用「中点 + 偏移」设站点，已按原规则换算；在编辑器里打开再保存即可')
    elif route.patrol_mode == 'multi' and route.flower and route.flower.get('enabled'):
        from src.combat.flower import flower_settings
        from src.combat.patrol.platform_plan import auto_tolerance, walk_bounds
        raw_pid = route.flower.get('platform_id')
        if raw_pid is not None and remapped:
            orig_ids = [e.platform_id for e in route.platforms]
            f_pid = ids[orig_ids.index(raw_pid)] if raw_pid in orig_ids else raw_pid
        else:
            f_pid = ids[0] if raw_pid is None else int(raw_pid)
        if f_pid not in ids:
            raise RouteError(f'双台吃花平台 P{f_pid} 不在所选路线平台 {ids} 中')
        _, f_lo, f_hi = walk_bounds(graph, f_pid, cfg)
        fx = float(route.flower['x'])
        if not f_lo <= fx <= f_hi:
            raise RouteError(f'P{f_pid} 吃花位 x={fx:g} 超出平台安全范围 {f_lo:g} → {f_hi:g}')
        tol = route.flower.get('tolerance_px')
        tol = float(tol) if tol is not None else auto_tolerance(f_hi - f_lo, cfg)
        resolved.multi_flower = {'platform_id': f_pid, 'x': fx, 'tolerance_px': tol,
                                 'opts': flower_settings(cfg, route.flower)}
    resolved.warnings.extend(plan.warnings)
    if remapped:
        resolved.warnings.append('拓扑签名已变化，平台按点选位置重新定位，请在编辑界面核对')
    return resolved


def _plan_route(graph, route, ids, ranges, cfg, cost=None, guard=None):
    """single、multi 与 anchor 共用同一规划：单平台（定点开 / 关）时方向DP退化为固定 L→R 往返。"""
    mode = 'single' if route.patrol_mode == 'anchor' else route.patrol_mode
    return plan_multi_platform(graph, ids, cfg, ranges, cost=cost, guard=guard, mode=mode)


def route_single_plan(route, graph, platform_id, x_range, cfg, endpoints, guard=None):
    """按路线文件生成单平台计划；旧路线的追怪开关缺省按开。

    single 与 anchor 两种旧模式都按「守站点」执行（MOB_CHASE §4.11）；端点按 10-17 定点规则，不叠加防击落内缩。
    """
    return single_plan(graph, platform_id, cfg, x_range, anchor_on=True,
                       anchor=route.anchor, chase=route.chase_on_platform is not False, flower=route.flower,
                       spawn_xs=guard.spawn_xs.get(platform_id, []) if guard else [],
                       step_spawns=guard.spawn_xs if guard else None,
                       steam_xs=guard.steam_xs.get(platform_id, []) if guard and hasattr(guard, 'steam_xs') else (),
                       spawn_levels=guard.spawn_levels if guard and hasattr(guard, 'spawn_levels') else None,
                       merge_steps=route.merge_steps is not False)


def list_routes(directory, graph, map_id, signature, cfg, guard=None):
    """列出目录下全部路线及其在当前拓扑上的校验结果；损坏文件也列出原因。"""
    result = []
    for path in sorted(Path(directory).glob('*.json')) if Path(directory).is_dir() else []:
        entry = {'name': path.stem, 'file': str(path)}
        try:
            route = load_route(path)
            resolved = resolve_route(route, graph, map_id, signature, cfg, guard)
            seconds, _ = loop_seconds(resolved.points, graph, cfg)
            if resolved.single is not None:
                entry['single'] = resolved.single.summary()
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
