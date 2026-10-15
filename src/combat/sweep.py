"""长平台蛇形扫荡路线：主环+低成本支线+定期塔楼补环；只生成M3行走/导航请求，边走边打由 loop 门控。"""
from src.common.skills import selected_skill
from collections import Counter
from dataclasses import dataclass, field
import math

from src.combat.approach import rope_safe_positions
from src.combat.models import CombatAction
from src.combat.targeting import coverage_at
from src.topology.planner import find_path, landing_x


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
    if abs(b-a) <= cfg['sweep'].get('point_span_px', 160.):
        mid = (a+b)/2
        return [SweepPoint(pid, min(rope_safe_positions([mid], graph.platforms[pid], graph, cfg),
                                    key=lambda c: abs(c-mid)))]
    return [SweepPoint(pid, a), SweepPoint(pid, b)]


def _static_spawn_ids(spawns, pids, graph, cfg):
    # 只统计扫荡平台安全地面上技能框可打的出生坐标；不是实际清空。
    skill = dict(selected_skill(cfg), mob_count=len(spawns) or 1)
    from src.combat.sweep_skills import facing_skill
    boxes = [facing_skill(skill, d) for d in ('left', 'right')]
    inset = cfg['combat']['attack_range_margin_px']
    hit = set()
    for pid in pids:
        platform = graph.platforms[pid]
        x = platform.x_min+cfg['motion']['edge_margin']
        while x <= platform.x_max-cfg['motion']['edge_margin']:
            y = platform.surface_y_at(x)
            if y is not None:
                for s in spawns:
                    if s.id not in hit and any(coverage_at([{'world_bbox': (s.x-31, s.cy-51, 62, 51)}],
                                                          x, y, box, inset) for box in boxes):
                        hit.add(s.id)
            x += cfg['sites']['sample_step_px']
    return hit


