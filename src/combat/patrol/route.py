"""指定平台巡逻的纯算法（M5_FIXED_PATROL_SPEC §3、§4.1、§4.2）：坐标换算、点选命中、单平台端点、路线文件。

不依赖 Qt 或桥接，供路线编辑界面、战斗循环和后续控制台共用；拓扑只读。
"""
from src.common.skills import selected_skill
from dataclasses import dataclass, field
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import tempfile

from src.combat.approach import rope_safe_positions
from src.combat.sweep.route import SweepPoint

ROUTE_VERSION = 1
MODES = ('single', 'multi', 'anchor')
ANCHOR_KEYS = ('x', 'tolerance_px')
# 旧定点路线的字段：offset_px 仍用于换算没有 x 的旧定点；定时巡逻与旧小步追开关读入时忽略，保存时不再写出。
LEGACY_ANCHOR_KEYS = ('offset_px', 'interval_factor', 'interval_s', 'sweep_laps', 'chase_on_platform')
FLOWER_KEYS = ('enabled', 'lead_s', 'max_wait_s', 'retry_s', 'tolerance_px', 'x')
_BAD_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_RESERVED = {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)), *(f'LPT{i}' for i in range(1, 10))}


class RouteError(ValueError):
    """路线无效：原因写在消息中，界面和启动接口直接展示。"""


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


def walk_bounds(graph, platform_id, cfg, x_range=None, inset=(0., 0.)):
    """平台可走区间 (platform, lo, hi)：扣防跌落边距、限定 x_range，再按防击落内缩往内收。"""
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
    return platform, lo, hi


def patrol_center(lo, hi, spawn_xs):
    xs = sorted(float(x) for x in spawn_xs if lo <= float(x) <= hi)
    return (xs[0]+xs[-1])/2 if len(xs) >= 2 else (lo+hi)/2


def short_patrol_bounds(lo, hi, center, spawn_xs):
    """最多左右20px；不得向刷新点靠近到10px以内或跨过它。"""
    left, right = max(lo, center-20.), min(hi, center+20.)
    for x in spawn_xs:
        if x < center:
            left = max(left, min(center, x+10.))
        elif x > center:
            right = min(right, max(center, x-10.))
    return left, right


def single_platform_points(graph, platform_id, cfg, x_range=None, inset=(0., 0.),
                           *, spawn_xs=(), short_walk=False, avoid_rope=True):
    """仅清怪端点；绝不用于裁剪导航动作的起跳、下跳、绳梯或回位位置。"""
    platform = graph.platforms.get(platform_id)
    if platform is None:
        raise RouteError(f'P{platform_id} 不在当前拓扑中')
    lo, hi = float(platform.x_min), float(platform.x_max)
    if x_range is not None:
        lo, hi = max(lo, x_range[0]), min(hi, x_range[1])
    if lo > hi:
        raise RouteError('巡逻范围与平台不重叠')
    center = patrol_center(lo, hi, spawn_xs)
    reach = max(0., skill_half_width(cfg)-10.)
    left, right = lo+reach, hi-reach
    # 原防击落内缩仍独立计算并生效，不删除其风险条件和运行时加收。
    if right-left-inset[0]-inset[1] >= 0:
        left, right = left+inset[0], right-inset[1]
    if right-left <= 2*cfg['motion']['walk_tolerance']:
        if short_walk:
            left, right = short_patrol_bounds(lo, hi, center, spawn_xs)
            if right-left <= 2*cfg['motion']['min_tolerance']:
                raise RouteError('刷新点间没有足够的安全移动空间，请调整平台或站位')
        else:
            left = right = center
    if avoid_rope:
        left = _nearest_safe(left, platform, graph, cfg, lo, hi)
        right = _nearest_safe(right, platform, graph, cfg, lo, hi)
    return [SweepPoint(platform_id, x) for x in sorted(set((left, right)))]


# ---- 单平台（定点开 / 关，docs/backlog/MOB_CHASE.md §4.0、§4.6） ----

