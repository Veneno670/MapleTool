"""静态密度路线及三个巡逻状态；路径缓存仅记录计划，不跳过 M3 落台验证。"""
from collections import Counter, deque
from dataclasses import asdict, dataclass
from enum import Enum
import hashlib
import json
from pathlib import Path

from src.combat.models import CombatAction, CombatEvent
from src.combat.targeting import live_mobs, mob_platform
from src.topology.planner import find_path


@dataclass(frozen=True)
class PatrolPoint:
    platform_id: int
    x: float
    density: int


def build_route(map_doc, graph, cfg, cache_path=None):
    signature = hashlib.sha256(json.dumps({'map': map_doc, 'graph': asdict(graph),
                                           'speed': cfg['physics']['walk_speed']},
                                          sort_keys=True).encode()).hexdigest()
    path = Path(cache_path) if cache_path else None
    if path and path.exists():
        try:
            doc = json.loads(path.read_text(encoding='utf-8'))
            if doc['signature'] == signature:
                return [PatrolPoint(**p) for p in doc['points']]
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
    points = [PatrolPoint(pid, sum(positions[pid])/len(positions[pid]), n)
              for pid, n in sorted(counts.items(), key=lambda row: (-row[1], row[0]))]
    paths = {}
    for a, b in zip(points, points[1:]+points[:1]):
        plan = find_path(graph, a.platform_id, a.x, b.platform_id,
                         cfg['physics']['walk_speed'], goal_x=b.x)
        paths[f'{a.platform_id}->{b.platform_id}'] = asdict(plan) if plan else None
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
    def __init__(self, route, cfg, graph=None):
        self.route, self.cfg, self.graph = list(route), cfg, graph
        self.state = PatrolState.COMBAT
        self.index = 0
        self.last_fresh = self.last_transition = None
        self.events = deque(maxlen=int(cfg['combat']['event_buffer']))
        self.skipped, self.visited = set(), set()
        self._failures = self._cleared = 0
        self._lap_had_mobs = False
        self._wait_started = 0.
        self._action = self.in_flight = None
        self.stop_reason = ''

    @property
    def current(self):
        return self.route[self.index] if self.route else None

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
        self._action = CombatAction('navigate', self.current.platform_id, self.current.x,
                                    timeout_s=self.cfg['combat']['approach_timeout_s'])

    def _advance(self, now):
        self._cleared += 1
        for _ in self.route:
            self.index = (self.index+1) % len(self.route)
            if self.current.platform_id not in self.skipped:
                self._transition(PatrolState.MOVE_NEXT, now)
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
            return
        if self.state == PatrolState.MOVE_NEXT:
            if not self.in_flight and self._action is None:
                self._move_action()
            return
        if pid != self.current.platform_id:
            if can_advance:
                self._transition(PatrolState.MOVE_NEXT, now)
                self._move_action()
            return
        self.visited.add(pid)
        if can_advance and now-self.last_fresh >= self.cfg['patrol']['idle_threshold_s']:
            self._advance(now)

    def complete_action(self, result, now):
        self.in_flight = None
        if result.get('ok'):
            self.visited.add(self.current.platform_id)
            self._failures = 0
            self.last_fresh = now
            if self._cleared >= len(self.route) and not self._lap_had_mobs:
                self._transition(PatrolState.WAIT_SPAWN, now)
                self._wait_started = now
            else:
                self._transition(PatrolState.COMBAT, now)
            if self._cleared >= len(self.route):
                self._cleared, self._lap_had_mobs = 0, False
        else:
            self._failures += 1
            if self._failures >= self.cfg['patrol']['max_nav_failures']:
                self.skipped.add(self.current.platform_id)
                self._failures = 0
                self._advance(now)
            else:
                self._move_action()
