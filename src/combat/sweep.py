"""长平台蛇形扫荡路线：主环+低成本支线+定期塔楼补环；只生成M3行走/导航请求，边走边打由 loop 门控。"""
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


def _platform_points(spawns, pid, graph, cfg):
    # 出生坐标跨度不超过point_span_px的小平台只站一个点，否则两端横扫。
    a, b = _ends(spawns, pid, graph, cfg)
    if abs(b-a) <= cfg['sweep']['point_span_px']:
        mid = (a+b)/2
        return [SweepPoint(pid, min(rope_safe_positions([mid], graph.platforms[pid], graph, cfg),
                                    key=lambda c: abs(c-mid)))]
    return [SweepPoint(pid, a), SweepPoint(pid, b)]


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
    def __init__(self, points, graph, cfg, transition_s, static_spawns, tower=(), total_static_spawns=None):
        self.main, self.tower = list(points), list(tower)
        self.graph, self.cfg = graph, cfg
        self.transition_s, self.static_spawns = transition_s, static_spawns
        self.total_static_spawns = static_spawns if total_static_spawns is None else total_static_spawns
        self.phase = 'main'
        self.index = self.tower_index = 0
        self.laps = self.arrivals = self.tower_runs = self.skipped = 0
        self.last_point = None

    @property
    def points(self):
        return self.main

    @property
    def current(self):
        return self.tower[self.tower_index] if self.phase == 'tower' else self.main[self.index]

    def _plan(self, pid, x, point):
        return find_path(self.graph, pid, x, point.platform_id, self.cfg['physics']['walk_speed'], goal_x=point.x)

    def start(self, pose):
        """从当前位置预测成本最低的主环点接入，之后严格按蛇形顺序。"""
        pid, x = pose.get('platform'), pose.get('x')
        if pid not in self.graph.platforms or x is None:
            return
        costs = []
        for i, p in enumerate(self.main):
            plan = self._plan(pid, x, p)
            if plan is not None:
                costs.append((plan.total_time, i))
        if costs:
            self.index = min(costs)[1]

    def _next(self):
        if self.phase == 'tower':
            self.tower_index += 1
            if self.tower_index >= len(self.tower):
                # 塔楼结束从主环圈首重新开始，圈数统计保持完整。
                self.phase, self.tower_index, self.index = 'main', 0, 0
                self.tower_runs += 1
            return
        self.index = (self.index+1) % len(self.main)
        if self.index == 0:
            self.laps += 1
            every = self.cfg['sweep'].get('tower_every_laps', 0)
            if self.tower and every and self.laps % every == 0:
                self.phase, self.tower_index = 'tower', 0

    def advance(self):
        self.last_point = self.current
        self.arrivals += 1
        self._next()

    def skip(self):
        """塔楼点反复不可达时跳过，保留主环；主环失败仍由 loop 停止会话。"""
        self.skipped += 1
        self._next()

    def next_action(self, pose):
        """到点即推进；同平台直接行走，跨平台先把长助跑拆成可施法的行走。"""
        pid, x = pose.get('platform'), pose.get('x')
        if pid not in self.graph.platforms or x is None:
            return None, 'no_platform'
        sweep, speed = self.cfg['sweep'], self.cfg['physics']['walk_speed']
        point = self.current
        if pid == point.platform_id and abs(x-point.x) <= self.cfg['motion']['walk_tolerance']:
            self.advance()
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
        return {'points': [{'platform_id': p.platform_id, 'x': p.x} for p in self.main],
                'tower': [{'platform_id': p.platform_id, 'x': p.x} for p in self.tower],
                'phase': self.phase, 'index': self.index, 'tower_index': self.tower_index,
                'laps': self.laps, 'arrivals': self.arrivals, 'tower_runs': self.tower_runs,
                'skipped': self.skipped, 'transition_s': self.transition_s,
                'static_spawns': self.static_spawns, 'total_static_spawns': self.total_static_spawns}


def _cost(graph, cfg, a, b):
    # 规划器边成本低估执行开销（第十一轮实测跳边约3.1s、下跳/走出约1.0s），按动作类型补偿。
    plan = find_path(graph, a.platform_id, a.x, b.platform_id, cfg['physics']['walk_speed'], goal_x=b.x)
    if plan is None:
        return math.inf
    overhead = cfg['sweep'].get('edge_overhead_s', {})
    return plan.total_time+sum(overhead.get(s.edge.action, overhead.get('default', 0.)) for s in plan.steps)