def skill_half_width(cfg):
    """当前扫荡技能判定框的较短半宽；定点容差不能超过它，否则站在容差边上打不到中点。"""
    from src.common.skills import horizontal_reach
    return horizontal_reach(selected_skill(cfg))


def anchor_settings(cfg, overrides=None):
    """配置默认值叠加路线文件里的 anchor 覆盖项；None 表示沿用默认。"""
    base = dict(cfg['patrol_route'].get('anchor', {}))
    for key, value in (overrides or {}).items():
        if value is not None:
            base[key] = value
    return base


def auto_tolerance(span, cfg):
    """路线没指定时的站位容差（站点、吃花位共用，站在其两侧这么远以内都算到了）。
    配了 anchor.default_tolerance_px（11-08 用户定 50px）就用它；没配才按平台可走跨度×tolerance_ratio 自适应。
    不低于两倍到点容差、不超过技能半宽-保留距离，也不超过可走跨度的四分之一（短平台）。"""
    opts = cfg['patrol_route'].get('anchor', {})
    floor = 2*float(cfg['motion']['walk_tolerance'])
    ceiling = max(floor, skill_half_width(cfg)-float(opts.get('keep_hit_px', 30.)))
    fixed = opts.get('default_tolerance_px')
    if fixed is not None:
        return round(min(max(min(float(fixed), span/4), floor), ceiling), 1)
    return round(min(max(span*float(opts.get('tolerance_ratio', .125)), floor), ceiling), 1)


@dataclass
class SinglePlan:
    """单平台解析结果：endpoints 为追击能站的范围，point 为站点，flower_point 为吃花位（不吃花时 None）。"""
    platform_id: int
    bounds: tuple
    endpoints: list
    point: SweepPoint | None
    anchor: bool
    tolerance_px: float
    auto_tolerance: bool
    chase: bool
    flower: dict | None
    point_source: str = 'manual'      # 站点来源：manual 手动 / spawn_center 刷新点中点 / legacy_auto 旧「中点 + 偏移」
    loop_seconds: float = 0.
    merged_steps: tuple = ()          # MergedStep：与选定平台合并计算范围的相邻小台阶
    range_auto: bool = False          # 工作范围是平台超长时自动取的（路线没给 x_range）
    flower_point: SweepPoint | None = None   # 吃花位；与站点分开（用户 11-04），旧定点路线与站点相同
    spawn_center_x: float | None = None      # 刷新点中点（挪开前的自动站点）
    spawn_clearance_px: float | None = None  # 站点离最近刷新点的距离
    stand_clear_px: float | None = None      # 自动站点：离站点这么远以内站着，离刷新点仍有 spawn_contact_px（回站点触发线也按它封顶）
    station_note: str = ''                   # 手动站点压在刷新点上等提示

    @property
    def platform_ids(self):
        """算作「在这个平台上」的平台：选定平台 + 合并的小台阶（掉到这里不算跌落）。"""
        return {self.platform_id, *(s.platform_id for s in self.merged_steps)}

    @property
    def chase_bounds(self):
        return self.endpoints[0].x, self.endpoints[-1].x

    @property
    def flower_tolerance_px(self):
        value = (self.flower or {}).get('tolerance_px')
        return float(value) if value is not None else self.tolerance_px

    def summary(self):
        return {'platform_id': self.platform_id, 'anchor': self.anchor,
                'x': None if self.point is None else round(self.point.x, 1),
                'bounds': [round(v, 1) for v in self.bounds], 'range_auto': self.range_auto,
                'tolerance_px': self.tolerance_px,
                'auto_tolerance': self.auto_tolerance, 'point_source': self.point_source,
                'spawn_center_x': None if self.spawn_center_x is None else round(self.spawn_center_x, 1),
                'spawn_clearance_px': None if self.spawn_clearance_px is None else round(self.spawn_clearance_px, 1),
                'station_note': self.station_note,
                'endpoints': [round(p.x, 1) for p in self.endpoints],
                'loop_seconds': round(self.loop_seconds, 3), 'chase_on_platform': self.chase,
                'merged_steps': [s.brief() for s in self.merged_steps],
                'flower_x': None if self.flower_point is None else round(self.flower_point.x, 1),
                'flower_tolerance_px': self.flower_tolerance_px if self.flower_point is not None else None,
                'flower': None if not self.flower else {k: v for k, v in self.flower.items() if k != 'x'}}