def _static_spawns(spawns, pids, graph, cfg):
    return len(_static_spawn_ids(spawns, pids, graph, cfg))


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
        self.plan = None
        self.costs = None
        self.navigation_penalties = {}
        self._main_progress = 0
        # 用户指定路线没有补环：每个主环点都到达过一次就记一圈，与从哪个点接入、
        # 中途掉落回归改到哪个点无关；自动规划路线仍以回到圈首为圈界（补环插在圈首前）。
        self.lap_by_coverage = False
        self._lap_reached = set()

    @property
    def points(self):
        return self.main

    @property
    def current(self):
        return self.tower[self.tower_index] if self.phase == 'tower' else self.main[self.index]

    def _plan(self, pid, x, point):
        penalties = self.navigation_penalties if self.cfg['sweep'].get('replan_with_penalties', True) else {}
        return find_path(self.graph, pid, x, point.platform_id, self.cfg['physics']['walk_speed'],
                         goal_x=point.x, penalty=lambda edge: penalties.get(edge.id, 0.))

    def _selected_path_seconds(self, steps, x, goal_x):
        """只累加所选路径的真实耗时先验；避让惩罚不等于执行秒数。"""
        seconds = float(self.costs.prior['leg']) if self.costs else 0.
        for step in steps:
            seconds += (self.costs.predict_hop(step.edge.action, abs(step.walk_to_x-x), step.edge.id)
                        if self.costs else step.est_time)
            x = landing_x(step.edge, step.walk_to_x)
        seconds += (self.costs.predict_hop(None, abs(goal_x-x)) if self.costs
                    else abs(goal_x-x)/self.cfg['physics']['walk_speed'])
        return seconds

    def start(self, pose):
        """从当前位置预测成本最低的主环点接入，之后严格按蛇形顺序。"""
        pid, x = pose.get('platform'), pose.get('x')
        if pid not in self.graph.platforms or x is None:
            return
        costs = []
        for i, p in enumerate(self.main):
            plan = self._plan(pid, x, p)
            if plan is not None:
                estimate = (self.costs.predict_leg(pid, x, p.platform_id, p.x)
                            if self.costs else plan.total_time)
                costs.append((estimate, i))
        if costs:
            self.index = min(costs)[1]
            self._main_progress = 0  # 覆盖计圈不清零：接入/回归前已到达的点仍算本圈

    def _next(self):
        if self.phase == 'tower':
            self.tower_index += 1
            if self.tower_index >= len(self.tower):
                # 塔楼结束从主环圈首重新开始，圈数统计保持完整。
                self.phase, self.tower_index, self.index = 'main', 0, 0
                self.tower_runs += 1
            return
        self.index = (self.index+1) % len(self.main)
        self._main_progress += 1
        if self.lap_by_coverage:
            if len(self._lap_reached) >= len(self.main):
                self._lap_reached.clear()
                self.laps += 1
        elif self.index == 0 and self._main_progress >= len(self.main):
            self._main_progress = 0
            self.laps += 1
            every = self.cfg['sweep'].get('tower_every_laps', 0)
            if (self.tower and every and self.laps % every == 0
                    and self.cfg['sweep'].get('tower_trigger', 'laps') == 'laps'):
                self.phase, self.tower_index = 'tower', 0

    def advance(self):
        self.last_point = self.current
        self.arrivals += 1
        if self.phase == 'main':
            self._lap_reached.add(self.index)
        self._next()

    def skip(self):
        """塔楼点反复不可达时跳过，保留主环；主环失败仍由 loop 停止会话。"""
        self.skipped += 1
        self._next()

    @property
    def flow(self):
        return bool(self.cfg['sweep'].get('flow_route', False))

    def _match_px(self):
        return float(self.cfg['sweep'].get('surface_match_px', 0.)) if self.flow else 0.

    def _joint_px(self):
        return self._match_px() if self.cfg['sweep'].get('continuous_joints', False) else 0.

    def _on_surface(self, pid, point):
        from src.combat.sweep_motion import same_surface
        return same_surface(self.graph, pid, point.platform_id, point.x, self._match_px())

    def _reached(self, pid, x, point):
        if pid == point.platform_id and abs(x-point.x) <= self.cfg['motion']['walk_tolerance']:
            return True
        # 落点/停步与路线点差几十px时不再回头补走；技能框半宽远大于该余量。
        return (self.flow and abs(x-point.x) <= self.cfg['sweep'].get('arrive_slack_px', 0.)
                and self._on_surface(pid, point))

    def _peek(self):
        """当前点之后的下一点；圈边界是否补环由loop决定，不预判。"""
        if self.phase == 'tower':
            return self.tower[self.tower_index+1] if self.tower_index+1 < len(self.tower) else None
        return self.main[self.index+1] if self.index+1 < len(self.main) else None

    def _chaining(self):
        return (self.flow and self.cfg['sweep'].get('chain_descents', False)
                and self.cfg['sweep'].get('continuous_descents', False))

    def _descent_chain(self, pid, x, goal):
        """从当前位置朝goal按规划逐边展开同方向连续下降/接缝边，返回[(边, 落点x)]。"""
        from src.combat.sweep_motion import is_continuous_edge
        chain, plat, here = [], pid, x
        while plat != goal.platform_id and len(chain) < 12:
            plan = self._plan(plat, here, goal)
            if plan is None or not plan.steps:
                break
            edge = plan.steps[0].edge
            if (not is_continuous_edge(self.graph, edge, self._joint_px())
                    or (chain and edge.direction != chain[0][0].direction)):
                break
            here = sum(edge.landing)/2
            chain.append((edge, here))
            plat = edge.target
        return chain

    def _chain_then_x(self, chain, point):
        """末台上的路线点位于落点前方（同向）时返回其x，落地后不松键继续走到该点。"""
        edge, land = chain[-1]
        if not self._on_surface(edge.target, point):
            return None
        sign = 1 if edge.direction == 'right' else -1
        return point.x if sign*(point.x-land) > self.cfg['motion']['walk_tolerance'] else None

    def _chain_sweeps(self, chain, point, following=None):
        """下降链途经各台的地面区间内是否包含point：中间台从落点走到下一出边，末台走到following。"""
        sign = 1 if chain[0][0].direction == 'right' else -1
        for j, (edge, land) in enumerate(chain):
            if not self._on_surface(edge.target, point):
                continue
            if j+1 < len(chain):
                nxt = chain[j+1][0]
                platform = self.graph.platforms[nxt.source]
                end = platform.x_max if sign > 0 else platform.x_min
            elif following is not None and self._on_surface(edge.target, following):
                end = following.x
            else:
                continue
            slack = self.cfg['sweep'].get('arrive_slack_px', 0.)
            if sign*(point.x-land) >= -slack and sign*(end-point.x) >= 0 and sign*(end-land) > 0:
                return True
        return False

    def _passes(self, pid, x, point):
        """去下一点的第一段地面移动本来就会经过当前点时，不在该点停下（途经即覆盖）。"""
        following = self._peek()
        if not self.flow or following is None:
            return False
        if self._chaining() and not self._on_surface(pid, point):
            chain = self._descent_chain(pid, x, following)
            return bool(chain) and self._chain_sweeps(chain, point, following)
        if not self._on_surface(pid, point):
            return False
        if self._on_surface(pid, following):
            end = following.x
        else:
            plan = self._plan(pid, x, following)
            if plan is None or not plan.steps:
                return False
            end = plan.steps[0].walk_to_x
            staged = self._staging_x(plan.steps[0].edge, x, following)
            if isinstance(staged, (int, float)):
                end = staged
        return (point.x-x)*(end-point.x) >= 0 and abs(end-x) > abs(point.x-x)

    def _staging_x(self, edge, x, goal=None):
        """M3动作前用连续行走直接走进其起跳/抓绳位置，免去M3走位的刹车点按；
        None表示已就位或该动作不适合预置（窄窗口、退化区间仍走原预走规则）。"""
        motion, graph = self.cfg['motion'], self.graph
        src = graph.platforms[edge.source]
        tol = motion['walk_tolerance']
        target = None
        if edge.action == 'jump':
            a, b = edge.takeoff[0]-4, edge.takeoff[1]+4   # 与M3对位相同的放宽与端点约束
            if edge.direction == 'right':
                b = min(b, src.x_max-motion['takeoff_edge_px'])
            else:
                a = max(a, src.x_min+motion['takeoff_edge_px'])
            if b-a < motion['min_tolerance']:
                return 'legacy'
            if a <= x <= b:
                return None
            m = min((b-a)/2, tol+2)
            target = min(max(x, a+m), b-m)
        elif edge.action == 'down_jump':
            lo, hi = edge.takeoff[0]+5, edge.takeoff[1]-5
            if hi-lo < 2*motion['min_tolerance']:
                return 'legacy'
            # 下跳竖直落下：目的点就在目标台时，起跳点取最接近目的点处，避免落地后回走。
            desired = goal.x if goal is not None and goal.platform_id == edge.target else x
            target = min(max(desired, lo+tol), hi-tol)
            tops = [r.x for r in graph.ropes if (sy := src.surface_y_at(r.x)) is not None and abs(r.y1-sy) <= 20]
            gap = motion['rope_clear_px']+4
            if any(abs(target-t) <= gap for t in tops):
                cands = [c for t in tops for c in (t-gap-4, t+gap+4)
                         if lo <= c <= hi and all(abs(c-u) > gap for u in tops)]
                if not cands:
                    return 'legacy'
                target = min(cands, key=lambda c: abs(c-desired))
            if abs(target-x) <= motion['min_tolerance'] and lo <= x <= hi:
                return None
        elif edge.action == 'walk_off':
            exit_x = edge.takeoff[1] if edge.direction == 'right' else edge.takeoff[0]
            target = exit_x-(15 if edge.direction == 'right' else -15)
        elif edge.action == 'climb_up':
            rope = next((r for r in graph.ropes if r.id == edge.rope_id), None)
            if rope is None:
                return 'legacy'
            side = -1 if x < rope.x else 1
            lo, hi = src.x_min+motion['edge_margin'], src.x_max-motion['edge_margin']
            target = min(max(rope.x+side*motion['rope_approach'], lo), hi)
            if (target-rope.x)*side <= 0 or abs(target-rope.x) < motion['rope_min_approach']:
                return 'legacy'
            if abs(target-x) <= 12:
                return None
        else:
            return 'legacy'
        return None if abs(target-x) <= tol else target

    def next_action(self, pose):
        """到点即推进；同平台直接行走，跨平台先把长助跑拆成可施法的行走。"""
        pid, x = pose.get('platform'), pose.get('x')
        if pid not in self.graph.platforms or x is None:
            return None, 'no_platform'
        sweep, speed = self.cfg['sweep'], self.cfg['physics']['walk_speed']
        point = self.current
        if self._reached(pid, x, point):
            if len(self.main) == 1 and self.phase == 'main':
                return None, 'holding'
            self.advance()
            return None, 'arrived'
        if self._passes(pid, x, point):
            self.advance()
            return None, 'passed'
        if pid == point.platform_id or (self.flow and self._on_surface(pid, point)):
            return CombatAction('walk', pid, point.x, timeout_s=abs(point.x-x)/speed*2.+5.), 'walk'
        plan = self._plan(pid, x, point)
        if plan is None or not plan.steps:
            return None, 'no_path'
        navigation_point, estimate = point, plan.total_time
        selected_steps = plan.steps
        aligned = self.cfg['sweep'].get('replan_with_penalties', True) and bool(self.navigation_penalties)
        if sweep.get('continuous_descents', False):
            from src.combat.sweep_motion import is_continuous_edge
            edge = plan.steps[0].edge
            chain = self._descent_chain(pid, x, point) if self._chaining() else []
            if chain and chain[0][0].id == edge.id and (len(chain) > 1 or self._chain_then_x(chain, point) is not None):
                # 同方向连续下台阶：一次动作全程按住方向键；末台路线点在前方时继续走到该点。
                then_x = self._chain_then_x(chain, point)
                final, land = chain[-1]
                walk_px, here = 0., x
                for step, landing in chain:
                    exit_x = (self.graph.platforms[step.source].x_max if step.direction == 'right'
                              else self.graph.platforms[step.source].x_min)
                    walk_px += abs(exit_x-here)
                    here = landing
                walk_px += abs((then_x if then_x is not None else land)-here)
                estimate = walk_px/speed+sum(step.cost for step, _ in chain)
                timeout = max(sweep['nav_timeout_min_s'],
                              sweep['nav_timeout_k']*estimate+sweep['nav_timeout_margin_s'])
                return CombatAction('navigate', final.target, then_x if then_x is not None else land,
                                    timeout_s=timeout, edge_id=edge.id,
                                    edge_ids=tuple(step.id for step, _ in chain), then_x=then_x), 'navigate'
            if is_continuous_edge(self.graph, edge, self._joint_px()):
                estimate = (self.costs.predict_leg(pid, x, edge.target, sum(edge.landing)/2)
                            if self.costs else plan.steps[0].est_time)
                if aligned:
                    estimate = self._selected_path_seconds(plan.steps[:1], x, sum(edge.landing)/2)
                timeout = max(sweep['nav_timeout_min_s'],
                              sweep['nav_timeout_k']*estimate+sweep['nav_timeout_margin_s'])
                return CombatAction('navigate', edge.target, sum(edge.landing)/2,
                                    timeout_s=timeout, edge_id=edge.id), 'navigate'
            if any(is_continuous_edge(self.graph, step.edge, self._joint_px()) for step in plan.steps[1:]):
                # 后续还有下降边：先执行当前换台，交回实际Pose再派发连续下降。
                navigation_point = SweepPoint(edge.target, sum(edge.landing)/2)
                estimate = plan.steps[0].est_time
                selected_steps = plan.steps[:1]
        if self.flow and len(selected_steps) > 1:
            # 逐跳交回实际Pose：中间平台上的长步行改为可施法的连贯行走，而不是M3导航内部走位。
            first = selected_steps[0]
            navigation_point = SweepPoint(first.edge.target, landing_x(first.edge, first.walk_to_x))
            estimate, selected_steps = first.est_time, selected_steps[:1]
        takeoff = plan.steps[0].walk_to_x
        staging = 'legacy'
        if self.flow:
            # Navigator按平台规划且不带goal_x；预置位置须对应它将执行的同一条边。
            penalties = self.navigation_penalties if sweep.get('replan_with_penalties', True) else {}
            nav = find_path(self.graph, pid, x, navigation_point.platform_id, speed,
                            penalty=lambda e: penalties.get(e.id, 0.))
            if nav is not None and nav.steps:
                staging = self._staging_x(nav.steps[0].edge, x, navigation_point)
        if staging not in ('legacy', None):
            return CombatAction('walk', pid, staging, timeout_s=abs(staging-x)/speed*2.+5.), 'prewalk'
        if staging == 'legacy' and abs(takeoff-x) > sweep['prewalk_min_px']:
            # 预走停在起跳点前，保留M3助跑距离；navigate内部移动期间不施法。
            stop = takeoff-math.copysign(sweep['prewalk_stop_px'], takeoff-x)
            return CombatAction('walk', pid, stop, timeout_s=abs(stop-x)/speed*2.+5.), 'prewalk'
        estimate = (self.costs.predict_leg(pid, x, navigation_point.platform_id, navigation_point.x)
                    if self.costs else estimate)
        if aligned:
            estimate = self._selected_path_seconds(selected_steps, x, navigation_point.x)
        timeout = max(sweep['nav_timeout_min_s'], sweep['nav_timeout_k']*estimate+sweep['nav_timeout_margin_s'])
        return CombatAction('navigate', navigation_point.platform_id, navigation_point.x, timeout_s=timeout), 'navigate'

    def status(self):
        return {'points': [{'platform_id': p.platform_id, 'x': p.x} for p in self.main],
                'tower': [{'platform_id': p.platform_id, 'x': p.x} for p in self.tower],
                'phase': self.phase, 'index': self.index, 'tower_index': self.tower_index,
                'laps': self.laps, 'arrivals': self.arrivals, 'tower_runs': self.tower_runs,
                'skipped': self.skipped, 'transition_s': self.transition_s,
                'static_spawns': self.static_spawns, 'total_static_spawns': self.total_static_spawns,
                'unreachable_groups': self.plan.unreachable_groups if self.plan else [],
                'dropped': self.plan.dropped if self.plan else [],
                'T_main': self.plan.T_main if self.plan else None,
                'T_tower': self.plan.T_tower if self.plan else None,
                'e_main': self.plan.e_main if self.plan else None,
                'e_total': self.plan.e_total if self.plan else None,
                'e_reachable': self.plan.e_reachable if self.plan else None,
                'e_max': self.plan.e_max if self.plan else None,
                'e_max_retained': self.plan.e_max_retained if self.plan else None,
                'static_coverage_met': self.plan.static_coverage_met if self.plan else None,
                'effective_coverage_met': self.plan.effective_coverage_met if self.plan else None,
                'covered_spawn_ids': self.plan.covered_spawn_ids if self.plan else [],
                'required_spawn_ids': self.plan.required_spawn_ids if self.plan else [],
                'uncovered_spawn_ids': self.plan.uncovered_spawn_ids if self.plan else [],
                'excluded_spawns': self.plan.excluded_spawns if self.plan else [],
                'main_coverage_met': self.plan.main_coverage_met if self.plan else None,
                'main_rate': self.plan.main_rate if self.plan else None,
                'backbone_calibrated': self.plan.backbone_calibrated if self.plan else False,
                'signature': self.plan.signature if self.plan else '',
                'hazards': self.plan.hazards[:10] if self.plan else [],
                'hazard_unavoidable': self.plan.hazard_unavoidable if self.plan else [],
                'jump_segments': self.plan.jump_segments if self.plan else []}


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


