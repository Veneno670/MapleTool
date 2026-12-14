"""CombatLoop 的动作线程：提交、执行与回收移动/脱困动作，取消，以及移动进展登记。"""
import logging
import math
import threading
import time

from src.combat.action_result import action_cancelled, action_outcome
from src.input.input_driver import InputBlocked
from src.motion.base import MotionAborted

# 与 CombatLoop 共用记录器名，控制台日志的来源显示不变。
log = logging.getLogger('src.combat.loop')

WALK_INSTANT_FAIL_S = .05   # 走路动作开始到失败不足这么久：一步没走
WALK_RETRY_S = .25          # 一步没走就失败后，这么久内不再派单平台走路


class ActionMixin:
    """动作线程：提交、执行与回收移动/脱困动作，取消，以及移动进展登记。状态属性由 CombatLoop.__init__ 统一初始化。"""

    def _motion_wait(self, duration):
        deadline = time.perf_counter()+duration
        while True:
            if self._motion_cancel.is_set():
                raise MotionAborted('急停')
            remaining = deadline-time.perf_counter()
            if remaining <= 0:
                return
            self._action_cancel.wait(min(remaining, 1/self.cfg['motion']['loop_hz']))

    def _release_control(self):
        if self._owns_control and not (self.worker and self.worker.is_alive()):
            self._action_cancel.clear()
            self._owns_control = False
            self.core.executor._busy.release()

    # 动作线程只看到通用的 MotionAborted('急停')；日志按真实来源区分。
    _CANCEL_LABELS = {
        'chase_engage': '追到怪物，停步出手', 'single_switch': '单平台改换目标',
        'hurt_step_engaged': '残怪重新进框，停步补刀',
        'sweep_stop_cast': '停步施法', 'sweep_attack': '走着出手，停步', 'patrol_off_route': '偏离路线',
        'recovery_takeover': '脱困接管', 'action_timeout': '动作超时',
        'focus_lost': '游戏失焦暂停', 'lie_detector_pause': '测谎暂停', 'user_pause': '用户暂停',
    }

    def _cancel_log_text(self, exc):
        if self.core.executor.cancel.is_set():
            return f'战斗动作取消: 急停（{exc}）' if str(exc) != '急停' else '战斗动作取消: 急停'
        reason = self._cancel_reason
        if reason:
            return f'战斗动作中断: {self._CANCEL_LABELS.get(reason, reason)}'
        return f'战斗动作取消: {exc}'

    def _cancel_action(self, reason):
        if self.worker and self.worker.is_alive():
            self._cancel_reason = reason
            self._action_cancel.set()

    def _submit(self, action, owner, now):
        if self.worker is not None:
            raise RuntimeError('动作线程尚未回收')
        if action.kind != 'cast':
            # 按手动习惯：先松开技能键再移动（驱动会等这次施法的后摇做完才按方向键）
            reason = f'action_{owner}' if owner else f'action_{action.kind}'
            self._release_cast(reason, now)
        self._owner, self._result, self._cancel_reason = owner, None, ''
        self._action_kind = action.kind
        self._action_edge_id = action.edge_id
        # 下降链可施法的地面：各边源平台，及需继续前行的末台；空中仍按导航门控不施法。
        graph = getattr(getattr(self.core, 'motion', None), 'graph', None)
        by_id = {e.id: e for e in graph.edges} if graph is not None and action.edge_ids else {}
        self._action_ground = {by_id[i].source for i in action.edge_ids if i in by_id}
        # 下降链逐级落地时落地确认反复重置；空中不为施法停步，落到中间台站稳后遇前方的怪才停步出手。
        self._action_chain = bool(action.edge_ids)
        if action.edge_ids and action.then_x is not None:
            self._action_ground.add(action.platform_id)
        self._action_platform = action.platform_id
        self._action_x = action.x
        self._action_started, self._action_timeout = now, action.timeout_s
        carry, goal = self._stall_carry, (owner, action.platform_id, action.x)
        retry_s = float(self.cfg['recovery'].get('retry_carry_s', 3.0))
        retry = bool(carry and carry[0] == goal and 0 <= now-carry[2] <= retry_s)
        self._move_progress = carry[1] if retry else now
        if not retry:
            # 成功后的再次回点是独立动作，不能沿用上次已接近零的最佳距离。
            self._motion_goal = self._motion_best = self._motion_pose_t = None
        self._stall_carry = None
        if owner == 'sweep':
            self._sweep_start_pose = dict(self.core.perception_status().get('pose', {}))
        self._action_cancel.clear()
        stages = {'dispatch': time.perf_counter(), 'transition': now}
        flow_options = {}
        if owner in ('sweep', 'flower', 'anchor_chase', 'hurt_step_in') and self.sweep is not None:
            # 派发时固定参数；预走后接M3动作本来要停稳，借此校准滑行距离。
            # 施法完→瞬移间隔已统一写入 core.driver.teleport_ready_at，此处不再单独传参。
            flow_options = dict(coast=self._sweep_coast, settle=self._sweep_kind == 'prewalk',
                                match_px=self.sweep._match_px())

        # 回调仅在本次恢复动作的线程作用域内生效，覆盖导航中间平台及抓绳内部重试。
        from src.combat.recovery_clear import RecoveryClear
        from src.motion.preflight import ground_preflight
        clear = (RecoveryClear(self.core, self._motion_wait, self._motion_cancel.is_set)
                 if owner == 'unstuck' else None)
        if clear is not None:
            clear.caster.last_cast_time = self.caster.last_cast_time
        self._action_clear = clear

        def execute_action():
            result = {'ok': False, 'reason': 'cancelled'}
            started = time.perf_counter()
            stages['worker_start'] = started
            motion_steps = []
            try:
                if not self._motion_cancel.is_set() and self.core._gate():
                    if clear is not None and action.kind != 'navigate':
                        pose = self.core.motion.get_pose()
                        clear(getattr(pose, 'platform_id', None),
                              goal_x=action.x if action.kind == 'walk' else None)
                    if action.kind == 'unstuck':
                        # 脱困动作在动作线程内执行；成败最终由 supervisor 核验（06B §9.7）
                        from src.recovery.executor import run as run_unstuck
                        result = run_unstuck(self.core, action.params[0], self._motion_wait)
                    else:
                        ok, reason = True, ''
                        if action.kind == 'navigate':
                            stages['navigate_start'] = time.perf_counter()
                            try:
                                if owner == 'sweep' and action.edge_ids:
                                    from src.combat.sweep.motion import execute_descent_chain
                                    graph = self.core.motion.graph
                                    by_id = {e.id: e for e in graph.edges}
                                    chain = [by_id.get(i) for i in action.edge_ids]
                                    if any(e is None for e in chain) or chain[-1].target != action.platform_id:
                                        raise ValueError('下降链已失效')
                                    sweep_cfg = self.cfg['sweep']
                                    joint_px = (float(sweep_cfg.get('surface_match_px', 0.))
                                                if sweep_cfg.get('continuous_joints', False) else 0.)
                                    nav, motion_steps = execute_descent_chain(
                                        self.core.motion, chain, joint_px=joint_px, then_x=action.then_x,
                                        coast=flow_options.get('coast'))
                                elif owner == 'sweep' and action.edge_id is not None:
                                    from src.combat.sweep.motion import execute_descent
                                    edge = next((e for e in self.core.motion.graph.edges
                                                 if e.id == action.edge_id), None)
                                    if edge is None or edge.target != action.platform_id:
                                        raise ValueError('下降边已失效')
                                    sweep_cfg = self.cfg['sweep']
                                    joint_px = (float(sweep_cfg.get('surface_match_px', 0.))
                                                if sweep_cfg.get('flow_route', False)
                                                and sweep_cfg.get('continuous_joints', False) else 0.)
                                    step = execute_descent(self.core.motion, edge, joint_px=joint_px)
                                    motion_steps = [dict(edge=edge.id, action=edge.action,
                                        dir=edge.direction, **{'from': edge.source, 'to': edge.target},
                                        ok=step.ok, landed=step.landed, reason=step.reason, elapsed=step.elapsed)]
                                    nav = step
                                else:
                                    # 只到平台；定点 x 只用来选下跳点（10-31：P11 下跳没带 x，落在 P18 的 56 而不是定点 −82.5）
                                    nav = self.core.navigator.navigate(action.platform_id, None, action.x)
                            finally:
                                stages['navigate_end'] = time.perf_counter()
                            if action.edge_id is None or owner != 'sweep':
                                # 每步保留最后 8 秒定位轨迹（10Hz：时刻, x, raw_y, 平台, 绳, 按键），卡住/撞墙可回放
                                motion_steps = [{k:(v[-80:] if k == 'samples' else v) for k,v in step.items()}
                                                for step in getattr(nav,'steps',[])]
                            ok, reason = nav.ok, nav.reason
                        remaining = action.timeout_s-(time.perf_counter()-started)+(clear.busy_s() if clear else 0.)
                        if ok and not self._motion_cancel.is_set() and remaining > 0:
                            # 巡逻/脱困导航只到平台；工作坐标由随后单独的 walk 完成。
                            if action.kind != 'navigate' or owner not in ('sweep', 'unstuck'):
                                platform = self.core.motion.graph.platforms[action.platform_id]
                                stages['walk_start'] = time.perf_counter()
                                try:
                                    # 单平台回站点 / 吃花 / 追怪（11-08 用户）：站点有容差，停在容差内就算到，
                                    # 不必走到正中心——满速按住、按滑行提前松键，不再点按刹车（原来最后 34px
                                    # 一下下 90ms 点按，就是回站点的小碎步）；停在容差外由状态机再派一段。
                                    single_glide = (self._platform_patrol_no_rope() and action.kind == 'walk'
                                                    and owner in ('sweep', 'flower', 'anchor_chase', 'hurt_step_in'))
                                    if single_glide or (owner == 'sweep' and action.kind == 'walk'
                                            and not self._platform_patrol_no_rope() and self.cfg['sweep'].get('flow_walk', False)):
                                        # 扫荡行走不追求精确停点：连续按住、提前松键，不刹车点按、不回头。
                                        from src.combat.sweep.motion import flow_walk
                                        ok = flow_walk(self.core.motion, action.x,
                                                       bounds=(platform.x_min, platform.x_max), timeout=remaining,
                                                       **flow_options)
                                    else:
                                        tolerance = (min(self.cfg['motion']['walk_tolerance'],
                                                         self._anchor.plan.tolerance_px)
                                                     if owner == 'unstuck' and self._anchor else
                                                     self.sweep.arrival_tolerance() if owner == 'sweep' and self._platform_patrol_no_rope() else None)
                                        ok = self.core.motion.walk_to_x(action.x, bounds=(None if self._platform_patrol_no_rope() and owner == 'sweep' else (platform.x_min, platform.x_max)),
                                                                        timeout=remaining, tolerance=tolerance)
                                finally:
                                    stages['walk_end'] = time.perf_counter()
                        else:
                            ok = False
                        result = {'ok': bool(ok), 'reason': reason or ('' if ok else 'motion_failed')}
            except Exception as exc:
                if isinstance(exc, (MotionAborted, InputBlocked)) or self._action_cancel.is_set():
                    # 施法停步、改道、测谎、失焦等预期取消，不是程序错误
                    log.info('%s', self._cancel_log_text(exc))
                else:
                    log.exception('战斗动作失败')
                result = {'ok': False, 'reason': str(exc), 'cancelled': isinstance(exc, InputBlocked)}
            finally:
                stopped_to_cast = (self._cancel_reason in ('chase_engage', 'sweep_attack')
                                   and not self.core.executor.cancel.is_set())
                if self.caster.holding and stopped_to_cast:
                    # 走着出手后停步（11-08）：只松移动键，技能键继续按着，不能被「全部松开」一起松掉。
                    # 其余情况移动前已先松开技能，收尾照常全部松开。
                    for key in tuple(self.core.driver.active):
                        if key != self.cfg['skills'][self.caster.skill_name]['key']:
                            self.core.driver.key_up(key)
                elif self.core.executor.cancel.is_set():
                    self.core.driver.release_all()
                else:
                    getattr(self.core.driver, 'release_soft', self.core.driver.release_all)()
                stages['worker_end'] = time.perf_counter()
                if clear is not None:
                    result['recovery_clear_events'] = list(clear.events)
                    if clear.caster.last_cast_time is not None:
                        with self.caster._lock:
                            self.caster.last_cast_time = max(
                                self.caster.last_cast_time or float('-inf'), clear.caster.last_cast_time)
                if action.kind != 'cast':
                    result.update(timing=dict(stages),motion_steps=motion_steps)
                if (action.kind == 'walk' and not result.get('ok') and result.get('reason') == 'motion_failed'
                        and stages.get('walk_end', stages['worker_end']) - stages.get('walk_start', stages['worker_start']) < WALK_INSTANT_FAIL_S):
                    # 一步没走就失败（被撞飞时定位暂时没有平台）：短时间内别再派走路，否则决策线程
                    # 被立刻叫醒、重派、再失败，空转（11-25 19:40：164ms 里吃花走路派了 136 次）
                    self._walk_retry_at = time.perf_counter() + WALK_RETRY_S
                with self._lock:
                    self._result = result

        def execute():
            try:
                with ground_preflight(clear):
                    execute_action()
            finally:
                # 动作一结束就叫醒决策线程（11-09：先松再按时，松方向键后要等决策线程下一拍才出手，
                # 不叫醒要等满 0.2s 的基础节拍，实测「进框→按技能」中位 202ms）
                wake = getattr(self, 'wake', None)
                if wake is not None:
                    wake()

        self.worker = threading.Thread(target=execute, name='CombatAction', daemon=True)
        self.worker.start()

    def _poll_worker(self, now):
        if not self.worker or self.worker.is_alive():
            return
        result, owner, reason = self._result, self._owner, self._cancel_reason
        self.worker = self._result = self._owner = None
        self._action_cancel.clear()
        if not self.running:
            self._release_control()
            if result is not None and 'motion_steps' in result:
                # 会话已停止：不再计入任何状态，但被打断动作的过程仍是排查卡住的关键证据
                result.pop('recovery_clear_events', None)
                self._record({'timestamp': now, 'kind': 'action_result', 'owner': owner,
                              'after_stop': True, **result, 'outcome': action_outcome(result)})
            return
        result = result or {'ok': False, 'reason': 'worker_no_result'}
        for event in result.pop('recovery_clear_events', []):
            self._record(event)
        if 'timing' in result:
            # 一次回收记录所有阶段，动作线程内不写日志，避免埋点阻塞移动。
            self._record({'timestamp':now,'kind':'action_timing','owner':owner,
                          'action':self._action_kind,'platform_id':self._action_platform,
                          'x':self._action_x,'stages':dict(result['timing'],poll=now)})
        if reason:
            result = dict(result,ok=False,reason=reason,cancelled=reason != 'action_timeout')
        if owner == 'sweep':
            # 历史E系列缺少实际起终点；后续成本回放必须保留派发时的位置。
            result = dict(result, action=self._action_kind, start_pose=dict(self._sweep_start_pose),
                          goal_pose={'platform': self._action_platform, 'x': self._action_x})
        outcome = action_outcome(result)
        self._action_outcomes[outcome] = self._action_outcomes.get(outcome, 0) + 1
        self._record({'timestamp': now, 'kind': 'action_result', 'owner': owner, **result, 'outcome': outcome})
        if owner == 'sweep':
            if not self._sweep_result(result, now):
                return
        elif owner == 'unstuck':
            # 脱困动作的成败只交给 supervisor 核验，不计入任何原任务的成败统计（06B §9.7）
            self.recovery.on_action_result(result, now)
        # anchor_chase / flower：追怪、吃花只是同平台走位，不计路线到达或导航失败
        if result.get('ok'):
            self._progress = now
        elif not action_cancelled(result):
            # 真实移动失败/超时：保留无进展起点，紧接着重派同一目标时继承
            self._stall_carry = ((owner, self._action_platform, self._action_x), self._move_progress, now)

    def _action_elapsed(self, now):
        """动作已用时间，扣除途中清怪；清怪本身有 clear_mobs_s 上限，整段脱困另有总预算兜底。"""
        clear = getattr(self, '_action_clear', None)
        return now-self._action_started-(clear.busy_s() if clear is not None else 0.)

    def _note_motion_progress(self, now):
        # 只读新鲜M3位置；用朝固定动作目标的最好距离识别净进展，摆动不能续命。
        if not self.worker or not self._get_pose:
            return
        pose = self._get_pose()
        if (pose is None or not pose.ok or not all(isinstance(v,(int,float)) and math.isfinite(v)
                for v in (pose.t,pose.x,pose.feet_y))
                or not 0 <= now-pose.t <= min(self.cfg['motion']['pose_timeout'],self.cfg['perception']['stale_s'])
                or (self._motion_pose_t is not None and pose.t <= self._motion_pose_t)):
            return
        platform = self.core.motion.graph.platforms.get(self._action_platform)
        if platform is None or self._action_x is None:
            return
        y = platform.surface_y_at(self._action_x)
        if y is None:
            return
        self._motion_pose_t = pose.t
        goal = (self._owner,self._action_platform,self._action_x)
        remaining = math.hypot(pose.x-self._action_x,pose.feet_y-y)
        if goal != self._motion_goal:
            self._motion_goal,self._motion_best = goal,remaining
        elif self._motion_best-remaining >= self.cfg['combat']['motion_progress_px']:
            self._motion_best,self._progress = remaining,now
            self._move_progress = now
            self.last_motion_progress = {'timestamp':now,'pose_timestamp':pose.t,'x':pose.x,
                'feet_y':pose.feet_y,'remaining_px':remaining,'owner':self._owner,
                'goal_platform':self._action_platform,'goal_x':self._action_x}