@dataclass(frozen=True)
class MergedStep:
    """与选定平台合并计算范围的相邻小台阶（MOB_CHASE §4.10）。"""
    side: str              # 'left' / 'right'：接在选定平台的哪一端
    platform_id: int
    x_min: float
    x_max: float
    drop_px: float         # 比选定平台低多少

    def brief(self):
        return {'side': self.side, 'platform_id': self.platform_id, 'x_range': [self.x_min, self.x_max],
                'drop_px': round(self.drop_px, 1)}


def jump_height(cfg):
    ph = cfg['physics']
    return float(ph['jump_vy0'])**2/(2*float(ph['gravity']))


def merged_steps(graph, platform_id, cfg, x_range=None):
    """选定平台左右两端单边直接相连、高差小于一次跳跃的相邻平台，长度并入选定平台算追怪范围（用户 11-08 规范）：
    1. 单边相连：端点只经过同一 x 上的竖直墙接到相邻平台端点（地形线 prev/next 首尾相接，中间没有空隙）；
    2. 高差（高低都算）不超过普通跳跃高度；比选定平台低时还要拓扑里有一跳回选定平台的边（被撞下去能跳回来）；
    3. 只看直接相连的一层；
    4. 相邻平台再长也只并入「站在选定平台端点技能够得着」的一段（端点外技能单侧范围），
       所以追怪边界、站点刷新点都不会超出选定平台能打到的地方，人也只站选定平台。
    x_range（工作范围）不影响合并（用户 11-08：工作范围没拉到端点也照样合并），参数保留兼容。
    11-03 原规则另要求相邻平台短于技能单侧范围、只合并更低的、x_range 要覆盖到该端，已取消。
    """
    platform = graph.platforms.get(platform_id)
    if platform is None:
        return []
    floors = {s.id: (s, p.id) for p in graph.platforms.values() for s in p.segments}
    walls = {w.id: w for w in graph.walls}
    reach, high = skill_half_width(cfg), jump_height(cfg)
    result = []
    for side in ('left', 'right'):
        left = side == 'left'
        seg = platform.segments[0] if left else platform.segments[-1]
        ex, ey = (seg.x1, seg.y1) if left else (seg.x2, seg.y2)
        link, seen = (seg.prev if left else seg.next), set()
        while link in walls and link not in seen:
            seen.add(link)
            wall = walls[link]
            if not wall.x1 == wall.x2 == ex:
                link = None
                break
            link = wall.prev if left else wall.next
        found = floors.get(link)
        if not seen or found is None or found[1] == platform_id:
            continue
        neighbour_seg, pid = found
        neighbour = graph.platforms[pid]
        joint_x, joint_y = ((neighbour_seg.x2, neighbour_seg.y2) if left else (neighbour_seg.x1, neighbour_seg.y1))
        edge = neighbour.segments[-1] if left else neighbour.segments[0]
        drop = joint_y-ey                      # 世界 y 向下为正：正数 = 相邻台阶更低，负数 = 更高
        back = any(e.source == pid and e.target == platform_id and e.action == 'jump' for e in graph.edges)
        if joint_x == ex and edge is neighbour_seg and 0 < abs(drop) <= high and (drop < 0 or back):
            # 只并入端点外技能够得着的一段：相邻平台太长时追怪边界也不超出选定平台
            lo, hi = float(neighbour.x_min), float(neighbour.x_max)
            lo, hi = (max(lo, float(ex)-reach), hi) if left else (lo, min(hi, float(ex)+reach))
            result.append(MergedStep(side, pid, lo, hi, float(drop)))
    return result