def _build_legacy_route(spawns, graph, cfg):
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


@dataclass
class SweepPlan:
    main: list
    tower: list
    w_main: int
    w_total: int
    T_main: float
    T_tower: float
    unreachable_groups: list
    dropped: list
    signature: str = ''
    hazards: list = field(default_factory=list)
    hazard_unavoidable: list = field(default_factory=list)
    jump_segments: list = field(default_factory=list)
    effective_main: float = 0.
    effective_total: float = 0.
    effective_reachable: float = 0.
    main_coverage_met: bool = True
    main_rate: float = 0.
    backbone_calibrated: bool = False
    e_max_retained: float = 0.
    static_coverage_met: bool = False
    effective_coverage_met: bool = False
    covered_spawn_ids: list = field(default_factory=list)
    required_spawn_ids: list = field(default_factory=list)
    uncovered_spawn_ids: list = field(default_factory=list)
    excluded_spawns: list = field(default_factory=list)

    @property
    def e_main(self):
        return self.effective_main

    @property
    def e_total(self):
        return self.effective_total

    @property
    def e_reachable(self):
        return self.effective_reachable

    @property
    def e_max(self):
        return self.effective_reachable


def effective_coverage(spawns, units, graph, cfg, *, bidirectional=True):
    """按扫荡区间可打的游走区比例计算收益；跨单元同一出生点只取最大比例。"""
    skill = selected_skill(cfg)
    from src.common.skills import attack_bounds
    inset = cfg['combat']['attack_range_margin_px']
    result = {s.id: 0. for s in spawns}
    for points in units:
        if not points:
            continue
        platform = graph.platforms[points[0].platform_id]
        lo, hi = min(p.x for p in points), max(p.x for p in points)
        count = max(1, math.ceil((hi-lo)/cfg['sites']['sample_step_px']))
        xs = [lo+(hi-lo)*i/count for i in range(count+1)]
        from src.combat.sweep_skills import facing_skill
        directions = ('left', 'right') if bidirectional or len(points) == 1 else (
            'right' if points[-1].x > points[0].x else 'left',)
        boxes = [facing_skill(skill, d) for d in directions]
        bounds = [attack_bounds(b, inset=inset) for b in boxes]
        for spawn in spawns:
            target = graph.platforms[spawn.platform_id]
            zone = getattr(spawn, 'zone', (spawn.x, spawn.x))
            zlo, zhi = max(target.x_min, min(zone)), min(target.x_max, max(zone))
            if zhi < zlo:
                continue
            intervals = []
            for left, top, right, bottom in bounds:
                vertical = any(y is not None and spawn.cy-51 < y+bottom and spawn.cy > y+top
                               for y in (platform.surface_y_at(x) for x in xs))
                a, b = max(zlo, lo+left), min(zhi, hi+right)
                if vertical and a <= b:
                    intervals.append((a, b))
            merged = []
            for a, b in sorted(intervals):
                if merged and a <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], b))
                else:
                    merged.append((a, b))
            value = (sum(b-a for a, b in merged)/(zhi-zlo) if zhi > zlo else float(bool(merged)))
            result[spawn.id] = max(result[spawn.id], min(1., value))
    return result


