"""逐跳、可暂停的M5路线状态；仅生成动作，M3执行由调用方负责。"""
import math

from src.combat.approach import cast_reposition_x
from src.combat.models import CombatAction
from src.combat.targeting import finite_position
from src.topology.planner import find_path, landing_x


class Travel:
    def __init__(self, graph, costs, cfg, *, navigation_timeout_s=None):
        self.graph, self.costs, self.cfg = graph, costs, cfg
        self.navigation_timeout_s = navigation_timeout_s
        self.site_id = None
        self.site = None
        self.hop = None
        self.hop_index = self.driveby_casts = 0
        self.failure_reason = ''
        self.events = []
        self.leg_budget_s = None
        self._done = self._stopped = False
        self._suspended = False
        self._pending = None
        self._moving_since = None
        self._elapsed = 0.
        self._boundary_casts = set()

    def _valid(self, pose):
        return (isinstance(pose, dict) and pose.get('ok') is True
                and pose.get('platform') in self.graph.platforms
                and finite_position((pose.get('x'), pose.get('feet_y'))))

    def _plan(self, pose):
        if self.site.platform_id not in self.graph.platforms:
            return None
        return find_path(self.graph, pose['platform'], pose['x'], self.site.platform_id,
                         self.cfg['physics']['walk_speed'], goal_x=self.site.anchor_x)

    def _on_surface(self, pose):
        if not self._valid(pose) or pose.get('rope') is not None or pose.get('grounded') is False:
            return False
        surface = self.graph.platforms[pose['platform']].surface_y_at(pose['x'])
        return surface is not None and abs(surface-pose['feet_y']) <= self.cfg['combat']['platform_tolerance_px']

    def _timeout(self, predicted):
        settings = self.cfg['travel']
        return max(settings['min_hop_timeout_s'],
                   settings['hop_timeout_k']*predicted+settings['hop_margin_s'])

    def _budget(self, plan, x):
        budget = 0.
        for step in plan.steps:
            predicted = self.costs.predict_hop(step.edge.action, abs(step.walk_to_x-x), step.edge.id)
            budget += self._timeout(predicted)
            x = landing_x(step.edge, step.walk_to_x)
        if abs(self.site.anchor_x-x) > self.cfg['motion']['walk_tolerance']:
            budget += self._timeout(self.costs.predict_hop(None, abs(self.site.anchor_x-x)))
        return budget

    def start(self, site, pose: dict, now: float) -> None:
        self.site, self.site_id = site, site.id
        self.hop = self._pending = None
        self.hop_index = self.driveby_casts = 0
        self.failure_reason = ''
        self.events.clear()
        self._boundary_casts.clear()
        self._done = self._stopped = self._suspended = False
        self._elapsed, self._moving_since = 0., now
        self.leg_budget_s = None
        if self._valid(pose):
            plan = self._plan(pose)
            if plan is None:
                self.failure_reason = 'unreachable'
            else:
                self.leg_budget_s = self._budget(plan, pose['x'])

    def elapsed_move_s(self, now):
        return self._elapsed + (max(0., now-self._moving_since)
                                if self._moving_since is not None else 0.)

    def _freeze(self, now):
        self._elapsed = self.elapsed_move_s(now)
        self._moving_since = None

    def next_action(self, pose: dict, now: float):
        if (self.site is None or self._done or self._stopped or self._suspended
                or self.failure_reason or self._pending is not None):
            return None
        on_surface = self._on_surface(pose)
        if (on_surface and pose['platform'] == self.site.platform_id
                and abs(pose['x']-self.site.anchor_x) <= self.cfg['motion']['walk_tolerance']):
            self._done = True
            self._freeze(now)
            return None
        if self.leg_budget_s is not None and self.elapsed_move_s(now) >= self.leg_budget_s:
            self.failure_reason = 'leg_timeout'
            self._freeze(now)
            return None
        if not on_surface:
            return None
        plan = self._plan(pose)
        if plan is None:
            self.failure_reason = 'unreachable'
            self._freeze(now)
            return None
        if self.leg_budget_s is None:
            self.leg_budget_s = self._budget(plan, pose['x'])
        remaining = self.leg_budget_s-self.elapsed_move_s(now)
        if remaining <= 0:
            self.failure_reason = 'leg_timeout'
            self._freeze(now)
            return None
        if plan.steps:
            # M3 navigate(next_pid)忽略最终工作点x；按同一局部目标重新预测。
            next_pid = plan.steps[0].edge.target
            for _ in self.graph.platforms:
                local = find_path(self.graph, pose['platform'], pose['x'], next_pid,
                                  self.cfg['physics']['walk_speed'])
                step = local.steps[0]
                if step.edge.target == next_pid:
                    break
                next_pid = step.edge.target
            action, edge_id = step.edge.action, step.edge.id
            walk_px = abs(step.walk_to_x-pose['x'])
            kind, pid, x = 'navigate', step.edge.target, landing_x(step.edge, step.walk_to_x)
        else:
            action, edge_id = None, None
            walk_px = abs(self.site.anchor_x-pose['x'])
            kind, pid, x = 'walk', self.site.platform_id, self.site.anchor_x
        predicted = self.costs.predict_hop(action, walk_px, edge_id)
        # navigate可能在M3内重试多条边；试验预算仍受原Leg剩余时间约束。
        hop_limit = (self.navigation_timeout_s if kind == 'navigate' and self.navigation_timeout_s is not None
                     else self._timeout(predicted))
        timeout = min(hop_limit, remaining)
        self.hop = {'index': self.hop_index, 'action': action, 'edge_id': edge_id,
                    'walk_px': walk_px, 'predicted_s': predicted, 'timeout_s': timeout,
                    'started': now, 'platform_id': pid, 'x': x}
        self._pending = dict(self.hop)
        return CombatAction(kind, pid, x, timeout_s=timeout)

    def can_interrupt(self, pose: dict, active_keys: set) -> bool:
        if (self.site is None or self._stopped or self.failure_reason or self._suspended
                or not self._valid(pose) or pose.get('grounded') is not True
                or pose.get('rope') is not None or {'jump', 'up', 'down'} & active_keys):
            return False
        platform = self.graph.platforms[pose['platform']]
        surface = platform.surface_y_at(pose['x'])
        if (surface is None or abs(surface-pose['feet_y']) > self.cfg['combat']['platform_tolerance_px']
                or cast_reposition_x({'pose': pose}, self.graph, self.cfg) is not None):
            return False
        # 上限后只在跳回收边界检查攻击，不能反复取消移动。
        if self._pending is None:
            return self.hop_index not in self._boundary_casts
        return self.driveby_casts < self.cfg['travel']['max_driveby_casts']

    def on_hop_result(self, result: dict, now: float) -> None:
        if self._pending is None:
            return
        hop, self._pending = self._pending, None
        if self._stopped or self._suspended or result.get('reason') == 'priority_attack':
            return
        actual = result.get('actual_s', result.get('elapsed_s', max(0., now-hop['started'])))
        if not isinstance(actual, (int, float)) or not math.isfinite(actual) or actual < 0:
            actual = max(0., now-hop['started'])
        ok = result.get('ok') is True
        # 失败样本只读到动作预算上界；被攻击取消的跳不参与学习。
        if not ok:
            actual = min(actual, hop['timeout_s'])
        steps = result.get('motion_steps')
        changed = (hop['edge_id'] is not None and steps is not None and
                   (len(steps) != 1 or steps[0].get('edge') != hop['edge_id'] or
                    steps[0].get('action') != hop['action']))
        # M3可能按失败惩罚改道；不能把未执行的预测边当作学习样本。
        if not changed:
            self.costs.record_hop(hop['action'], hop['edge_id'], hop['predicted_s'], actual, ok)
        event = {'timestamp': now, 'kind': 'leg_hop', 'site_id': self.site_id,
                 **hop, 'actual_s': actual, 'ok': ok, 'reason': result.get('reason', '')}
        if changed:
            event.update(learning_skipped='execution_path_changed', actual_edges=[s.get('edge') for s in steps])
        self.events.append(event)
        self.hop = dict(hop, actual_s=actual, ok=ok)
        self.hop_index += 1
        if not ok:
            self.failure_reason = result.get('reason') or 'hop_failed'
            self._freeze(now)

    def suspend(self, now: float) -> None:
        if self._stopped or self._suspended or self._done or self.failure_reason:
            return
        if (self._pending is not None
                and self.driveby_casts >= self.cfg['travel']['max_driveby_casts']):
            return
        if self._pending is None and self.hop_index in self._boundary_casts:
            return
        self._freeze(now)
        self._suspended = True
        if self._pending is not None:
            self.driveby_casts += 1
        else:
            # 每个跳边界只停一次，持续刷新不能无限阻止下一跳派发。
            self._boundary_casts.add(self.hop_index)

    def resume(self, pose: dict, now: float) -> None:
        if self._stopped or self._done or self.failure_reason or not self._suspended or self._pending is not None:
            return
        self._suspended = False
        self._moving_since = now
        self.events.append({'timestamp': now, 'kind': 'leg_resumed', 'site_id': self.site_id,
                            'elapsed_move_s': self._elapsed, 'driveby_casts': self.driveby_casts})

    def stop(self, now: float) -> None:
        self._freeze(now)
        self._stopped = True
        self.failure_reason = 'stopped'

    @property
    def done(self) -> bool:
        return self._done
