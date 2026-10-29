"""巡逻路线进度：路线点与到达/访问记录（扫荡、指定路线与定点共用）。"""
from collections import deque
from dataclasses import dataclass
from enum import Enum

from src.combat.models import CombatAction, CombatEvent
from src.combat.targeting import live_mobs, mob_platform


@dataclass(frozen=True)
class PatrolPoint:
    platform_id: int
    x: float
    density: int
    spawn_xs: tuple = ()       # 该点负责的出生坐标；空元组保留旧平台中心路线模式
    transit: bool = False     # 长路的静态中转点，只行走/导航，不等待刷怪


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