def saturated_rate(effective, seconds, tau, kill_seconds):
    """每出生点每刷新周期最多一只；使用极限值消除零圈时无限收益。"""
    if seconds <= 0:
        return effective/tau
    kills = effective*(-math.expm1(-seconds/tau))
    return kills/(seconds+kills*kill_seconds)


def point_units(points):
    """主环可能在单元两端之间插入其它单元，收益仍按每平台的完整单元去重。"""
    units = {}
    for point in points:
        units.setdefault(point.platform_id, []).append(point)
    return list(units.values())


def refresh_plan_metrics(plan, spawns, graph, cfg, cost=None):
    """风险避让后重新计算预测圈时与去重收益，避免状态保留旧端点的覆盖值。"""
    predict = _cost_function(graph, cfg, cost)
    plan.T_main = max(cfg['sweep'].get('min_loop_s', 5.), sum(predict(a,b)
        for a,b in zip(plan.main, plan.main[1:]+plan.main[:1])))
    plan.T_tower = sum(predict(a,b) for a,b in zip(
        [plan.main[-1]]+plan.tower, plan.tower+[plan.main[0]])) if plan.tower else 0.
    main = effective_coverage(spawns, point_units(plan.main), graph, cfg)
    tower = effective_coverage(spawns, point_units(plan.tower), graph, cfg, bidirectional=False)
    plan.effective_main = sum(main.values())
    plan.effective_total = sum(max(main[s.id], tower[s.id]) for s in spawns)
    plan.main_coverage_met = plan.effective_main+1e-9 >= cfg['sweep'].get('main_min_coverage', .5)*plan.effective_reachable
    plan.main_rate = saturated_rate(plan.effective_main, plan.T_main, cfg['spawn']['respawn_tau_s'],
                                    cfg['sweep'].get('kill_cost_s', 1.))
    _coverage_audit(plan, spawns, graph, cfg)


