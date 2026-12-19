"""指定平台巡逻的防击落端点内缩（docs/specs/M5_EDGE_MARGIN.md）。

刚刷新的怪会把贴边巡逻的角色击飞下平台，回到路线要额外花时间。这里按平台出生点、
这一侧能否掉下去、掉下去回路线要多久，决定每个端点往平台内侧收多少；纯函数，只读拓扑。
运行时被同一端击落多次可以再加收（runtime_extra），但总内缩受同一上限约束。
"""
from dataclasses import dataclass, field
import math


@dataclass(frozen=True)
class EndGuard:
    inset: float          # 实际内缩（已截到上限）
    reason: str           # 界面/事件说明
    wanted: float = 0.    # 截断前的需求，用于判断运行时加收是否还有余量


@dataclass
class PlatformGuard:
    """一个平台两端的内缩；cap 为两端各自允许的最大内缩。"""
    left: EndGuard
    right: EndGuard
    cap: float


@dataclass
class GuardContext:
    """规划时需要的地图信息：每个平台的出生点 x、蒸汽喷口 x，及运行期已加收量。"""
    spawn_xs: dict = field(default_factory=dict)          # pid -> [x, ...]（全怪物）
    runtime_extra: dict = field(default_factory=dict)     # (pid, 'left'|'right') -> px
    steam_xs: dict = field(default_factory=dict)          # pid -> [x, ...]
    station_spawn_xs: dict = field(default_factory=dict)  # pid -> [x, ...]（仅该平台最高等级怪）
    spawn_levels: dict = field(default_factory=dict)      # pid -> [(x, level|None), ...]


def settings(cfg):
    g = (cfg.get('patrol_route') or {}).get('edge_guard') or {}
    return {
        'enabled': bool(g.get('enabled', True)),
        'knockback_px': float(g.get('knockback_px', 80.)),
        'near_spawn_px': float(g.get('near_spawn_px', 200.)),
        'free_return_s': float(g.get('free_return_s', 1.5)),
        'keep_hit_px': float(g.get('keep_hit_px', 30.)),
        'runtime_step_px': float(g.get('runtime_step_px', 40.)),
        'runtime_after_falls': int(g.get('runtime_after_falls', 2)),
        'runtime_max_px': float(g.get('runtime_max_px', 40.)),
    }


def _skill_half_width(cfg):
    from src.common.skills import horizontal_reach, selected_skill
    return horizontal_reach(selected_skill(cfg))


def end_cap(platform, cfg, opts):
    """每端内缩上限：不丢边缘的怪（技能半宽-keep_hit），也不把往返跨度压到守点阈值以下。"""
    span = platform.x_max-platform.x_min-2*cfg['motion']['edge_margin']
    keep = max(0., _skill_half_width(cfg)-opts['keep_hit_px'])
    room = max(0., (span-cfg['sweep'].get('point_span_px', 160.))/2)
    return min(keep, room)


def _return_seconds(graph, cfg, edge, route_pids):
    """掉下后回到任一路线平台的规划耗时；与 patrol_rejoined 同口径（落到路线平台即回归）。"""
    from src.topology.planner import find_path
    landing = (edge.landing[0]+edge.landing[1])/2
    if edge.target in route_pids:
        return 0.
    best = math.inf
    for pid in route_pids:
        if pid not in graph.platforms:
            continue
        path = find_path(graph, edge.target, landing, pid, cfg['physics']['walk_speed'])
        if path is not None:
            best = min(best, path.total_time)
    return best


def platform_guard(graph, pid, cfg, route_pids, context):
    """算一个平台两端的内缩。route_pids 为整条路线的平台（掉到路线上的平台视为不亏）。"""
    opts = settings(cfg)
    platform = graph.platforms[pid]
    cap = end_cap(platform, cfg, opts)
    spawns = list(context.spawn_xs.get(pid, ())) if context else []
    ends = {}
    for side, end in (('left', platform.x_min), ('right', platform.x_max)):
        extra = float((context.runtime_extra if context else {}).get((pid, side), 0.))
        if not opts['enabled']:
            ends[side] = EndGuard(0., '未启用')
            continue
        if not spawns:
            ends[side] = EndGuard(0., '无出生点')
            continue
        offs = [e for e in graph.out_edges(pid) if e.action == 'walk_off' and e.direction == side]
        if not offs:
            ends[side] = EndGuard(0., '墙/封闭端')
            continue
        back = min(_return_seconds(graph, cfg, e, set(route_pids)) for e in offs)
        target = '/'.join(f'P{e.target}' for e in offs)
        if back <= opts['free_return_s'] and not extra:
            text = '掉下即在路线上' if back == 0 else f'掉到{target}回路线{back:.1f}s'
            ends[side] = EndGuard(0., text)
            continue
        near = any(abs(x-end) <= opts['near_spawn_px'] for x in spawns)
        base = 0. if back <= opts['free_return_s'] else (opts['knockback_px'] if near else opts['knockback_px']/2)
        wanted = base+extra
        inset = min(wanted, cap)
        text = (f'掉到{target}回路线{"无路径" if math.isinf(back) else f"{back:.1f}s"}'
                f'，{"端点附近有出生点" if near else "出生点较远"}'
                + (f'，运行中加收{extra:g}' if extra else '')
                + ('，已到上限' if wanted > cap else ''))
        ends[side] = EndGuard(round(inset, 1), text, wanted)
    return PlatformGuard(ends['left'], ends['right'], round(cap, 1))


def spawn_xs_by_platform(spawns):
    result = {}
    for s in spawns:
        result.setdefault(s.platform_id, []).append(s.x)
    return result


def context_from_map(map_doc, graph, cfg):
    from src.combat.sites import filter_highest_level_xs, load_spawns, spawn_level_pairs
    steam = {}
    tol = float(cfg['combat'].get('platform_tolerance_px', 18))
    for tr in (map_doc or {}).get('traps') or ():
        if tr.get('kind') == 'steam':
            cx = (float(tr.get('x1', 0)) + float(tr.get('x2', 0))) / 2.0
            cy = max(float(tr.get('y1', 0)), float(tr.get('y2', 0)))
            p = graph.platform_below(cx, cy - 8.0, tolerance=tol + 24.0)
            if p is not None:
                steam.setdefault(p.id, []).append(cx)
    spawns = load_spawns(map_doc, graph, cfg)
    pairs = spawn_level_pairs(spawns)
    station_xs = {pid: filter_highest_level_xs(entries) for pid, entries in pairs.items()}
    return GuardContext(spawn_xs_by_platform(spawns), steam_xs=steam,
                        station_spawn_xs=station_xs, spawn_levels=pairs)
