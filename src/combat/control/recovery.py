"""CombatLoop 的统一脱困（06B）衔接：帧新鲜度、脱困输入、接管执行与成功收尾。"""
import math

from src.combat.models import CombatAction
from src.recovery.contract import RecoveryInputs


class RecoveryMixin:
    """统一脱困（06B）衔接：帧新鲜度、脱困输入、接管执行与成功收尾。状态属性由 CombatLoop.__init__ 统一初始化。"""

    def _frame_fresh(self, perception, now) -> bool:
        """快照本身是否新鲜：只看帧时间戳与 stale/error（06B §3.2、§4）。

        定位是否可用**不**在这里：那由 ``nav_pose`` 表达。把两者混在一起会让“小地图定位丢失”
        在 5 秒时被当成 ``frame_stale``，而它应该是 8 秒时的 ``pose_lost``。
        """
        timestamp = perception.get('timestamp')
        return bool(isinstance(timestamp, (int, float)) and math.isfinite(timestamp)
                    and now-timestamp <= self.cfg['perception']['stale_s']
                    and not perception.get('stale', True) and not perception.get('error'))

    def _recovery_inputs(self, perception, frame_fresh: bool, navigation, now) -> RecoveryInputs:
        """把本拍的调度状态整理成脱困模块的输入；人物识别结果只写诊断，不参与判断。"""
        pose = perception.get('pose') or {}
        anchor = None
        if self._anchor is not None:
            point = self._anchor.plan.point
            anchor = (point.platform_id, float(self._anchor.anchor_x),
                      float(self._anchor.plan.tolerance_px))
        moving = bool(self.worker is not None and self._owner != 'unstuck'
                      and self._action_kind in ('walk', 'navigate'))
        climbing = bool(self.worker is not None and self._action_kind == 'navigate') \
            or bool({'up', 'down'} & self.core.driver.active)
        nav = (navigation or {}).get('pose') or {}
        platform, x = nav.get('platform'), nav.get('x')
        on_route = None
        if self._custom_route and isinstance(platform, int) and x is not None:
            on_route = self._patrol_on_route(platform, x)
        progress_ts = max(self._progress, self._action_started) if self.worker else self._progress
        if moving and self.worker is not None and self._move_progress > 0:
            progress_ts = self._move_progress
        goal = ((self._action_platform, float(self._action_x))
                if self.worker is not None and isinstance(self._action_platform, int)
                and isinstance(self._action_x, (int, float)) else None)
        can_atk = bool((perception.get('attack') or {}).get('can_attack', True)) if frame_fresh else True
        return RecoveryInputs(
            now=now, mode='stationary' if self._anchor is not None else 'patrol',
            frame_fresh=bool(frame_fresh), nav_pose=(navigation or {}).get('pose'),
            moving_action=moving, progress_ts=float(progress_ts),
            climbing_expected=climbing, anchor=anchor, on_route=on_route,
            self_brief=perception.get('self') if isinstance(perception.get('self'), dict) else None,
            facing=getattr(self.core.driver, 'facing', None), goal=goal,
            cannot_attack=not can_atk)

    def _recovery_plan_exists(self, pid, x, target) -> bool:
        """脱困核验用：从当前位置到目标是否有路径（拓扑由本循环持有）。"""
        motion = getattr(self.core, 'motion', None)
        if motion is None or not isinstance(pid, int):
            return False
        from src.topology.planner import find_path
        return find_path(motion.graph, pid, float(x), int(target[0]), motion.walk_speed) is not None

    def _recovery_route_point(self, pose):
        """最近（规划耗时最短）的路线点：扫荡/指定路线用路线点，静态巡逻用巡逻点。"""
        motion = getattr(self.core, 'motion', None)
        if motion is None or not pose or not isinstance(pose.get('platform'), int):
            return None
        if self.sweep is None:
            return None
        points = [(p.platform_id, float(p.x)) for p in list(self.sweep.main)+list(self.sweep.tower)]
        from src.topology.planner import find_path
        best = None
        for pid, x in points:
            plan = find_path(motion.graph, pose['platform'], float(pose['x']), pid, motion.walk_speed, goal_x=x)
            if plan is not None and (best is None or plan.total_time < best[0]):
                best = (plan.total_time, (pid, x))
        return None if best is None else best[1]

    def _recovery_tick(self, now) -> None:
        """脱困接管期间的一拍：首拍接管原任务，之后只执行脱困指令（06B §6.2、§9.3）。"""
        if not self._recovery_taken:
            self._recovery_taken = True
            self._cancel_action('recovery_takeover')
            self._release_cast('recovery', now)
            getattr(self.core.driver, 'release_soft', self.core.driver.release_all)()
        if self.worker is not None:
            if self._owner == 'unstuck' and self._action_elapsed(now) >= self._action_timeout \
                    and not self._defer_timeout_on_rope(now):
                self._cancel_action('action_timeout')
            return
        command = self.recovery.next_command(now)
        if command is None:
            return      # 第 0 级等待或核验等待：本拍不提交任何动作
        if command.kind in ('navigate', 'walk'):
            timeout = command.timeout_s
            if command.kind == 'navigate':
                timeout = max(timeout, self._route_timeout(command.platform_id, command.x))
            self._submit(CombatAction(command.kind, command.platform_id, command.x,
                                      timeout_s=timeout), 'unstuck', now)
        else:
            timeout = command.timeout_s
            if command.kind == 'descend':
                # 下跳后要从下层整段爬回（10-31：P19 下跳到 P28 再爬，20s 爬到 P22 被砍断，随即判恢复失败）
                timeout = max(timeout, float(self.cfg['recovery'].get('descend_timeout_s', 45.)))
            self._submit(CombatAction('unstuck', command.platform_id, command.x,
                                      timeout_s=timeout, params=(command,)),
                         'unstuck', now)

    def _route_timeout(self, platform_id, x) -> float:
        """导航时限按路线规划时间放大（10-31：P28→P18 预计 12.4s，实测净用时 20s+，固定 20s 在 P17 被砍断）。"""
        motion = getattr(self.core, 'motion', None)
        pose = self._get_pose() if self._get_pose else None
        if (getattr(motion, 'graph', None) is None or getattr(motion, 'walk_speed', None) is None
                or pose is None or not pose.ok or not isinstance(pose.platform_id, int)):
            return 0.
        from src.topology.planner import find_path
        # 按导航实际会选的路线算（带路上怪物的代价）：10-31 改走 P17→P15→P11 后，按最短路线算的时限
        # 在 P17→P15 爬到一半就把动作砍断。时限只用路线本身的耗时，不含风险代价。
        navigator = getattr(self.core, 'navigator', None)
        extra = navigator.route_risk() if hasattr(navigator, 'route_risk') else None
        plan = find_path(motion.graph, pose.platform_id, float(pose.x), int(platform_id), motion.walk_speed,
                         goal_x=None if x is None else float(x), penalty=extra)
        if plan is None:
            return 0.
        r = self.cfg['recovery']
        route_s = plan.total_time - (sum(extra(s.edge) for s in plan.steps) if extra is not None else 0.)
        return route_s*float(r.get('navigate_time_factor', 2.5)) + float(r.get('navigate_time_margin_s', 5.))

    def _defer_timeout_on_rope(self, now) -> bool:
        """在绳上取消动作会松开方向键挂在半空（10-31 第二次爬绳 3 离顶 30px 被超时取消）：
        让这一段爬完，最多再宽限 motion.climb_timeout。"""
        pose = self._get_pose() if self._get_pose else None
        on_rope = (pose is not None and getattr(pose, 'rope_id', None) is not None) or 'up' in self.core.driver.active
        grace = float(self.cfg['motion'].get('climb_timeout', 8.))
        return on_rope and self._action_elapsed(now) < self._action_timeout + grace

    def _on_recovered(self, kind, now) -> None:
        """脱困成功收尾：补上原回归完成时该做的收尾（06B §9.6）。"""
        if kind != 'off_route':
            return
        self._record({'timestamp': now, 'kind': 'patrol_return_complete'})
        if self._single is not None:
            self._single.finish_return(now)
            while self._single.events:
                self._record(self._single.events.pop(0))
