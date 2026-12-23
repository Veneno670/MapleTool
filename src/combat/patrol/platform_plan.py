"""单平台规划（M5_FIXED_PATROL_SPEC §4.1、MOB_CHASE §4）：点选命中、单平台端点、站点、吃花位、合并台阶；
以及路线相关共用的 RouteError（从 route.py 拆出，11-27）。

纯算法，不依赖 Qt 或桥接；拓扑只读。
"""
from dataclasses import dataclass
import math

from src.common.skills import selected_skill
from src.combat.approach import rope_safe_positions
from src.combat.sweep.route import SweepPoint


class RouteError(ValueError):
    """路线无效：原因写在消息中，界面和启动接口直接展示。"""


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
    safe_chase_bounds: tuple | None = None   # 按悬崖/封闭墙区分后的实际可追击区间（未设置时回退 chase_bounds）
    hazards: dict | None = None              # 平台左右端性质：{'left': ..., 'right': ...}（cliff / wall / merged / free_drop）

    @property
    def platform_ids(self):
        """算作「在这个平台上」的平台：选定平台 + 合并的小台阶（掉到这里不算跌落）。"""
        return {self.platform_id, *(s.platform_id for s in self.merged_steps)}

    @property
    def chase_bounds(self):
        return self.endpoints[0].x, self.endpoints[-1].x

    @property
    def effective_chase_bounds(self):
        return self.safe_chase_bounds if self.safe_chase_bounds is not None else self.chase_bounds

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
                'safe_chase_bounds': [round(v, 1) for v in self.effective_chase_bounds],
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


def station_spawns_for_platform(platform_id, work, spawn_xs, steps=(), step_spawns=None,
                                *, spawn_levels=None, highest_level_only=True):
    """选定单平台站点计算所用的刷新点 (主台避让用 x 列表, 站点中点用 x 列表)。

    highest_level_only 开启且提供了各平台怪物等级表（pid -> [(x, level)]）时，
    主台工作范围与合并小台阶合在一起只保留等级最高的怪物刷新点；任一怪物缺少等级时安全回退为全部刷新点。
    """
    lo, hi = float(work[0]), float(work[1])
    if highest_level_only and spawn_levels:
        main_entries = list(spawn_levels.get(platform_id, ()))
        in_work = [(float(x), lvl) for x, lvl in main_entries if lo <= float(x) <= hi]
        combined = list(in_work)
        for step in steps:
            combined += [(float(x), lvl) for x, lvl in spawn_levels.get(step.platform_id, ())
                         if step.x_min <= float(x) <= step.x_max]
        if combined and all(lvl is not None for _, lvl in combined):
            top = max(lvl for _, lvl in combined)
            center_xs = [x for x, lvl in combined if lvl == top]
            avoid_main = [float(x) for x, lvl in main_entries if lvl == top]
            return avoid_main, center_xs
        if main_entries and all(lvl is not None for _, lvl in main_entries):
            top = max(lvl for _, lvl in main_entries)
            avoid_main = [float(x) for x, lvl in main_entries if lvl == top]
            return avoid_main, [x for x in avoid_main if lo <= x <= hi]
    main_xs = [float(x) for x in spawn_xs]
    center_xs = [x for x in main_xs if lo <= x <= hi]
    for step in steps:
        center_xs += [float(x) for x in (step_spawns or {}).get(step.platform_id, ())
                      if step.x_min <= float(x) <= step.x_max]
    return main_xs, center_xs


def station_center(work, spawn_xs, steps=(), step_spawns=None,
                   *, platform_id=None, spawn_levels=None, highest_level_only=True):
    """站点自动位置（偏移 0 点）：工作范围内（最高等级）刷新点最左与最右的中点，合并的小台阶上的刷新点也算；
    不足两个刷新点时取范围中点；结果夹在工作范围内（人只站选定平台）。step_spawns 为 {平台: 刷新点 x}。"""
    lo, hi = float(work[0]), float(work[1])
    if platform_id is not None and spawn_levels:
        _, xs = station_spawns_for_platform(platform_id, work, spawn_xs, steps, step_spawns,
                                            spawn_levels=spawn_levels, highest_level_only=highest_level_only)
    else:
        xs = [float(x) for x in spawn_xs if lo <= float(x) <= hi]
        for step in steps:
            xs += [float(x) for x in (step_spawns or {}).get(step.platform_id, ())
                   if step.x_min <= float(x) <= step.x_max]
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


