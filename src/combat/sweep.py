"""长平台蛇形扫荡路线：只生成M3行走/导航请求，边走边打由 loop 门控。"""
from collections import Counter
from dataclasses import dataclass
import math

from src.combat.approach import rope_safe_positions
from src.combat.models import CombatAction
from src.combat.targeting import coverage_at
from src.topology.planner import find_path


@dataclass(frozen=True)
class SweepPoint:
    platform_id: int
    x: float


def _ends(spawns, pid, graph, cfg):
    # 端点取该平台出生坐标的最左/最右；长平台怪物全平台游走，扫荡端点不追到平台尽头。
    xs = [s.x for s in spawns if s.platform_id == pid]
    platform = graph.platforms[pid]
    lo, hi = platform.x_min+cfg['motion']['edge_margin'], platform.x_max-cfg['motion']['edge_margin']
    result = []
    for x in (min(xs), max(xs)):
        x = max(lo, min(hi, x)) if lo <= hi else (lo+hi)/2
        result.append(min(rope_safe_positions([x], platform, graph, cfg), key=lambda c: abs(c-x)))
    return result


def _static_spawns(spawns, pids, graph, cfg):
    # 只统计扫荡平台安全地面上技能框可打的出生坐标；不是实际清空。
    skill = dict(cfg['skills']['thunderbolt'], mob_count=len(spawns) or 1)
    inset = cfg['combat']['attack_range_margin_px']
    hit = set()
    for pid in pids:
        platform = graph.platforms[pid]
        x = platform.x_min+cfg['motion']['edge_margin']
        while x <= platform.x_max-cfg['motion']['edge_margin']:
            y = platform.surface_y_at(x)
            if y is not None:
                for s in spawns:
                    if s.id not in hit and coverage_at([{'world_bbox': (s.x-31, s.cy-51, 62, 51)}], x, y, skill, inset):
                        hit.add(s.id)
            x += cfg['sites']['sample_step_px']
    return len(hit)


class SweepRoute:
    def __init__(self, points, graph, cfg, transition_s, static_spawns):
        self.points, self.graph, self.cfg = list(points), graph, cfg
        self.transition_s, self.static_spawns = transition_s, static_spawns
        self.index = self.laps = 0
        self.arrivals = 0

    def _plan(self, pid, x, point):
        return find_path(self.graph, pid, x, point.platform_id, self.cfg['physics']['walk_speed'], goal_x=point.x)

    def start(self, pose):
        """从当前位置预测成本最低的路线点接入，之后严格按蛇形顺序。"""
        pid, x = pose.get('platform'), pose.get('x')
        if pid not in self.graph.platforms or x is None:
            return
        costs = []
        for i, p in enumerate(self.points):
            plan = self._plan(pid, x, p)
            if plan is not None:
                costs.append((plan.total_time, i))
        if costs:
            self.index = min(costs)[1]

    def advance(self):
        self.index = (self.index+1) % len(self.points)
        self.arrivals += 1
        if self.index == 0:
            self.laps += 1

    def next_action(self, pose):
        """到点即推进；同平台直接行走，跨平台先把长助跑拆成可施法的行走。"""
        pid, x = pose.get('platform'), pose.get('x')
        if pid not in self.graph.platforms or x is None:
            return None, 'no_platform'
        sweep, speed = self.cfg['sweep'], self.cfg['physics']['walk_speed']
        tolerance = self.cfg['motion']['walk_tolerance']
        point = self.points[self.index]
        if pid == point.platform_id and abs(x-point.x) <= tolerance:
            self.advance()
            point = self.points[self.index]
            return None, 'arrived'
        if pid == point.platform_id:
            return CombatAction('walk', pid, point.x, timeout_s=abs(point.x-x)/speed*2.+5.), 'walk'
        plan = self._plan(pid, x, point)
        if plan is None or not plan.steps:
            return None, 'no_path'
        takeoff = plan.steps[0].walk_to_x
        if abs(takeoff-x) > sweep['prewalk_min_px']:
            # 预走停在起跳点前，保留M3助跑距离；navigate内部移动期间不施法。
            stop = takeoff-math.copysign(sweep['prewalk_stop_px'], takeoff-x)
            return CombatAction('walk', pid, stop, timeout_s=abs(stop-x)/speed*2.+5.), 'prewalk'
        timeout = max(sweep['nav_timeout_min_s'], sweep['nav_timeout_k']*plan.total_time+sweep['nav_timeout_margin_s'])
        return CombatAction('navigate', point.platform_id, point.x, timeout_s=timeout), 'navigate'

    def status(self):
        return {'points': [{'platform_id': p.platform_id, 'x': p.x} for p in self.points],
                'index': self.index, 'laps': self.laps, 'arrivals': self.arrivals,
                'transition_s': self.transition_s, 'static_spawns': self.static_spawns}


def build_sweep_route(spawns, graph, cfg):
    """选出生点最多的两条平台，枚举横扫方向，取两次换台预测成本最低的蛇形环。"""
    counts = Counter(s.platform_id for s in spawns)
    top = [pid for pid, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:2]]
    if not top:
        raise RuntimeError('地图没有可扫荡的出生平台')
    speed = cfg['physics']['walk_speed']
    if len(top) == 1:
        a0, a1 = _ends(spawns, top[0], graph, cfg)
        points = [SweepPoint(top[0], a0), SweepPoint(top[0], a1)]
        return SweepRoute(points, graph, cfg, 0., _static_spawns(spawns, top, graph, cfg))

    def cost(p, x, q, y):
        plan = find_path(graph, p, x, q, speed, goal_x=y)
        return plan.total_time if plan else math.inf
    a, b = top
    ea, eb = _ends(spawns, a, graph, cfg), _ends(spawns, b, graph, cfg)
    best = None
    for ia in (0, 1):
        for ib in (0, 1):
            a0, a1, b0, b1 = ea[ia], ea[1-ia], eb[ib], eb[1-ib]
            total = cost(a, a1, b, b0)+cost(b, b1, a, a0)
            if best is None or total < best[0]:
                best = (total, [SweepPoint(a, a0), SweepPoint(a, a1), SweepPoint(b, b0), SweepPoint(b, b1)])
    if not math.isfinite(best[0]):
        raise RuntimeError('两条扫荡平台之间没有可行路径')
    return SweepRoute(best[1], graph, cfg, round(best[0], 3), _static_spawns(spawns, top, graph, cfg))
