"""静态密度路线及三个巡逻状态；路径缓存仅记录计划，不跳过 M3 落台验证。"""
from collections import Counter, deque
from dataclasses import asdict, dataclass
from enum import Enum
import hashlib
import json
from pathlib import Path

from src.combat.models import CombatAction, CombatEvent
from src.combat.targeting import live_mobs, mob_platform
from src.combat.approach import rope_safe_positions
from src.topology.planner import find_path, landing_x


def patrol_mode(cfg):
    mode = cfg['patrol'].get('mode')
    if mode is None:
        return 'full_spawn' if cfg['patrol']['full_spawn_route'] else 'platform'
    if mode not in ('dynamic', 'full_spawn', 'platform'):
        raise ValueError('未知patrol.mode')
    return mode


@dataclass(frozen=True)
class PatrolPoint:
    platform_id: int
    x: float
    density: int
    spawn_xs: tuple = ()       # 该点负责的出生坐标；空元组保留旧平台中心路线模式
    transit: bool = False     # 长路的静态中转点，只行走/导航，不等待刷怪


def split_long_transitions(points, graph, cfg):
    expanded = []
    speed, budget = cfg['physics']['walk_speed'], cfg['combat']['approach_timeout_s']
    step = min(cfg['patrol']['scan_step_px'], speed*budget*cfg['patrol']['transit_budget_ratio'])
    for source, goal in zip(points, points[1:]+points[:1]):
        expanded.append(source)
        current = source
        while True:
            plan = find_path(graph, current.platform_id, current.x, goal.platform_id, speed, goal_x=goal.x)
            if plan is None or plan.total_time <= budget:
                break
            edge_step = plan.steps[0] if plan.steps else None
            walk_to = edge_step.walk_to_x if edge_step else goal.x
            if abs(walk_to-current.x) > step or edge_step is None:
                pid, x = current.platform_id, current.x+max(-step,min(step,walk_to-current.x))
            else:
                pid, x = edge_step.edge.target, landing_x(edge_step.edge, edge_step.walk_to_x)
            platform = graph.platforms[pid]
            lo,hi = platform.x_min+cfg['motion']['edge_margin'],platform.x_max-cfg['motion']['edge_margin']
            x = max(lo,min(hi,x)) if lo <= hi else (lo+hi)/2
            x = min(rope_safe_positions([x],platform,graph,cfg),key=lambda cx:abs(cx-x))
            onward = find_path(graph,pid,x,goal.platform_id,speed,goal_x=goal.x)
            leg = find_path(graph,current.platform_id,current.x,pid,speed,goal_x=x)
            # 只加入可达、预算内且缩短剩余路径的中转；不延长15秒动作时限。
            if onward is None or leg is None or leg.total_time > budget or onward.total_time >= plan.total_time:
                break
            current = PatrolPoint(pid,x,0,(),True)
            expanded.append(current)
    return expanded


def choose_entry_index(route, graph, cfg, pose):
    candidates = [i for i,p in enumerate(route) if p.spawn_xs]
    same = [i for i in candidates if route[i].platform_id == pose['platform']]
    if same:
        return min(same,key=lambda i:abs(route[i].x-pose['x']))
    costs = []
    for i in candidates:
        p = route[i]
        plan = find_path(graph,pose['platform'],pose['x'],p.platform_id,
                         cfg['physics']['walk_speed'],goal_x=p.x)
        if plan is not None:
            costs.append((plan.total_time,i))
    return min(costs)[1] if costs else 0


