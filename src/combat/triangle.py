"""三锚点主环与有界补巡；只规划和记录状态，不导航、不按键。"""
from src.common.skills import selected_skill
from dataclasses import dataclass, replace
from itertools import combinations
import math

from src.combat.scheduler import SiteScheduler
from src.combat.sites import _safe_anchor, _positions, WorkSite
from src.combat.targeting import coverage_at
from src.topology.planner import find_path, landing_x


@dataclass(frozen=True)
class RouteLeg:
    source: int
    target: int
    covered: frozenset[int]
    predicted_s: float
    edge_count: int


@dataclass(frozen=True)
class TriangleRoute:
    anchor_ids: tuple[int, int, int]
    covered: frozenset[int]
    predicted_move_s: float
    legs: tuple[RouteLeg, ...]
    required_count: int
    spawn_count: int = 0


def build_service_sites(spawns, base_sites, graph, cfg):
    """主环锚点ID不变；窄服务窗口覆盖不足时增加临时补巡候选。"""
    radius = float(cfg['three_anchor']['leash_px'])
    if not math.isfinite(radius) or radius <= 0:
        raise ValueError('three_anchor.leash_px须为有限正数')
    by_id = {s.id: s for s in spawns}
    boxes = [(s.id, {'world_bbox': [s.x-31., s.cy-51.4, 62., 51.4]}) for s in spawns]
    def hits_in(p, lo, hi):
        hits = set()
        for x in _positions(lo, hi, cfg['sites']['sample_step_px']):
            safe = _safe_anchor(x, p, graph, cfg)
            if safe is not None and abs(safe-x) < 1e-6:
                hits.update(i for i, box in boxes if coverage_at([box], x, p.surface_y_at(x),
                            selected_skill(cfg), cfg['combat']['attack_range_margin_px']))
        return frozenset(hits)
    def service(site):
        lo, hi = max(site.window[0], site.anchor_x-radius), min(site.window[1], site.anchor_x+radius)
        hits = hits_in(graph.platforms[site.platform_id], lo, hi)
        return replace(site, window=(lo, hi), hittable=hits,
                       hittable_platforms=frozenset(by_id[i].platform_id for i in hits))
    result = []
    for site in base_sites:
        result.append(service(site))
    left = set(by_id)-set().union(*(s.hittable for s in result))
    candidates = []
    for p in graph.platforms.values():
        lo, hi = p.x_min+cfg['motion']['edge_margin'], p.x_max-cfg['motion']['edge_margin']
        anchors = {_safe_anchor(x, p, graph, cfg) for x in _positions(lo, hi, cfg['sites']['sample_step_px']*2)}
        for anchor in sorted(x for x in anchors if x is not None):
            site = service(WorkSite(0, p.id, anchor, (max(lo, anchor-radius), min(hi, anchor+radius)), frozenset()))
            if site.hittable & left:
                candidates.append(site)
    while left:
        best = max(candidates, key=lambda s: len(s.hittable & left), default=None)
        if best is None or not best.hittable & left:
            break
        result.append(replace(best, id=len(result)))
        left -= best.hittable
    if left:
        raise ValueError(f'补巡候选无法服务出生点{sorted(left)}')
    return result