def merge_endpoints(endpoints, platform, steps, cfg):
    """合并一侧的端点 = 相邻台阶外缘 −（技能单侧范围 − 10），限制在选定平台边缘往里 edge_margin 内（人只站选定平台）。
    只外推、不内收；没合并的一侧不变。"""
    if not steps or not endpoints:
        return list(endpoints)
    inset = max(0., skill_half_width(cfg)-10.)
    margin = float(cfg['motion']['edge_margin'])
    left, right = endpoints[0].x, endpoints[-1].x
    for step in steps:
        if step.side == 'right':
            right = max(right, min(step.x_max-inset, platform.x_max-margin))
        else:
            left = min(left, max(step.x_min+inset, platform.x_min+margin))
    pid = endpoints[0].platform_id
    return [SweepPoint(pid, x) for x in sorted(set((left, right)))]


def flower_clamp(points, point_x, lead_s, walk_speed):
    """吃花开时，巡逻 / 追怪离定点最远 lead_s × 走速（用户 11-03：提前量内一定走得回去），长平台才会起作用。"""
    if point_x is None or not points:
        return list(points)
    span = float(lead_s)*float(walk_speed)
    lo, hi = point_x-span, point_x+span
    return [SweepPoint(p.platform_id, min(max(p.x, lo), hi)) for p in points]


def station_center(work, spawn_xs, steps=(), step_spawns=None):
    """站点自动位置（偏移 0 点）：工作范围内刷新点最左与最右的中点，合并的小台阶上的刷新点也算（用户 11-04）；
    不足两个刷新点时取范围中点；结果夹在工作范围内（人只站选定平台）。step_spawns 为 {平台: 刷新点 x}。"""
    lo, hi = float(work[0]), float(work[1])
    xs = [float(x) for x in spawn_xs if lo <= float(x) <= hi]
    for step in steps:
        xs += [float(x) for x in (step_spawns or {}).get(step.platform_id, ()) if step.x_min <= float(x) <= step.x_max]
    if len(xs) < 2:
        return (lo+hi)/2
    return min(max((min(xs)+max(xs))/2, lo), hi)


def spawn_clearance(x, spawn_xs):
    """x 离最近刷新点的横向距离；没有刷新点时为 None。"""
    xs = [abs(float(x)-float(s)) for s in spawn_xs]
    return min(xs) if xs else None


def clear_of_spawns(center, spawn_xs, lo, hi, clear_px):
    """站点不站在刷新点上（用户 11-18：打不死的怪刷在站点上，每一波都会把人撞飞一次）。

    center 离所有刷新点都 ≥ clear_px 就不动；否则在相邻刷新点之间（以及两端刷新点到工作范围边）的空当里，
    找离两边都 ≥ clear_px 的位置：中间的空当取正中（离两边最远），两端的空当取离 center 最近的可用点；
    选离 center 最近的。没有够宽的空当时不动。返回 (x, 是否挪动)。
    """
    lo, hi, clear_px = float(lo), float(hi), float(clear_px)
    xs = sorted(float(s) for s in spawn_xs if lo-clear_px < float(s) < hi+clear_px)
    if not xs or spawn_clearance(center, xs) >= clear_px:
        return center, False
    candidates = []
    if xs[0]-clear_px >= lo:
        candidates.append(min(max(center, lo), xs[0]-clear_px))
    if xs[-1]+clear_px <= hi:
        candidates.append(max(min(center, hi), xs[-1]+clear_px))
    for left, right in zip(xs, xs[1:]):
        a, b = max(left+clear_px, lo), min(right-clear_px, hi)
        if a <= b:
            candidates.append(min(max((left+right)/2, a), b))
    if not candidates:
        return center, False
    return min(candidates, key=lambda c: abs(c-center)), True


