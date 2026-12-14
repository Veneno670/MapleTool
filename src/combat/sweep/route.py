"""长平台蛇形扫荡路线：主环+低成本支线+定期塔楼补环；只生成M3行走/导航请求，出手由 loop 门控（走着遇怪停步出手）。

这里是运行时按计划逐点派发的 SweepRoute；计划的生成与覆盖率评估在 plan.py。
"""
from dataclasses import dataclass
import math

from src.combat.models import CombatAction
from src.topology.planner import find_path, landing_x


@dataclass(frozen=True)
class SweepPoint:
    platform_id: int
    x: float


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
        from src.combat.sweep.motion import same_surface
        return same_surface(self.graph, pid, point.platform_id, point.x, self._match_px())

    def arrival_tolerance(self):
        tolerance = self.cfg['motion']['walk_tolerance']
        if getattr(self, 'precise_arrival', False) and len(self.main) >= 2:
            span = max(p.x for p in self.main)-min(p.x for p in self.main)
            tolerance = max(self.cfg['motion']['min_tolerance'], min(tolerance, span/4))
        return tolerance

    def _reached(self, pid, x, point):
        if pid == point.platform_id and abs(x-point.x) <= self.arrival_tolerance():
            return True
        # 落点/停步与路线点差几十px时不再回头补走；技能框半宽远大于该余量。
        return (self.flow and not getattr(self, 'precise_arrival', False) and abs(x-point.x) <= self.cfg['sweep'].get('arrive_slack_px', 0.)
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
        from src.combat.sweep.motion import is_continuous_edge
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
        if getattr(self, 'precise_arrival', False) or not self.flow or following is None:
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
        elif edge.action in ('climb_up', 'climb_jump'):
            rope = next((r for r in graph.ropes if r.id == edge.rope_id), None)
            if rope is None:
                return 'legacy'
            if abs(x - rope.x) <= 14:
                return None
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
            from src.combat.sweep.motion import is_continuous_edge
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