def platform_side_hazards(graph, platform_id, cfg, steps=()):
    """判断平台左右两端的边界性质：'merged'（合并小台阶）/ 'wall'（封闭墙）/ 'free_drop'（秒回跌落）/ 'cliff'（高成本悬崖）。"""
    from src.combat.patrol.edge_guard import _return_seconds, settings as guard_settings
    merged = {s.side for s in steps}
    route_pids = {platform_id, *(s.platform_id for s in steps)}
    free_s = guard_settings(cfg)['free_return_s']
    result = {}
    for side in ('left', 'right'):
        if side in merged:
            result[side] = 'merged'
            continue
        offs = [e for e in graph.out_edges(platform_id) if e.action == 'walk_off' and e.direction == side]
        if not offs:
            result[side] = 'wall'
            continue
        back = min(_return_seconds(graph, cfg, e, route_pids) for e in offs)
        result[side] = 'free_drop' if back <= free_s else 'cliff'
    return result


def station_safe_bounds(platform, work, hazards, cfg, opts):
    """步骤 1：计算自动默认站点的防跌落安全区 [safe_lo, safe_hi]。
    高成本悬崖侧保留 station_cliff_margin_px（默认 130px），封闭墙/秒回侧保留 edge_margin，合并台阶侧不额外收缩。
    """
    lo, hi = float(work[0]), float(work[1])
    wall_margin = float(opts.get('station_wall_margin_px', cfg['motion']['edge_margin']))
    cliff_margin = float(opts.get('station_cliff_margin_px', 130.0))
    l_kind, r_kind = hazards['left'], hazards['right']
    left_in = 0.0 if l_kind == 'merged' else (cliff_margin if l_kind == 'cliff' else wall_margin)
    right_in = 0.0 if r_kind == 'merged' else (cliff_margin if r_kind == 'cliff' else wall_margin)
    safe_lo = max(lo, float(platform.x_min) + left_in)
    safe_hi = min(hi, float(platform.x_max) - right_in)
    if safe_lo > safe_hi:
        # 窄平台兜底：先退回基础边距，还不够则取工作区正中
        base_lo = max(lo, float(platform.x_min) + wall_margin)
        base_hi = min(hi, float(platform.x_max) - wall_margin)
        if base_lo <= base_hi:
            safe_lo, safe_hi = base_lo, base_hi
        else:
            mid = (lo + hi) / 2.0
            safe_lo = safe_hi = mid
    return safe_lo, safe_hi


def single_spawn_station(s0, platform, safe_lo, safe_hi, hazards, avoid_xs, all_spawns, cfg, opts, eff_clear):
    """步骤 2：平台仅有一个最高等级刷新点 s0 时的防跌落黄金选位。
    在 s0 ± offset 中优先选择：位于防跌落安全区内、打得到 s0、避开 s0/蒸汽喷口、
    远离高成本悬崖并兼顾覆盖更多本台其他刷新点的一侧。
    """
    s0 = float(s0)
    offset = max(float(eff_clear), float(opts.get('single_spawn_offset_px', 80.0)))
    reach = skill_half_width(cfg)
    keep_hit = float(opts.get('keep_hit_px', 30.0))
    max_hit_dist = max(offset, reach - keep_hit)
    cliff_margin = float(opts.get('station_cliff_margin_px', 130.0))
    cliff_comfort = cliff_margin + 50.0
    high_cliffs = []
    if hazards['left'] == 'cliff':
        high_cliffs.append(float(platform.x_min))
    if hazards['right'] == 'cliff':
        high_cliffs.append(float(platform.x_max))

    raw = [s0 - offset, s0 + offset]
    if s0 - offset < safe_lo:
        raw.append(safe_lo)
    if s0 + offset > safe_hi:
        raw.append(safe_hi)
    candidates = []
    for c in raw:
        if safe_lo - 1e-6 <= c <= safe_hi + 1e-6:
            c = min(max(c, safe_lo), safe_hi)
            candidates.append(c)
            if eff_clear > 0 and avoid_xs:
                nudged, moved = clear_of_spawns(c, avoid_xs, safe_lo, safe_hi, eff_clear)
                if moved:
                    candidates.append(nudged)
    if not candidates:
        candidates.append(min(max(s0, safe_lo), safe_hi))
    # 去重
    unique = []
    for c in candidates:
        if not any(abs(c - u) < 1e-4 for u in unique):
            unique.append(c)

    hit_span = max(0.0, reach - 10.0)

    def _score(c):
        hits_s0 = 1 if abs(c - s0) <= max_hit_dist + 1e-6 else 0
        clr = spawn_clearance(c, avoid_xs)
        clear_ok = 1 if (clr is None or eff_clear <= 0 or clr >= eff_clear - 1e-6) else 0
        cliff_dist = (min(abs(c - e) for e in high_cliffs) if high_cliffs
                      else min(c - float(platform.x_min), float(platform.x_max) - c))
        cliff_ok = 1 if (not high_cliffs or cliff_dist >= cliff_comfort - 1e-6) else 0
        covered = sum(1 for sx in all_spawns if abs(float(sx) - c) <= hit_span + 1e-6)
        tie_dist = -round(abs(c - s0), 3) if clear_ok else round(clr if clr is not None else abs(c - s0), 3)
        return (hits_s0, clear_ok, cliff_ok, covered, round(cliff_dist, 3), tie_dist)

    best = max(unique, key=_score)
    moved = abs(best - s0) > 1e-6
    return best, ('spawn_avoid' if moved else 'spawn_center')