def working_range(platform, x_range, spawn_xs, cfg):
    """单平台工作范围 (lo, hi, 是否自动)：只守站点看得见的一段（MOB_CHASE §4.11，用户 11-04 定宽度上限 1240px）。

    路线给了 x_range 就用它（不得超过上限）；没给时平台不超过上限就是整个平台，超过时自动取以刷新点中点为中心、
    宽为上限的一段。
    """
    limit = float(cfg['patrol_route'].get('max_range_px', 1240.))
    lo, hi = float(platform.x_min), float(platform.x_max)
    if x_range is not None:
        lo, hi = max(lo, float(x_range[0])), min(hi, float(x_range[1]))
        if hi-lo > limit+1e-6:
            raise RouteError(f'工作范围宽 {hi-lo:g}px，超过上限 {limit:g}px（站点看不全）')
        return lo, hi, False
    if hi-lo <= limit:
        return lo, hi, False
    left = min(max(patrol_center(lo, hi, spawn_xs)-limit/2, lo), hi-limit)
    return left, left+limit, True


def single_plan(graph, platform_id, cfg, x_range=None, endpoints=None, *, anchor_on=True, anchor=None,
                chase=True, flower=None, spawn_xs=(), step_spawns=None):
    """单平台：始终守一个站点（MOB_CHASE §4.11，不再两端往返）；吃花位与站点分开（用户 11-04）。

    站点：anchor.x（手动）→ 旧「中点 + 偏移」→ station_center（含合并小台阶的刷新点，step_spawns 为
    {平台: 刷新点 x}，没给时只算选定平台）。吃花位只在勾吃花时有：
    flower.x，没有时（旧定点路线）就是站点。端点（追怪能站的范围）= 工作范围两端各向内收「技能单侧 − 10」，
    不叠加防击落内缩；endpoints / anchor_on 参数保留兼容，已不再使用。
    """
    from src.combat.flower import flower_settings
    platform = graph.platforms.get(platform_id)
    if platform is None:
        raise RouteError(f'P{platform_id} 不在当前拓扑中')
    lo, hi, range_auto = working_range(platform, x_range, spawn_xs, cfg)
    if hi-lo <= 2*cfg['motion']['walk_tolerance']:
        raise RouteError('平台范围不足以产生可确认的左右移动')
    work = (lo, hi)
    endpoints = single_platform_points(graph, platform_id, cfg, work, spawn_xs=spawn_xs,
                                       short_walk=True, avoid_rope=False)
    flower_on = bool(flower and flower.get('enabled'))
    opts = anchor_settings(cfg, anchor)
    anchor = anchor or {}
    steps = tuple(merged_steps(graph, platform_id, cfg, work))
    center = station_center(work, spawn_xs, steps, step_spawns)
    clear_px = float(opts.get('spawn_clear_px', 65.))
    contact_px = float(opts.get('spawn_contact_px', 48.))
    if anchor.get('x') is not None:
        x, source = anchor['x'], 'manual'
    elif anchor.get('offset_px'):
        # 旧「中点 + 偏移」：0 点与编辑器、自动站点同一口径
        x, source = min(max(center+float(anchor['offset_px']), lo), hi), 'legacy_auto'
    else:
        x, moved = clear_of_spawns(center, spawn_xs, lo, hi, clear_px) if clear_px > 0 else (center, False)
        source = 'spawn_avoid' if moved else 'spawn_center'
    clearance = spawn_clearance(x, spawn_xs)
    station_note = ''
    if clearance is not None and clear_px > 0 and clearance < clear_px:
        nearest = min(spawn_xs, key=lambda s: abs(float(s)-float(x)))
        station_note = (f'站点离刷新点 x={float(nearest):g} 只有 {clearance:.0f}px（建议至少 {clear_px:g}px）：'
                        '打不死的怪刷出来会把人撞飞')
    if not lo <= float(x) <= hi:
        raise RouteError(f'P{platform_id} 站点 x={float(x):g} 超出工作范围 {lo:g} → {hi:g}')
    point = SweepPoint(platform_id, float(x))
    flower_point = None
    if flower_on:
        fx = (flower or {}).get('x')
        fx = float(x) if fx is None else float(fx)       # 旧定点路线：吃花位就是定点
        if not lo <= fx <= hi:
            raise RouteError(f'P{platform_id} 吃花位 x={fx:g} 超出工作范围 {lo:g} → {hi:g}')
        flower_point = SweepPoint(platform_id, fx)
    tolerance = opts.get('tolerance_px')
    walk_tol = float(cfg['motion']['walk_tolerance'])
    ceiling = skill_half_width(cfg)-float(opts.get('keep_hit_px', 30.))
    for value in (tolerance, (flower or {}).get('tolerance_px') if flower_on else None):
        if value is not None and not walk_tol < float(value) <= max(ceiling, walk_tol+1):
            raise RouteError(f'站位容差须大于{walk_tol:g}px且不超过{ceiling:g}px（技能半宽-保留距离）：{float(value):g}')
    if tolerance is None:
        # 按平台本身长度（只扣防跌落边距与 x_range）自适应；防击落内缩只缩巡逻端点，不缩容差。
        _, full_lo, full_hi = walk_bounds(graph, platform_id, cfg, work)
        tolerance, auto = auto_tolerance(full_hi-full_lo, cfg), True
    else:
        tolerance, auto = float(tolerance), False
    # 站在「站点 ± 容差」里任何位置，离刷新点都要有 contact_px（怪物半宽 + 人物半宽），否则刷出来就贴着人
    stand_clear = None
    if clearance is not None and source in ('spawn_center', 'spawn_avoid') and contact_px > 0:
        stand_clear = max(clearance-contact_px, 2*walk_tol)
        if auto:
            tolerance = min(tolerance, stand_clear)
    elif clearance is not None and contact_px > 0 and clearance-tolerance < contact_px and not station_note:
        station_note = (f'站点 ± 容差 {tolerance:g}px 的范围离刷新点只剩 {max(clearance-tolerance, 0.):.0f}px'
                        f'（建议至少 {contact_px:g}px）')
    endpoints = merge_endpoints(endpoints, platform, steps, cfg)
    flower_opts = flower_settings(cfg, flower) if flower_on else None
    if flower_point is not None:
        endpoints = flower_clamp(endpoints, flower_point.x, flower_opts['lead_s'], cfg['physics']['walk_speed'])
    loop_s = 2*(endpoints[-1].x-endpoints[0].x)/cfg['physics']['walk_speed']
    return SinglePlan(platform_id, (lo, hi), list(endpoints), point, True, tolerance, auto,
                      bool(chase), flower_opts, source, loop_s, steps, range_auto, flower_point,
                      center, clearance, stand_clear, station_note)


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
    anchor: dict | None = None    # 单平台站点参数（x、容差）；None / 缺 x 时站点取刷新点中点
    chase_on_platform: bool | None = None   # 单平台追怪开关；None 按开（旧路线一律按开读入）
    flower: dict | None = None    # 吃花参数（MOB_CHASE §4.9）；x 为吃花位，旧定点路线没有 x 时用定点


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


def new_route(map_id, name, patrol_mode, topology_signature, platforms, anchor=None, chase_on_platform=None,
              flower=None):
    route = PatrolRoute(ROUTE_VERSION, str(map_id), name, patrol_mode, topology_signature,
                        tuple(platforms), datetime.now().astimezone().isoformat(timespec='seconds'),
                        None if anchor is None else dict(anchor), chase_on_platform,
                        None if flower is None else dict(flower))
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
    if route.patrol_mode == 'multi' and (route.chase_on_platform is not None or route.flower is not None):
        raise RouteError('追怪与吃花只用于单平台模式')
    if route.chase_on_platform is not None and not isinstance(route.chase_on_platform, bool):
        raise RouteError(f'chase_on_platform 必须是 true/false：{route.chase_on_platform!r}')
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
    if flower.get('enabled') and mode == 'single' and flower.get('x') is None:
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
                            None if flower is None else dict(flower) if isinstance(flower, dict) else flower)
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
                       step_spawns=guard.spawn_xs if guard else None)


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
