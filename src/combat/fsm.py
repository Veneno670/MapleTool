"""六状态纯决策机；update 的时间和动作结果可由合成序列注入。"""
from src.common.skills import selected_skill, cast_interval_s
from collections import deque
from enum import Enum

from src.combat.approach import plan_approach, cast_reposition_x
from src.combat.models import CombatAction, CombatEvent, CombatStats
from src.combat.targeting import TargetSelector, can_attack, live_mobs, coverage_at
from src.combat.feedback import HitFeedback


class CombatState(Enum):
    IDLE = 'idle'
    SELECT_TARGET = 'select_target'
    APPROACH = 'approach'
    ATTACK = 'attack'
    COOLDOWN = 'cooldown'
    FAILED = 'failed'


class CombatFSM:
    def __init__(self, graph, cfg):
        self.cfg, self.graph = cfg, graph
        self.selector = TargetSelector(graph, cfg)
        self.feedback = HitFeedback(cfg)
        self.range_recovery = False
        self.state = CombatState.IDLE
        self.target = None
        self.events = deque(maxlen=int(cfg['combat']['event_buffer']))
        self.stats = CombatStats()
        self.last_transition = None
        self._action = self.in_flight = None
        self._approach_started = self._last_seen = 0.
        self._retry_at = 0.
        self._replan = False
        self.last_cast_time = None
        self.interval_s = 0 if cfg['combat'].get('attack_mode') == 'hold' else cast_interval_s(cfg)
        self.approach_times = []

    def _event(self, now, kind, reason=''):
        self.events.append(CombatEvent(now, kind, self.state.value, reason,
                                       self.target.track_id if self.target else None))

    def _transition(self, state, now, reason=''):
        if self.state != state:
            self.state, self.last_transition = state, now
            self._event(now, 'transition', reason)

    def get_action(self):
        action, self._action = self._action, None
        if action and action.kind != 'cancel':
            self.in_flight = action
        return action

    def yield_to_patrol(self, now):
        # 动作回收后让出控制；保留统计、失败历史和真实施法时间，不绕过冷却。
        self._action = self.in_flight = self.target = None
        self._replan = self.range_recovery = False
        self._retry_at = now
        self._transition(CombatState.IDLE, now, 'patrol_departure')

    def _fail(self, now, reason):
        if self.target:
            self.selector.mark_failed(self.target.track_id, now)
        self.stats.failed_approaches += 1
        self._transition(CombatState.FAILED, now, reason)
        self._event(now, 'failure', reason)
        if self.in_flight:
            self._action = CombatAction('cancel')

    def _within_margin(self, mob, perception):
        pose = perception.get('pose', {})
        return coverage_at([mob], pose['x'], pose['feet_y'], selected_skill(self.cfg),
                           self.cfg['combat']['attack_range_margin_px']) > 0

    def allows_range_interrupt(self, perception):
        return not self.range_recovery or any(m.get('in_range') and self._within_margin(m, perception)
                                              for m in live_mobs(perception))

    def update(self, perception, now):
        if self.cfg['combat'].get('attack_mode') != 'hold':
            self.feedback.observe(perception, now)
        if self.last_transition is None:
            self.last_transition = now
        if self.state == CombatState.COOLDOWN:
            if now < self.last_cast_time + self.interval_s:
                return
            self._transition(CombatState.SELECT_TARGET, now)
        if self.state == CombatState.FAILED:
            if self.in_flight:
                return
            self.target = None
            self._transition(CombatState.SELECT_TARGET, now)
        if self.state == CombatState.IDLE:
            if now < self._retry_at and not any(t.in_range for t in self.selector.targets(perception, now)):
                return
            self._transition(CombatState.SELECT_TARGET, now)
        if self.state == CombatState.SELECT_TARGET:
            self.range_recovery = False
            self.target = self.selector.select(perception, now)
            if self.target is None:
                self._retry_at = now + self.cfg['combat']['selection_retry_s']
                self._transition(CombatState.IDLE, now)
                return
            self._approach_started = self._last_seen = now
            self._transition(CombatState.ATTACK if self.target.in_range else CombatState.APPROACH, now)
            if self.state == CombatState.APPROACH:
                self.stats.total_approaches += 1
        if self.state == CombatState.APPROACH:
            # 攻击优先检查先于旧目标丢失/死亡等待，避免错过贴脸新怪。
            targets = self.selector.targets(perception, now)
            by_id = {m['track_id']: m for m in live_mobs(perception)}
            inside = next((t for t in targets if t.in_range and (not self.range_recovery
                           or self._within_margin(by_id[t.track_id], perception))), None)
            if cast_reposition_x(perception, self.graph, self.cfg) is not None:
                inside = None
            if inside:
                if inside.track_id == self.target.track_id:
                    self.approach_times.append(now-self._approach_started)
                    self.stats.avg_approach_time_s = sum(self.approach_times)/len(self.approach_times)
                    self.selector.failures.pop(inside.track_id, None)
                    self._event(now, 'approach_arrived')
                self.target = inside
                self.range_recovery = False
                self.feedback.misses.pop(inside.track_id, None)
                self._transition(CombatState.ATTACK, now)
                if self.in_flight:
                    self._action = CombatAction('cancel')
                    return
            else:
                seen = next((m for m in perception.get('mobs', []) if m.get('track_id') == self.target.track_id), None)
                if seen is not None and (not seen.get('fresh') or str(seen.get('action')).startswith('die')):
                    self._fail(now, 'target_dead_or_stale'); return
                if seen is None:
                    if now-self._last_seen >= self.cfg['combat']['target_lost_s']:
                        self._fail(now, 'target_lost')
                    return
                self._last_seen = now
                if now-self._approach_started >= self.cfg['combat']['approach_timeout_s']:
                    self._fail(now, 'approach_timeout'); return
                if not can_attack(perception):
                    # M3 正在爬绳/跳跃时当前平台暂缺，不将其当作路径不可达。
                    return
                updated = next((t for t in targets if t.track_id == self.target.track_id), None)
                if updated is None:
                    self._fail(now, 'target_unreachable'); return
                if updated.platform_id != self.target.platform_id and self.in_flight:
                    self._replan = True
                    self._action = CombatAction('cancel')
                self.target = updated
                if not self.in_flight and self._action is None:
                    self._action = plan_approach(perception, self.target, self.graph, self.cfg)
                return
        if self.state == CombatState.ATTACK and not self.in_flight:
            target = next((t for t in self.selector.targets(perception, now) if t.in_range), None)
            if not target:
                self.target = None
                self._transition(CombatState.SELECT_TARGET, now, 'target_left_range')
                return
            self.target = target
            observed = next(m for m in live_mobs(perception) if m['track_id'] == target.track_id)
            if (self.feedback.misses.get(target.track_id, 0) >= self.cfg['combat']['no_hit_reposition_casts']
                    and target.platform_id in self.graph.platforms and not self._within_margin(observed, perception)):
                self.range_recovery = True
                self._approach_started = self._last_seen = now
                self.stats.total_approaches += 1
                self._transition(CombatState.APPROACH, now, 'attack_no_hit')
                self._event(now, 'attack_no_hit_reposition')
                self._action = plan_approach(perception, target, self.graph, self.cfg)
                return
            reposition = cast_reposition_x(perception, self.graph, self.cfg)
            if reposition is not None:
                self._action = CombatAction('walk', perception['pose']['platform'], reposition,
                                            target.track_id, self.cfg['combat']['approach_timeout_s'])
                self._event(now, 'avoid_rope_top')
            else:
                self._action = CombatAction('cast', track_id=target.track_id)

    def complete_action(self, result, now):
        action, self.in_flight = self.in_flight, None
        if action is None:
            return
        if action.kind == 'cast':
            if result.get('ok'):
                self.last_cast_time = result['cast_time']
                self.selector.mark_attacked(result['track_ids'], self.last_cast_time)
                self.feedback.cast(result['track_ids'], self.last_cast_time)
                self.stats.total_casts += 1
                self._event(now, 'cast')
                self._transition(CombatState.COOLDOWN, now)
            else:
                self._transition(CombatState.SELECT_TARGET, now, result.get('reason', 'cast_failed'))
            return
        if self._replan:
            self._replan = False
            return
        if self.state in (CombatState.ATTACK, CombatState.FAILED):
            return
        if result.get('ok'):
            self._event(now, 'approach_motion_completed')
        else:
            self._fail(now, result.get('reason', 'approach_failed'))