def _coverage_audit(plan, spawns, graph, cfg):
    """静态出生坐标完整性与有效游走区收益分开审计；剔除逐出生点列出。"""
    pids = sorted({s.platform_id for s in spawns if s.platform_id in graph.platforms})
    groups, _ = _spawn_groups(graph, pids)
    work = set(next(g for g in groups if plan.main[0].platform_id in g))
    retained = {p.platform_id for p in plan.main+plan.tower}
    dropped = work-retained
    units = [_platform_points(spawns, p, graph, cfg) for p in sorted(work & retained)]
    plan.e_max_retained = sum(effective_coverage(spawns, units, graph, cfg).values())
    covered = _static_spawn_ids(spawns, retained, graph, cfg)
    plan.covered_spawn_ids = sorted(covered)
    plan.excluded_spawns = [dict(spawn_id=s.id, platform_id=s.platform_id,
        reason='unreachable' if s.platform_id not in work else 'dropped', covered=s.id in covered)
        for s in spawns if s.platform_id not in work or s.platform_id in dropped]
    # 冗余单元被剔除不等于出生点丢失，仍可打的出生点继续参与静态完整性要求。
    plan.required_spawn_ids = sorted(s.id for s in spawns if s.platform_id in work
                                     and (s.platform_id not in dropped or s.id in covered))
    plan.uncovered_spawn_ids = sorted(set(plan.required_spawn_ids)-covered)
    plan.static_coverage_met = not plan.uncovered_spawn_ids
    plan.effective_coverage_met = plan.e_total+1e-9 >= .95*plan.e_max_retained
    for entry in plan.dropped:
        entry['spawn_ids'] = [s.id for s in spawns if s.platform_id == entry['platform_id']]
    for entry in plan.unreachable_groups:
        entry['spawn_ids'] = [s.id for s in spawns if s.platform_id in entry['platforms']]