def build_route(map_doc, graph, cfg, cache_path=None):
    signature = hashlib.sha256(json.dumps({'map': map_doc, 'graph': asdict(graph),
                                           'speed': cfg['physics']['walk_speed'], 'route_version': 4,
                                           'patrol': cfg['patrol'], 'motion': cfg['motion'],
                                           'platform_tolerance': cfg['combat']['platform_tolerance_px'],
                                           'approach_timeout': cfg['combat']['approach_timeout_s']},
                                          sort_keys=True).encode()).hexdigest()
    path = Path(cache_path) if cache_path else None
    if path and path.exists():
        try:
            doc = json.loads(path.read_text(encoding='utf-8'))
            if doc['signature'] == signature:
                return [PatrolPoint(**dict(p, spawn_xs=tuple(p.get('spawn_xs', ())))) for p in doc['points']]
        except (OSError, ValueError, KeyError, TypeError):
            pass
    counts, positions = Counter(), {}
    footholds = {s.id: p.id for p in graph.platforms.values() for s in p.segments}
    for life in map_doc.get('life', []):
        if life.get('type') != 'm':
            continue
        pid = footholds.get(life.get('fh'))
        x, y = life.get('x'), life.get('cy', life.get('y'))
        if pid is None:
            p = graph.platform_below(x, y, tolerance=cfg['combat']['platform_tolerance_px'])
            pid = p.id if p else None
        if pid is not None:
            counts[pid] += 1
            positions.setdefault(pid, []).append(float(x))
    points = []
    for pid, n in sorted(counts.items(), key=lambda row: (-row[1], row[0])):
        if not cfg['patrol']['full_spawn_route']:
            points.append(PatrolPoint(pid, sum(positions[pid])/len(positions[pid]), n))
            continue
        groups = []
        for x in sorted(positions[pid]):
            if not groups or x-groups[-1][0] > cfg['patrol']['waypoint_span_px']:
                groups.append([])
            groups[-1].append(x)
        platform = graph.platforms[pid]
        lo, hi = platform.x_min+cfg['motion']['edge_margin'], platform.x_max-cfg['motion']['edge_margin']
        block = []
        for xs in groups:
            center = (xs[0]+xs[-1])/2
            x = max(lo, min(hi, center)) if lo <= hi else (lo+hi)/2
            x = min(rope_safe_positions([x], platform, graph, cfg), key=lambda cx: abs(cx-x))
            block.append(PatrolPoint(pid, x, n, tuple(xs)))
        if points and len(block) > 1:
            # 静态预生成时选择较近的入口端；运行时不按实时怪物重新调度。
            def entry_cost(point):
                plan = find_path(graph, points[-1].platform_id, points[-1].x, point.platform_id,
                                 cfg['physics']['walk_speed'], goal_x=point.x)
                return plan.total_time if plan else float('inf')
            if entry_cost(block[-1]) < entry_cost(block[0]):
                block.reverse()
        points.extend(block)
    if cfg['patrol']['full_spawn_route']:
        points = split_long_transitions(points, graph, cfg)
    paths = {}
    for i, (a, b) in enumerate(zip(points, points[1:]+points[:1])):
        plan = find_path(graph, a.platform_id, a.x, b.platform_id,
                         cfg['physics']['walk_speed'], goal_x=b.x)
        paths[f'{i}:{a.platform_id}->{(i+1)%len(points)}:{b.platform_id}'] = asdict(plan) if plan else None
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        doc = {'signature': signature, 'map_id': graph.map_id, 'points': [asdict(p) for p in points], 'paths': paths}
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(path)
    return points


class PatrolState(Enum):
    COMBAT = 'combat'
    MOVE_NEXT = 'move_next'
    WAIT_SPAWN = 'wait_spawn'