def _safe_chase_bounds(platform, work, endpoints, hazards, cfg, opts, flower_point=None, flower_opts=None):
    """按左右端是否悬崖/封闭墙计算实际追怪边界：悬崖侧保留 chase_cliff_margin_px，墙端按 edge_margin，不缩窄原 endpoints。"""
    lo, hi = float(work[0]), float(work[1])
    ep_lo, ep_hi = float(endpoints[0].x), float(endpoints[-1].x)
    wall_margin = float(cfg['motion']['edge_margin'])
    cliff_margin = float(opts.get('chase_cliff_margin_px', 110.0))
    l_kind, r_kind = hazards['left'], hazards['right']
    if l_kind == 'merged':
        c_lo = ep_lo
    else:
        l_in = cliff_margin if l_kind == 'cliff' else wall_margin
        c_lo = min(ep_lo, max(lo, float(platform.x_min) + l_in))
    if r_kind == 'merged':
        c_hi = ep_hi
    else:
        r_in = cliff_margin if r_kind == 'cliff' else wall_margin
        c_hi = max(ep_hi, min(hi, float(platform.x_max) - r_in))
    if flower_point is not None and flower_opts is not None and lo <= flower_point.x <= hi:
        span = float(flower_opts['lead_s']) * float(cfg['physics']['walk_speed'])
        f_lo, f_hi = flower_point.x - span, flower_point.x + span
        c_lo = min(max(c_lo, f_lo), f_hi)
        c_hi = min(max(c_hi, f_lo), f_hi)
    if c_lo > c_hi:
        return ep_lo, ep_hi
    return round(c_lo, 1), round(c_hi, 1)