def plan_signature(*args, **kwargs):
    """缓存签名独立存放，避免规划模块依赖磁盘读写。"""
    from src.combat.sweep_cache import plan_signature as signature
    return signature(*args, **kwargs)


def _cost_function(graph, cfg, cost):
    cache = {}
    def predict(a, b):
        key = (a, b)
        if key not in cache:
            value = (cost.predict_leg(a.platform_id, a.x, b.platform_id, b.x)
                     if hasattr(cost, 'predict_leg') else cost(a, b) if cost else _cost(graph, cfg, a, b))
            cache[key] = float(value) if value is not None else math.inf
        return cache[key]
    return predict


def _spawn_groups(graph, pids):
    # 遍历全部平台，允许出生平台经无出生点的平台互相连通；迭代遍历不受递归深度限制。
    adjacency = {pid: [] for pid in graph.platforms}
    for edge in graph.edges:
        adjacency[edge.source].append(edge.target)
    reachable = {}
    for pid in pids:
        seen, pending = set(), [pid]
        while pending:
            here = pending.pop()
            if here in seen:
                continue
            seen.add(here)
            pending.extend(adjacency.get(here, ()))
        reachable[pid] = seen
    remaining, groups = set(pids), []
    while remaining:
        first = min(remaining)
        group = sorted(p for p in remaining if p in reachable[first] and first in reachable[p])
        groups.append(group)
        remaining.difference_update(group)
    return groups, reachable


