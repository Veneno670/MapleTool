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
        return RecoveryInputs(
            now=now, mode='stationary' if self._anchor is not None else 'patrol',
            frame_fresh=bool(frame_fresh), nav_pose=(navigation or {}).get('pose'),
            moving_action=moving, progress_ts=float(progress_ts),
            climbing_expected=climbing, anchor=anchor, on_route=on_route,
            self_brief=perception.get('self') if isinstance(perception.get('self'), dict) else None,
            facing=getattr(self.core.driver, 'facing', None), goal=goal)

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
            self.caster.release()
            self.core.driver.release_all()
        if self.worker is not None:
            if self._owner == 'unstuck' and now-self._action_started >= self._action_timeout:
                self._cancel_action('action_timeout')
            return
        command = self.recovery.next_command(now)
        if command is None:
            return      # 第 0 级等待或核验等待：本拍不提交任何动作
        if command.kind in ('navigate', 'walk'):
            self._submit(CombatAction(command.kind, command.platform_id, command.x,
                                      timeout_s=command.timeout_s), 'unstuck', now)
        else:
            self._submit(CombatAction('unstuck', command.platform_id, command.x,
                                      timeout_s=command.timeout_s, params=(command,)),
                         'unstuck', now)

    def _on_recovered(self, kind, now) -> None:
        """脱困成功收尾：补上原回归完成时该做的收尾（06B §9.6）。"""
        if kind != 'off_route':
            return
        self._record({'timestamp': now, 'kind': 'patrol_return_complete'})
        if self._anchor is not None:
            self._anchor.finish_return(now)
            while self._anchor.events:
                self._record(self._anchor.events.pop(0))