def single_plan(graph, platform_id, cfg, x_range=None, endpoints=None, *, anchor_on=True, anchor=None,
                chase=True, flower=None, spawn_xs=(), step_spawns=None, steam_xs=(), spawn_levels=None,
                merge_steps=True):
    """单平台：始终守一个站点（MOB_CHASE §4.11，不再两端往返）；吃花位与站点分开（用户 11-04）。

    站点：anchor.x（手动）→ 旧「中点 + 偏移」→ 防跌落默认站点三步法（安全区 + 单高怪黄金安全侧 / 多高怪中点避刷）。
    吃花位只在勾吃花时有：flower.x，没有时（旧定点路线）就是站点。端点（追怪能站的范围）= 工作范围两端各向内收
    「技能单侧 − 10」，不叠加防击落内缩；safe_chase_bounds 按悬崖/墙端放宽追击范围以深覆盖边角远程怪。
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
    steps = tuple(merged_steps(graph, platform_id, cfg, work)) if merge_steps else ()
    hazards = platform_side_hazards(graph, platform_id, cfg, steps)
    safe_lo, safe_hi = station_safe_bounds(platform, work, hazards, cfg, opts)
    highest_only = bool(opts.get('station_highest_level_only', True))
    station_spawns, center_spawns = station_spawns_for_platform(
        platform_id, work, spawn_xs, steps, step_spawns,
        spawn_levels=spawn_levels, highest_level_only=highest_only)
    if len(center_spawns) >= 2:
        center = min(max((min(center_spawns)+max(center_spawns))/2, lo), hi)
    elif len(center_spawns) == 1:
        center = min(max(float(center_spawns[0]), lo), hi)
    else:
        center = (lo+hi)/2
    clear_px = float(opts.get('spawn_clear_px', 65.))
    steam_clear_px = float(cfg.get('sweep', {}).get('steam_clear_px', 45.))
    avoid_xs = list(station_spawns) + list(steam_xs or ())
    contact_px = float(opts.get('spawn_contact_px', 48.))
    if anchor.get('x') is not None:
        x, source = anchor['x'], 'manual'
    elif anchor.get('offset_px'):
        # 旧「中点 + 偏移」：0 点与编辑器、自动站点同一口径
        legacy_base = (lo+hi)/2 if len(center_spawns) < 2 else center
        x, source = min(max(legacy_base+float(anchor['offset_px']), lo), hi), 'legacy_auto'
    else:
        eff_clear = max(clear_px, steam_clear_px if steam_xs else 0.)
        if len(center_spawns) == 1 and (safe_hi - safe_lo) >= max(eff_clear, 1.0):
            all_plat_spawns = [float(sx) for sx in spawn_xs if lo <= float(sx) <= hi]
            for st in steps:
                all_plat_spawns += [float(sx) for sx in (step_spawns or {}).get(st.platform_id, ())
                                    if st.x_min <= float(sx) <= st.x_max]
            x, source = single_spawn_station(
                center_spawns[0], platform, safe_lo, safe_hi, hazards,
                avoid_xs, all_plat_spawns, cfg, opts, eff_clear,
            )
        else:
            base_center = (lo + hi) / 2.0 if len(center_spawns) < 2 else center
            clamped = min(max(base_center, safe_lo), safe_hi)
            x, moved = clear_of_spawns(clamped, avoid_xs, safe_lo, safe_hi, eff_clear) if eff_clear > 0 else (clamped, False)
            source = 'spawn_avoid' if (moved or abs(x - base_center) > 1e-6) else 'spawn_center'
    clearance = spawn_clearance(x, station_spawns)
    steam_clearance = spawn_clearance(x, steam_xs) if steam_xs else None
    station_note = ''
    if steam_clearance is not None and steam_clear_px > 0 and steam_clearance < steam_clear_px:
        nearest_st = min(steam_xs, key=lambda s: abs(float(s)-float(x)))
        station_note = f'站点离蒸汽喷口 x={float(nearest_st):g} 只有 {steam_clearance:.0f}px，容易被喷飞打断施法'
    elif clearance is not None and clear_px > 0 and clearance < clear_px:
        nearest = min(station_spawns, key=lambda s: abs(float(s)-float(x)))
        station_note = (f'站点离刷新点 x={float(nearest):g} 只有 {clearance:.0f}px（建议至少 {clear_px:g}px）：'
                        '打不死的怪刷出来会把人撞飞')
    if not lo <= float(x) <= hi:
        raise RouteError(f'P{platform_id} 站点 x={float(x):g} 超出工作范围 {lo:g} → {hi:g}')
    point = SweepPoint(platform_id, float(x))
    flower_point = None
    if flower_on:
        fx = (flower or {}).get('x')
        fx = float(x) if fx is None else float(fx)       # 旧定点路线：吃花位就是定点
        # 超宽平台（>1240px）工作范围裁剪后，牧师可能站在平台左右边缘旁的岩浆里：只要吃花位在整条平台可站边界内即合法
        margin = float(cfg['motion']['edge_margin'])
        plat_lo, plat_hi = float(platform.x_min) + margin, float(platform.x_max) - margin
        if not plat_lo <= fx <= plat_hi:
            raise RouteError(f'P{platform_id} 吃花位 x={fx:g} 超出平台安全范围 {plat_lo:g} → {plat_hi:g}')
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
    if flower_point is not None and lo <= flower_point.x <= hi:
        endpoints = flower_clamp(endpoints, flower_point.x, flower_opts['lead_s'], cfg['physics']['walk_speed'])
    safe_chase = _safe_chase_bounds(platform, work, endpoints, hazards, cfg, opts, flower_point, flower_opts)
    loop_s = 2*(endpoints[-1].x-endpoints[0].x)/cfg['physics']['walk_speed']
    return SinglePlan(platform_id, (lo, hi), list(endpoints), point, True, tolerance, auto,
                      bool(chase), flower_opts, source, loop_s, steps, range_auto, flower_point,
                      center, clearance, stand_clear, station_note, safe_chase, dict(hazards))