def build_sweep_plan(spawns, graph, cfg, cost=None):
    """按强连通分组和边际收益生成主环；无法往返的平台仅报告，不终止会话。"""
    predict = _cost_function(graph, cfg, cost)
    def chain(points):
        return sum(predict(a, b) for a, b in zip(points, points[1:]))
    skill = selected_skill(cfg)
    # 每个单元至少需要一次施法服务，避免单点内部成本为零时产生无限密度。
    service = max(float(cfg['sweep'].get('min_loop_s', 5.)), 1e-9)
    def closed(points):
        return max(chain(points+[points[0]]), service)
    if cfg['sweep'].get('backbone', 'legacy') == 'legacy':
        route = _build_legacy_route(spawns, graph, cfg)
        plan = SweepPlan(route.main, route.tower, route.static_spawns, route.total_static_spawns,
                         closed(route.main), chain([route.main[-1]]+route.tower+[route.main[0]]) if route.tower else 0., [], [])
        # 对照模式保留旧点序，但报告仍使用同一游走区公式，不能输出零分母。
        pids = sorted({s.platform_id for s in spawns if s.platform_id in graph.platforms})
        groups, _ = _spawn_groups(graph, pids)
        work = next(g for g in groups if route.main[0].platform_id in g)
        units = [_platform_points(spawns, pid, graph, cfg) for pid in work]
        plan.effective_reachable = sum(effective_coverage(spawns, units, graph, cfg).values())
        refresh_plan_metrics(plan, spawns, graph, cfg, cost)
        return plan
    counts = Counter(s.platform_id for s in spawns if s.platform_id in graph.platforms)
    if not counts:
        raise RuntimeError('no_reachable_spawn_group')
    units = {pid: _platform_points(spawns, pid, graph, cfg) for pid in sorted(counts)}
    fractions = {pid: effective_coverage(spawns, [seq], graph, cfg) for pid, seq in units.items()}
    weights = {pid: sum(values.values()) for pid, values in fractions.items()}
    def benefit(pids):
        return sum(max((fractions[p][s.id] for p in pids), default=0.) for s in spawns)
    groups, reachable = _spawn_groups(graph, units)
    work = min(groups, key=lambda group: (-benefit(group), group))
    unreachable = []
    for group in groups:
        if group == work:
            continue
        missing = [{'from': a, 'to': b} for a in work for b in group if b not in reachable[a]]
        missing += [{'from': b, 'to': a} for a in work for b in group if a not in reachable[b]]
        unreachable.append({'platforms': group, 'spawn_count': sum(counts[p] for p in group),
                            'missing_directions': missing})
    first = min(work, key=lambda p: (-weights[p], closed(units[p]), p))
    tau = float(cfg['spawn']['respawn_tau_s'])
    floor = float(cfg['sweep'].get('main_min_coverage', .5))
    kill_seconds = float(cfg['sweep'].get('kill_cost_s', 1.))
    if not math.isfinite(tau) or tau <= 0 or not 0 <= floor <= 1 or kill_seconds < 0:
        raise ValueError('扫荡刷新时间、覆盖下限或施法耗时无效')
    reachable_benefit = benefit(work)
    ring, selected, pending = list(units[first]), [first], set(work)-{first}
    while pending:
        current_benefit = benefit(selected)
        rate = saturated_rate(current_benefit, closed(ring), tau, kill_seconds)
        best = None
        below_floor = current_benefit+1e-9 < floor*reachable_benefit
        for pid in sorted(pending):
            added_benefit = benefit(selected+[pid])-current_benefit
            if added_benefit <= 1e-9:
                continue
            for seq in (units[pid], units[pid][::-1]):
                for i, previous in enumerate(ring):
                    following = ring[(i+1) % len(ring)]
                    # 两端单元必须保留一次真实横扫，不能把最后一条横扫弧拆成跨平台导航。
                    if (previous.platform_id == following.platform_id and len(units[previous.platform_id]) == 2
                            and sum(a.platform_id == b.platform_id == previous.platform_id
                                    for a,b in zip(ring, ring[1:]+ring[:1])) <= 1):
                        continue
                    extra = predict(previous, seq[0])+chain(seq)+predict(seq[-1], following)-predict(previous, following)
                    candidate_time = max(chain(ring+[ring[0]])+extra, service)
                    new_rate = saturated_rate(current_benefit+added_benefit, candidate_time, tau, kill_seconds)
                    score = added_benefit/max(extra, 1e-9) if below_floor else new_rate
                    if math.isfinite(extra) and (best is None or score > best[0]):
                        best = (score, pid, i, seq)
        if best is None or (not below_floor and best[0] <= rate*(1+cfg['sweep'].get('main_insert_gain', .01))+1e-12):
            break
        _, pid, i, seq = best
        ring[i+1:i+1] = seq
        selected.append(pid)
        pending.remove(pid)
    main = ring
    towers, here = [], main[-1]
    while pending:
        _, pid, seq = min(( (predict(here, seq[0]), pid, seq) for pid in sorted(pending)
                          for seq in (units[pid], units[pid][::-1]) ), key=lambda item: (item[0], item[1]))
        towers.append((pid, seq))
        here = seq[-1]
        pending.remove(pid)
    dropped = []
    while towers:
        candidates = []
        all_pids = selected+[p for p, _ in towers]
        total_benefit = benefit(all_pids)
        for i, (pid, seq) in enumerate(towers):
            prev = towers[i-1][1][-1] if i else main[-1]
            nxt = towers[i+1][1][0] if i+1 < len(towers) else main[0]
            extra = predict(prev, seq[0])+chain(seq)+predict(seq[-1], nxt)-predict(prev, nxt)
            marginal = total_benefit-benefit([p for p in all_pids if p != pid])
            candidates.append((extra/marginal if marginal > 1e-9 else math.inf, i, pid))
        per, i, pid = max(candidates)
        if math.isfinite(per) and per <= cfg['sweep'].get('tower_max_s_per_spawn', math.inf):
            break
        dropped.append({'platform_id': pid, 'spawn_count': counts[pid],
                        's_per_spawn': per if math.isfinite(per) else None,
                        'effective_loss': total_benefit-benefit([p for p in all_pids if p != pid])})
        del towers[i]
    tower = [p for _, seq in towers for p in seq]
    main_pids, tower_pids = {p.platform_id for p in main}, {p.platform_id for p in tower}
    plan = SweepPlan(main, tower, _static_spawns(spawns, main_pids, graph, cfg),
                     _static_spawns(spawns, main_pids | tower_pids, graph, cfg), closed(main),
                     chain([main[-1]]+tower+[main[0]]) if tower else 0., unreachable, dropped)
    plan.effective_main = benefit(main_pids)
    tower_fractions = effective_coverage(spawns, [seq for _, seq in towers], graph, cfg, bidirectional=False)
    main_fractions = effective_coverage(spawns, [units[p] for p in selected], graph, cfg)
    plan.effective_total = sum(max(main_fractions[s.id], tower_fractions[s.id]) for s in spawns)
    plan.effective_reachable = reachable_benefit
    plan.main_coverage_met = plan.effective_main+1e-9 >= floor*reachable_benefit
    plan.main_rate = saturated_rate(plan.effective_main, plan.T_main, tau, kill_seconds)
    plan.backbone_calibrated = bool(cfg['sweep'].get('backbone_calibrated', False))
    _coverage_audit(plan, spawns, graph, cfg)
    return plan


def build_sweep_route(spawns, graph, cfg, cost=None, plan=None):
    """旧配置保持对照路线；显式ratio或预生成计划使用通用规划结果。"""
    if plan is None and cfg['sweep'].get('backbone', 'legacy') == 'legacy':
        route = _build_legacy_route(spawns, graph, cfg)
        return route
    plan = plan or build_sweep_plan(spawns, graph, cfg, cost)
    predict = _cost_function(graph, cfg, cost)
    transition = sum(predict(a, b) for a, b in zip(plan.main, plan.main[1:]+plan.main[:1])
                     if a.platform_id != b.platform_id)
    route = SweepRoute(plan.main, graph, cfg, transition, plan.w_main, plan.tower, plan.w_total)
    route.plan = plan
    route.costs = cost if hasattr(cost, 'predict_leg') else None
    return route