def _insert_spurs(ring, others, spawns, graph, cfg):
    """把单位出生点额外成本低的平台插入主环；其余留给塔楼补环。"""
    counts = Counter(s.platform_id for s in spawns)
    ring, remaining = list(ring), list(others)
    while True:
        best = None
        for pid in remaining:
            pts = _platform_points(spawns, pid, graph, cfg)
            for order in (pts, pts[::-1]):
                inner = sum(_cost(graph, cfg, a, b) for a, b in zip(order, order[1:]))
                for i, a in enumerate(ring):
                    b = ring[(i+1) % len(ring)]
                    extra = (_cost(graph, cfg, a, order[0])+inner+_cost(graph, cfg, order[-1], b)
                             -_cost(graph, cfg, a, b))
                    per = extra/counts[pid]
                    if best is None or per < best[0]:
                        best = (per, pid, i, order)
        if best is None or not math.isfinite(best[0]) or best[0] > cfg['sweep']['spur_max_s_per_spawn']:
            return ring, remaining
        _, pid, i, order = best
        ring[i+1:i+1] = order
        remaining.remove(pid)


def _tower_order(start, end, others, spawns, graph, cfg):
    # 从主环圈尾按预测成本最近邻串联剩余出生平台，再剔除单位出生点额外成本过高的平台。
    pending = {pid: _platform_points(spawns, pid, graph, cfg) for pid in others}
    blocks, here = [], start
    while pending:
        choices = []
        for pid, pts in pending.items():
            for seq in (pts, pts[::-1]):
                choices.append((_cost(graph, cfg, here, seq[0]), pid, seq))
        cost, pid, seq = min(choices, key=lambda c: (c[0], c[1]))
        if not math.isfinite(cost):
            break
        blocks.append((pid, seq))
        here = seq[-1]
        del pending[pid]
    counts = Counter(s.platform_id for s in spawns)
    limit = cfg['sweep'].get('tower_max_s_per_spawn', math.inf)
    while blocks:
        worst = None
        for i, (pid, seq) in enumerate(blocks):
            prev = blocks[i-1][1][-1] if i else start
            nxt = blocks[i+1][1][0] if i+1 < len(blocks) else end
            inner = sum(_cost(graph, cfg, a, b) for a, b in zip(seq, seq[1:]))
            extra = _cost(graph, cfg, prev, seq[0])+inner+_cost(graph, cfg, seq[-1], nxt)-_cost(graph, cfg, prev, nxt)
            per = extra/counts[pid]
            if worst is None or per > worst[0]:
                worst = (per, i)
        if worst[0] <= limit:
            break
        del blocks[worst[1]]
    return [p for _, seq in blocks for p in seq]


def build_sweep_route(spawns, graph, cfg):
    """选出生点最多的两条平台枚举横扫方向，插入低成本支线，剩余出生平台组成塔楼补环。"""
    counts = Counter(s.platform_id for s in spawns)
    ranked = [pid for pid, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    top = ranked[:2]
    if not top:
        raise RuntimeError('地图没有可扫荡的出生平台')
    if len(top) == 1:
        a0, a1 = _ends(spawns, top[0], graph, cfg)
        ring, transition = [SweepPoint(top[0], a0), SweepPoint(top[0], a1)], 0.
    else:
        a, b = top
        ea, eb = _ends(spawns, a, graph, cfg), _ends(spawns, b, graph, cfg)
        best = None
        for ia in (0, 1):
            for ib in (0, 1):
                pts = [SweepPoint(a, ea[ia]), SweepPoint(a, ea[1-ia]), SweepPoint(b, eb[ib]), SweepPoint(b, eb[1-ib])]
                total = _cost(graph, cfg, pts[1], pts[2])+_cost(graph, cfg, pts[3], pts[0])
                if best is None or total < best[0]:
                    best = (total, pts)
        if not math.isfinite(best[0]):
            raise RuntimeError('两条扫荡平台之间没有可行路径')
        transition, ring = round(best[0], 3), best[1]
    others = ranked[2:]
    if cfg['sweep'].get('spur_max_s_per_spawn', 0) > 0:
        ring, others = _insert_spurs(ring, others, spawns, graph, cfg)
    tower = _tower_order(ring[-1], ring[0], others, spawns, graph, cfg) if cfg['sweep'].get('tower_every_laps', 0) else []
    main_pids = {p.platform_id for p in ring}
    all_pids = main_pids | {p.platform_id for p in tower}
    return SweepRoute(ring, graph, cfg, transition, _static_spawns(spawns, main_pids, graph, cfg), tower,
                      _static_spawns(spawns, all_pids, graph, cfg))