class PlatformPatrolFSM:
    def __init__(self, route, cfg, graph=None, start_index=0):
        self.route, self.cfg, self.graph = list(route), cfg, graph
        self.state = PatrolState.COMBAT
        self.index = start_index
        self.last_fresh = self.last_transition = None
        self.events = deque(maxlen=int(cfg['combat']['event_buffer']))
        self.skipped, self.visited = set(), set()
        self.full_sweep = any(p.spawn_xs for p in self.route)
        self.skipped_points, self.visited_points = set(), set()
        self._point_started = self._pose_pid = None
        self._failures = self._cleared = 0
        self._lap_had_mobs = False
        self._wait_started = 0.
        self._action = self.in_flight = None
        self.stop_reason = ''

    @property
    def current(self):
        return self.route[self.index] if self.route else None

    @property
    def covered_spawn_count(self):
        return sum(len(self.route[i].spawn_xs) for i in self.visited_points)

    def _arrived(self, now):
        self.visited.add(self.current.platform_id)
        self.events.append(CombatEvent(now, 'patrol_point_arrived', self.state.value, str(self.index)))
        self.visited_points.add(self.index)
        self._point_started = now

    def _transition(self, state, now, reason=''):
        if state != self.state:
            self.state, self.last_transition = state, now
            self.events.append(CombatEvent(now, 'patrol_transition', state.value, reason))

    def get_action(self):
        action, self._action = self._action, None
        if action:
            self.in_flight = action
        return action

    def _move_action(self):
        kind = 'walk' if self.full_sweep and self._pose_pid == self.current.platform_id else 'navigate'
        self._action = CombatAction(kind, self.current.platform_id, self.current.x,
                                    timeout_s=self.cfg['combat']['approach_timeout_s'])

    def _advance(self, now, reason=''):
        self._cleared += 1
        self._point_started = None
        for _ in self.route:
            self.index = (self.index+1) % len(self.route)
            if (self.index not in self.skipped_points if self.full_sweep else self.current.platform_id not in self.skipped):
                self._transition(PatrolState.MOVE_NEXT, now, reason)
                self._move_action()
                return
        self.stop_reason = 'all_patrol_points_unreachable'

    def update(self, perception, now, can_advance=True):
        if not self.route:
            self.stop_reason = 'empty_patrol_route'; return
        if self.last_transition is None:
            self.last_transition = now
        if self.last_fresh is None:
            self.last_fresh = now
        pid = perception.get('pose', {}).get('platform')
        self._pose_pid = pid
        mobs = live_mobs(perception)
        if self.graph:
            mobs = [m for m in mobs if mob_platform(m, self.graph,
                                                   self.cfg['combat']['platform_tolerance_px']) == pid]
        else:
            mobs = [m for m in mobs if m.get('platform_id') == pid]
        if mobs:
            self.last_fresh, self._lap_had_mobs = now, True
        if self.state == PatrolState.WAIT_SPAWN:
            if mobs or now-self._wait_started >= self.cfg['patrol']['spawn_wait_s']:
                self._transition(PatrolState.COMBAT, now)
                self.last_fresh = now
                self._point_started = now
            return
        if self.state == PatrolState.MOVE_NEXT:
            if not self.in_flight:
                self._move_action()
            return
        if self.full_sweep and self.current.transit and self._point_started is not None:
            self._advance(now, 'transit_complete'); return
        if (self.full_sweep and self._point_started is not None
                and now-self._point_started >= self.cfg['patrol']['max_dwell_s']):
            self._advance(now, 'dwell_limit'); return
        if pid != self.current.platform_id:
            if can_advance or (self.full_sweep and self._point_started is None):
                self._transition(PatrolState.MOVE_NEXT, now)
                self._move_action()
            return
        if self._point_started is None:
            if self.full_sweep and abs(perception['pose']['x']-self.current.x) > self.cfg['motion']['walk_tolerance']:
                self._transition(PatrolState.MOVE_NEXT, now, 'reach_birth_region')
                self._move_action(); return
            self._arrived(now)
        if can_advance and now-self.last_fresh >= self.cfg['patrol']['idle_threshold_s']:
            self._advance(now)

    def complete_action(self, result, now):
        self.in_flight = None
        if result.get('ok'):
            self._arrived(now)
            self._failures = 0
            self.last_fresh = now
            if self._cleared >= len(self.route) and not self._lap_had_mobs and not self.skipped_points:
                self._transition(PatrolState.WAIT_SPAWN, now)
                self._wait_started = now
            else:
                self._transition(PatrolState.COMBAT, now)
            if self._cleared >= len(self.route):
                self._cleared, self._lap_had_mobs = 0, False
        else:
            self._failures += 1
            if self._failures >= self.cfg['patrol']['max_nav_failures']:
                self.skipped_points.add(self.index)
                if not self.full_sweep or all(i in self.skipped_points for i,p in enumerate(self.route)
                                             if p.platform_id == self.current.platform_id):
                    self.skipped.add(self.current.platform_id)
                self._failures = 0
                self._advance(now)
            else:
                self._move_action()