def _leg(a, b, spawns, graph, cfg, costs):
    pid, x = a.platform_id, a.anchor_x
    segments, seen, elapsed = [], set(), float(costs.prior['leg'])
    edge_count = 0
    while pid != b.platform_id:
        key = (pid, round(x, 6))
        if key in seen:
            return None
        seen.add(key)
        plan = find_path(graph, pid, x, b.platform_id, cfg['physics']['walk_speed'], goal_x=b.anchor_x)
        if not plan or not plan.steps:
            return None
        # 与Travel相同：M3局部navigate目标不使用最终anchor_x。
        next_pid = plan.steps[0].edge.target
        for _ in graph.platforms:
            local = find_path(graph, pid, x, next_pid, cfg['physics']['walk_speed'])
            if not local or not local.steps:
                return None
            step = local.steps[0]
            if step.edge.target == next_pid:
                break
            next_pid = step.edge.target
        else:
            return None
        segments.append((pid, x, step.walk_to_x))
        elapsed += costs.predict_hop(step.edge.action, abs(step.walk_to_x-x), step.edge.id)
        pid, x = step.edge.target, landing_x(step.edge, step.walk_to_x)
        edge_count += 1
    segments.append((pid, x, b.anchor_x))
    elapsed += costs.predict_hop(None, abs(b.anchor_x-x))
    hits = set()
    boxes = [(s.id, {'world_bbox': [s.x-31., s.cy-51.4, 62., 51.4]}) for s in spawns]
    step_px = float(cfg['sites']['sample_step_px'])
    for pid, x0, x1 in segments:
        p = graph.platforms[pid]
        lo = max(min(x0, x1), p.x_min+cfg['motion']['edge_margin'])
        hi = min(max(x0, x1), p.x_max-cfg['motion']['edge_margin'])
        if hi < lo:
            continue
        xs = [lo+i*step_px for i in range(int((hi-lo)//step_px)+1)]+[hi]
        for sx in xs:
            safe = _safe_anchor(sx, p, graph, cfg)
            if safe is None or abs(safe-sx) > 1e-6:
                continue
            hits.update(i for i, box in boxes if coverage_at(
                [box], sx, p.surface_y_at(sx), selected_skill(cfg),
                cfg['combat']['attack_range_margin_px']))
    return RouteLeg(a.id, b.id, frozenset(hits), elapsed, edge_count)


def build_triangle_route(spawns, sites, graph, cfg, costs):
    fraction = float(cfg['three_anchor']['min_coverage'])
    if not math.isfinite(fraction) or not 0 < fraction <= 1:
        raise ValueError('三锚点覆盖比例须在(0,1]内')
    if len(sites) < 3 or not spawns:
        raise ValueError('三锚点路线需要至少三个候选点及出生点')
    required = math.ceil(len(spawns)*fraction)
    legs = {(a.id, b.id): _leg(a, b, spawns, graph, cfg, costs)
            for a in sites for b in sites if a.id != b.id}
    candidates = []
    best_count = 0
    for a, b, c in combinations(sorted(sites, key=lambda s: s.id), 3):
        for ids in ((a.id, b.id, c.id), (a.id, c.id, b.id)):
            rows = tuple(legs[pair] for pair in zip(ids, ids[1:]+ids[:1]))
            if any(row is None for row in rows):
                continue
            covered = frozenset().union(*(row.covered for row in rows))
            best_count = max(best_count, len(covered))
            if len(covered) >= required:
                candidates.append(TriangleRoute(ids, covered, sum(r.predicted_s for r in rows), rows, required, len(spawns)))
    if not candidates:
        raise ValueError(f'三锚点候选路线最多覆盖{best_count}/{len(spawns)}，要求{required}；不增加第四点')
    return min(candidates, key=lambda r: (r.predicted_move_s, sum(l.edge_count for l in r.legs),
                                          -len(r.covered), r.anchor_ids))


class ThreeAnchorScheduler(SiteScheduler):
    def __init__(self, sites, cfg, route):
        super().__init__(sites, cfg)
        self.route = route
        self.settings = cfg['three_anchor']
        for key in ('anchor_dwell_s', 'supplement_dwell_s', 'max_supplement_s', 'probe_retry_s', 'leash_px'):
            value = float(self.settings[key])
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f'three_anchor.{key}须为有限正数')
        for key in ('max_supplement_stops', 'main_legs_between_supplements'):
            value = self.settings[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f'three_anchor.{key}须为正整数')
        self.index = None
        self.target = None
        self.phase = 'main_ring'
        self._arrived_at = None
        self._main_from = None
        self.main_legs = 0
        self._initial_supplement_allowed = True
        self._batch_started = None
        self._batch_stops = 0
        self._probe_ids = set()
        self._retry_until = {}
        self._last_probe = {}
        self._failed = False
        self.spawn_count = route.spawn_count
        self.selection_serial = 0
        self._resume_started = None
        self._ring_failed_since_resume = False

    def on_arrived(self, site_id, now):
        super().on_arrived(site_id, now)
        if site_id != self.target:
            return
        self._arrived_at = now
        if self.phase == 'main_ring' and self._resume_started is None:
            self._resume_started = now
        if self.phase == 'main_ring' and self._main_from is not None:
            if self.route.anchor_ids[(self._main_from+1) % 3] == site_id:
                self.main_legs += 1
            self._main_from = None

    def on_nav_failure(self, site_id, now):
        super().on_nav_failure(site_id, now)
        if site_id == self.target:
            self._failed = True
            if self.phase == 'main_ring':
                self._ring_failed_since_resume = True

    def _choose(self, sid, reason, now):
        self.selection_serial += 1
        self.target, self.phase = sid, reason
        self._arrived = self._arrived_at = None
        self._failed = False
        self.tour = [sid] if reason == 'supplement' else []
        self._event('ring_visit_selected', now, site_id=sid, phase=reason, selection_serial=self.selection_serial)
        return self._decision(sid, reason, now)

    def _entry(self, reachable):
        available = [i for i, sid in enumerate(self.route.anchor_ids) if sid in reachable]
        return min(available, key=lambda i: (reachable[self.route.anchor_ids[i]], i)) if available else None

    def _due(self, memory, costs, pose, reachable, now):
        deadline = self.cfg['sched']['max_uncleared_s']-self.cfg['sched']['debt_lead_s']
        due = set()
        for born in memory.spawn_states:
            age = memory.debt_age(born, now)
            estimates = [cost+self.settings['supplement_dwell_s'] for sid, cost in reachable.items()
                         if born in self.sites[sid].hittable]
            direct = min(estimates, default=math.inf)
            # 主环内也须补偿从当前入口到下一次完整可服务路段的耗时。
            main_eta = math.inf
            if self.index is not None and born in self.route.covered:
                first = self.route.anchor_ids[self.index]
                eta = reachable.get(first, math.inf)+self.settings['anchor_dwell_s']
                for offset in range(3):
                    leg = self.route.legs[(self.index+offset) % 3]
                    eta += leg.predicted_s+self.settings['anchor_dwell_s']
                    if born in leg.covered:
                        main_eta = eta
                        break
            service_eta = min(direct, main_eta)
            if not math.isfinite(service_eta):
                service_eta = 0.
            if age+service_eta >= deadline:
                due.add(born)
        self.owed = due
        return {i for i in due if now >= self._retry_until.get(i, -math.inf)}

    def _supplement(self, due, reachable, memory, costs, now):
        candidates = [(sid, self.sites[sid].hittable & due) for sid in reachable]
        candidates = [(sid, ids) for sid, ids in candidates if ids]
        remaining = self.settings['max_supplement_s']-(now-self._batch_started)
        def fits(sid):
            site = self.sites[sid]
            point = {'platform': site.platform_id, 'x': site.anchor_x}
            returns = [self._cost(costs, point, self.sites[anchor]) for anchor in self.route.anchor_ids
                       if anchor not in self.cooldown_until]
            return_s = min((value for value in returns if value is not None), default=math.inf)
            return reachable[sid]+self.settings['supplement_dwell_s']+return_s <= remaining
        candidates = [(sid, ids) for sid, ids in candidates if fits(sid)]
        if not candidates:
            return None
        sid, ids = min(candidates, key=lambda row: (
            min(self._last_probe.get(i, -math.inf) for i in row[1]),
            -max(memory.debt_age(i, now) for i in row[1]),
            reachable[row[0]]/len(row[1]), row[0]))
        self._probe_ids = set(ids)
        self._batch_stops += 1
        self._event('supplement_probe', now, site_id=sid, spawn_ids=sorted(ids))
        return self._choose(sid, 'supplement', now)

    def _finish_probe(self, now):
        for born in self._probe_ids:
            self._retry_until[born] = now+self.settings['probe_retry_s']
            self._last_probe[born] = now
        self._event('supplement_attempt_end', now, site_id=self.target,
                    spawn_ids=sorted(self._probe_ids), unresolved=sorted(self._probe_ids & self.owed),
                    reason='navigation_failure' if self._failed else 'local_clear_or_budget')
        self._probe_ids = set()

    def select_next(self, memory, costs, pose, current_site, now):
        self.spawn_count = len(memory.spawn_states)
        for sid, until in list(self.cooldown_until.items()):
            if now >= until:
                del self.cooldown_until[sid]
        reachable = {sid: self._cost(costs, pose, s) for sid, s in self.sites.items()
                     if sid not in self.cooldown_until}
        reachable = {sid: value for sid, value in reachable.items() if value is not None}
        if reachable or self.cooldown_until:
            self.unreachable_since = None
        elif self.unreachable_since is None:
            self.unreachable_since = now
        if self.unreachable_since is not None and now-self.unreachable_since >= self.cfg['sched']['failure_cooldown_s']:
            return self._decision(None, 'all_sites_unreachable', now)
        due = self._due(memory, costs, pose, reachable, now)
        self.expected_top = []
        if self.target is not None and not self._failed:
            arrived = current_site == self.target == self._arrived and self._arrived_at is not None
            # 本段途中不重选目的地；补巡时间预算在安全动作回收后处理。
            if not arrived:
                return self._decision(self.target, self.phase, now)
            limit = self.settings['supplement_dwell_s' if self.phase == 'supplement' else 'anchor_dwell_s']
            batch_expired = self.phase == 'supplement' and now-self._batch_started >= self.settings['max_supplement_s']
            if not batch_expired and not memory.site_clear(self.target, now) and now-self._arrived_at < limit:
                return self._decision(self.target, self.phase, now)
        if self.phase == 'supplement':
            self._finish_probe(now)
            due = {i for i in due if now >= self._retry_until.get(i, -math.inf)}
            if (not self._failed and self._batch_stops < self.settings['max_supplement_stops']
                    and now-self._batch_started < self.settings['max_supplement_s']):
                choice = self._supplement(due, reachable, memory, costs, now)
                if choice:
                    return choice
            self._event('supplement_batch_end', now, unresolved=sorted(self.owed))
            self.index = self._entry(reachable)
            self.main_legs = 0
            self._resume_started = None
            self._ring_failed_since_resume = False
            self._main_from = None
            self.target = None
            self.phase = 'main_ring'
        elif self.target is not None:
            if not self._failed:
                self._main_from = self.index
            else:
                self._main_from = None
            self.index = (self.index+1) % 3
            self.target = None
        if self.index is None:
            self.index = self._entry(reachable)
        normal_gate = self.main_legs >= self.settings['main_legs_between_supplements']
        initial_gate = self._initial_supplement_allowed
        cycle_s = self.route.predicted_move_s+3*self.settings['anchor_dwell_s']
        degraded = (any(sid not in reachable for sid in self.route.anchor_ids)
                    or self._ring_failed_since_resume)
        recovery_gate = (degraded and self._resume_started is not None
                         and now-self._resume_started >= cycle_s)
        if due and (normal_gate or recovery_gate or initial_gate):
            self._batch_started, self._batch_stops = now, 0
            choice = self._supplement(due, reachable, memory, costs, now)
            if choice:
                self._initial_supplement_allowed = False
                self._event('supplement_batch_start', now, unresolved=sorted(self.owed),
                            main_cycle_complete=normal_gate, main_legs_done=self.main_legs,
                            initial_entry=initial_gate)
                return choice
        if self.index is not None:
            for offset in range(3):
                idx = (self.index+offset) % 3
                sid = self.route.anchor_ids[idx]
                if sid in reachable:
                    if offset:
                        self._main_from = None
                    self.index = idx
                    return self._choose(sid, 'main_ring', now)
        return self._decision(current_site, 'camp', now)

    def status(self):
        return {'anchor_ids': list(self.route.anchor_ids), 'static_covered_spawn_ids': sorted(self.route.covered),
                'static_coverage_fraction': len(self.route.covered)/self.spawn_count if self.spawn_count else None,
                'predicted_move_s': self.route.predicted_move_s, 'phase': self.phase,
                'next_anchor_index': self.index, 'main_legs_since_supplement': self.main_legs,
                'selection_serial': self.selection_serial,
                'supplement_stops': self._batch_stops, 'probe_retry_until': dict(self._retry_until),
                'probe_last_attempt': dict(self._last_probe)}
