"""唯一的脱困状态机：接管、核实、分级恢复、核验、预算与失败（06B §6、§7）。

纯逻辑对象：不建线程、不按键、不读全局状态。输入只有 ``observe(RecoveryInputs)`` 与
``report(Clue)``，输出是 ``next_command``、``status()`` 与 ``events``。

进入脱困的门槛可以灵敏（代价只是暂停原任务、松键、核实），判定失败的门槛必须宽松
（失败会停止会话）：所以预算按“有效时间 + 次数”统一记账，换步骤、换线索名、重复旧帧都不刷新。
"""

from __future__ import annotations

import math
from collections import deque

from src.recovery.contract import (CLUE_PRIORITY, DATA_ONLY, NO_PROBATION, Clue, RecoveryInputs,
                                   RecoveryParams, RecoveryStatus)
from src.recovery.detectors import Detectors
from src.recovery import ladder

NAMES = {'frame_stale': '画面断流', 'pose_lost': '小地图定位丢失', 'no_progress': '移动没有进展',
         'navigation_failed': '导航失败', 'off_route': '掉出路线', 'unexpected_rope': '意外挂绳'}


class RecoverySupervisor:
    def __init__(self, cfg: dict, plan_exists=None, nearest_route_point=None):
        self.p = RecoveryParams.from_cfg(cfg)
        self.detectors = Detectors(self.p)
        # 拓扑相关判断由战斗循环以回调提供；本模块不持有拓扑图
        self.plan_exists = plan_exists
        self.nearest_route_point = nearest_route_point
        self.events: deque = deque(maxlen=256)
        self._episode = 0
        self.reset('init')

    # ---- 生命周期 ----

    def reset(self, reason: str = '') -> None:
        """会话开始/停止：清空一切。停止后的结果不能再启动会话。"""
        self.state = 'idle'
        self.detectors.reset()
        self._clues: dict[str, Clue] = {}
        self._primary = None
        self._level = self._attempts = 0
        self._actions = 0
        self._elapsed = self._wait = 0.
        self._phase = None            # wait / ready / running / settle / check
        self._last_now = None
        self._frozen = False
        self._discard = False
        self._command = None
        self._result = None
        self._result_ts = None
        self._check_since = self._check_pose_t = None
        self._check_deadline = None
        self._fail_fast_at = None
        self._first_fresh_on_route: bool | None = None
        self._pose_before_action: tuple[float, float] | None = None
        self._immobile_checked = False
        self._immobile_attempts = 0
        self.immobile_alert = False
        self._origin = None           # 本次脱困起点的世界坐标（观察期“原地复发”判定）
        self._probation_until = None
        self._steps: list[dict] = []
        self._failure = ''
        self._inputs: RecoveryInputs | None = None
        self.step_text = ''
        self._pending: list[Clue] = []
        if reason == 'session_start':
            self._episode = 0
            self.events.clear()

    def freeze(self, now: float) -> None:
        """测谎、失焦暂停：不计时、不检测、不出指令。"""
        self._frozen = True
        if self._phase == 'running':
            self._discard = True     # 暂停会取消正在执行的动作，它的结果不算一次尝试

    def thaw(self, now: float) -> None:
        self._frozen = False
        self._last_now = None
        self.detectors.reset()
        if self.state == 'active' and self._phase != 'running':
            # 不把暂停前的坐标当成当前位置：回到第 0 级重新核实现场
            self._enter_wait('暂停结束，重新核实现场')

    # ---- 线索 ----

    def report(self, clue: Clue) -> None:
        """外部失败分支提交的线索（导航失败、掉出路线）；下一拍 observe 时合并。"""
        if self.state == 'failed':
            return
        self._pending.append(clue)

    def observe(self, inputs: RecoveryInputs) -> None:
        if self._frozen or self.state == 'failed':
            return
        if self._last_now is not None and inputs.now <= self._last_now:
            return                  # 重复或倒退的时钟：不计时、不推进
        dt = 0. if self._last_now is None else inputs.now-self._last_now
        self._last_now = inputs.now
        self._inputs = inputs
        clues = self.detectors.observe(inputs, suppressed=self._phase == 'running')
        clues += self._pending
        self._pending = []
        if self.state == 'probation':
            if inputs.now >= self._probation_until:
                self._succeed(inputs.now)
            elif clues:
                if self._same_place(inputs):
                    self._resume(inputs.now, clues)
                    clues = []
                else:
                    self._succeed(inputs.now)
        if self.state == 'idle' and clues:
            self._start(inputs.now, clues)
            clues = []
        if self.state != 'active':
            return
        if clues:
            self._merge(inputs.now, clues)
        self._elapsed += dt
        self._advance(inputs, dt)
        self._check_failure(inputs.now)

    # ---- 状态流转 ----

    def _event(self, kind: str, now: float, **extra):
        pose = self._inputs.nav_pose if self._inputs is not None else None
        self.events.append({'timestamp': now, 'kind': kind, 'episode': self._episode,
                            'primary': self._primary, 'level': self._level, 'attempts': self._attempts,
                            'elapsed_s': round(self._elapsed, 2),
                            'nav_pose': None if pose is None else {k: pose.get(k) for k in
                                                                   ('platform', 'rope', 'x', 'feet_y', 'grounded')},
                            **extra})

    def _start(self, now, clues):
        self._episode += 1
        self.state = 'active'
        self._clues = {}
        self._elapsed = self._wait = 0.
        self._actions = 0
        self._steps = []
        self._failure = ''
        pose = self._inputs.nav_pose if self._inputs else None
        self._origin = None if pose is None else (float(pose['x']), float(pose['feet_y']))
        for clue in clues:
            self._clues.setdefault(clue.kind, clue)
        self._primary = min(self._clues, key=CLUE_PRIORITY.index)
        self._level = self._attempts = 0
        self._enter_wait(f'{NAMES[self._primary]}：松开按键，等待数据可靠')
        self._event('recovery_started', now, clues=sorted(self._clues, key=CLUE_PRIORITY.index),
                    detail=self._clues[self._primary].detail)

    def _merge(self, now, clues):
        new = [c for c in clues if c.kind not in self._clues]
        for clue in clues:
            if clue.kind in self._clues and clue.kind in ('off_route', 'navigation_failed'):
                self._clues[clue.kind] = clue   # 外部线索带最新的目标点
            self._clues.setdefault(clue.kind, clue)
        if not new:
            return
        best = min(self._clues, key=CLUE_PRIORITY.index)
        self._event('recovery_clue_merged', now, added=[c.kind for c in new])
        if best != self._primary:
            # 更高优先级的线索：从第 0 级执行它的阶梯，但预算、动作数、episode 都继续累计
            self._primary = best
            self._level = self._attempts = 0
            if self._phase == 'running':
                self._discard = True
            else:
                self._enter_wait(f'{NAMES[best]}：等待数据可靠')

    def _resume(self, now, clues):
        """观察期内原地复发：同一次脱困继续，级别接着上次停下的位置。"""
        self.state = 'active'
        for clue in clues:
            self._clues.setdefault(clue.kind, clue)
        best = min(self._clues, key=CLUE_PRIORITY.index)
        if best != self._primary:
            self._primary, self._level, self._attempts = best, 0, 0
        else:
            self._attempts += 1
            self._escalate_if_needed()
        self._probation_until = None
        self._enter_wait(f'{NAMES[self._primary]}再次出现：重新核实现场')
        self._event('recovery_resumed', now, clues=[c.kind for c in clues])

    def _same_place(self, inputs) -> bool:
        pose = inputs.nav_pose
        if pose is None or self._origin is None:
            return True     # 没有可信位置时无法证明“换了地方”，按同一问题处理更保守
        return math.dist((float(pose['x']), float(pose['feet_y'])), self._origin) <= self.p.same_place_px

    def _enter_wait(self, text):
        self._phase = 'wait'
        self._check_since = self._check_pose_t = self._check_deadline = None
        self.step_text = text

    def _data_ok(self, inputs) -> bool:
        if self._primary == 'frame_stale':
            return bool(inputs.frame_fresh)
        return inputs.nav_pose is not None and bool(inputs.frame_fresh)

    def _success(self, inputs) -> bool:
        kind = self._primary
        if kind == 'frame_stale':
            return bool(inputs.frame_fresh)
        if kind == 'pose_lost':
            return inputs.nav_pose is not None
        if not inputs.grounded:
            return False
        pose = inputs.nav_pose
        if kind == 'no_progress' or kind == 'unexpected_rope':
            return True
        if kind == 'navigation_failed':
            target = ladder._target(self._clues[kind].detail)
            if self.plan_exists is None or target is None:
                return True
            return bool(self.plan_exists(pose['platform'], float(pose['x']), target))
        if kind == 'off_route':
            if inputs.on_route is not None:
                return bool(inputs.on_route)
            if inputs.anchor:
                return pose['platform'] == inputs.anchor[0]
            target = ladder._target(self._clues[kind].detail)
            return target is not None and pose['platform'] == target[0]
        return False

    def _advance(self, inputs, dt):
        p = self.p
        now = inputs.now
        if self._phase == 'running':
            return
        if self._phase == 'wait':
            if not self._data_ok(inputs) or (self._primary not in DATA_ONLY and inputs.nav_pose is None):
                self._wait += dt
                self.step_text = self._wait_text()
                return
            self._wait = 0.
            if self._primary in DATA_ONLY:
                self._begin_check(now, '数据已恢复，核验中')
            else:
                self._phase = 'ready'
                if self._level == 0:
                    self._level = 1
        if self._phase == 'settle':
            settle = p.verify_settle_s
            if p.verify_settle_return_s > 0 and self._quick_return(inputs):
                settle = min(settle, p.verify_settle_return_s)
            if now-self._result_ts >= settle:
                self._begin_check(now, '动作结束，核验中', after_action=True)
            else:
                return
        if self._phase == 'check':
            self._check(inputs)

    def _wait_text(self):
        if self._primary == 'frame_stale':
            return '正在等待截图与感知恢复'
        return '正在等待小地图定位恢复'

    def _begin_check(self, now, text, *, after_action=False):
        self._phase = 'check'
        self._check_since = self._check_pose_t = None
        self._first_fresh_on_route = None
        self._immobile_checked = not after_action
        self._check_deadline = now+self.p.verify_timeout_s
        # 刚结束的动作自己已报失败：新鲜观测迟迟不满足成功条件时，不必等满 verify_timeout_s
        failed = after_action and self._result is not None and not self._result.get('ok')
        self._fail_fast_at = now+self.p.verify_fail_fast_s if failed else None
        self.step_text = text

    def _check_immobile(self, inputs, now) -> bool:
        """墓碑/未知弹窗锁死快停：无法攻击且连续 2 次实际脱困尝试坐标纹丝不动（<3px），立即失败告警。"""
        if self._immobile_checked:
            return False
        pose = inputs.nav_pose
        if pose is None:
            return False
        self._immobile_checked = True
        reason = (self._result or {}).get('reason', '')
        if reason == 'no_room' or self._pose_before_action is None:
            return False
        cant_atk = bool(inputs.cannot_attack or (inputs.self_brief or {}).get('position') == 'unusable')
        moved = math.dist((float(pose['x']), float(pose['feet_y'])), self._pose_before_action)
        if cant_atk and moved < 3.0:
            self._immobile_attempts += 1
            if self._immobile_attempts >= 2:
                self._fail(now, '疑似角色阵亡（飘墓碑）或未知弹窗锁死：无法攻击且连续 2 次脱困尝试无位移，已紧急停机',
                           immobile=True)
                return True
        else:
            self._immobile_attempts = 0
        return False

    def _check(self, inputs):
        """成功条件需要在动作之后的新鲜数据上连续成立 verify_hold_s；旧帧重复出现不推进计时。"""
        now = inputs.now
        stamp = inputs.pose_t if self._primary != 'frame_stale' else now
        fresh = stamp is not None and (self._result_ts is None or stamp > self._result_ts)
        if fresh and self._first_fresh_on_route is None:
            self._first_fresh_on_route = bool(inputs.on_route is True and inputs.grounded)
        if fresh and self._check_immobile(inputs, now):
            return
        if fresh and self._success(inputs):
            if self._check_since is None:
                self._check_since = stamp
            elif stamp-self._check_since >= self._hold_s(inputs):
                self._verified(now)
                return
        elif not fresh and self._primary != 'frame_stale' and inputs.nav_pose is not None:
            pass       # 同一帧重复：既不推进也不打断
        else:
            self._check_since = None
        fail_fast = (self._fail_fast_at is not None and now >= self._fail_fast_at
                     and self._check_since is None)
        if now >= self._check_deadline or fail_fast:
            self._record_step({'verified': False})
            self._event('recovery_step_result', now, verified=False)
            self._attempts += 1
            self._escalate_if_needed()
            self._enter_wait(f'{NAMES[self._primary]}：核验未通过，准备下一次尝试')

    def _hold_s(self, inputs):
        """定点掉台且导航已报成功：回到定点平台就尽快交还战斗（站着核验期间不攻击）。"""
        quick = self.p.verify_hold_return_s
        if quick > 0 and self._quick_return(inputs):
            return min(quick, self.p.verify_hold_s)
        return self.p.verify_hold_s

    def _quick_return(self, inputs) -> bool:
        """掉台回位或导航失败恢复：导航已报成功，且新鲜画面确认已回到定点平台或巡逻路线平台上，
        立即以极短窗口（0.05s）交还战斗，避免站着发呆 2s 挨远程怪打。"""
        pose = inputs.nav_pose or {}
        on_anchor = bool(inputs.anchor and pose.get('platform') == inputs.anchor[0])
        on_route = bool(inputs.on_route is True and inputs.grounded
                        and (self._phase == 'settle' or self._first_fresh_on_route is True))
        return bool(self._primary in ('off_route', 'navigation_failed') and (on_anchor or on_route)
                    and self._result is not None and self._result.get('ok'))

    def _escalate_if_needed(self):
        if self._primary in DATA_ONLY:
            return
        if self._attempts >= self.p.level_attempts:
            self._level += 1
            self._attempts = 0

    def _verified(self, now):
        self._record_step({'verified': True})
        kind = self._primary
        self._event('recovery_step_result', now, verified=True)
        if kind in NO_PROBATION:
            self._succeed(now)
        else:
            self.state = 'probation'
            self._phase = None
            self._probation_until = now+self.p.probation_s
            self.step_text = '已交回原任务，观察中'
            self._event('recovery_handback', now)

    def _succeed(self, now):
        self._event('recovery_succeeded', now, steps=list(self._steps))
        self.state = 'idle'
        self._phase = None
        self._clues = {}
        self._probation_until = None
        self.step_text = ''
        self.detectors.reset()

    def _record_step(self, extra):
        if self._steps:
            self._steps[-1].update(extra)

    def _check_failure(self, now):
        if self.state != 'active':
            return
        p = self.p
        reason = None
        if self._elapsed >= p.episode_budget_s:
            reason = f'{NAMES[self._primary]}：脱困总预算 {p.episode_budget_s:.0f} 秒已用完'
        elif self._wait >= p.wait_cap_s:
            reason = f'{self._wait_text()}超过 {p.wait_cap_s:.0f} 秒，仍没有可靠数据'
        elif self._actions >= p.max_actions and self._phase == 'wait':
            reason = f'{NAMES[self._primary]}：已执行 {self._actions} 个脱困动作仍未恢复'
        elif (self._primary not in DATA_ONLY and self._level > len(ladder.levels(self._mode(), self._primary))
              and self._phase in ('wait', 'ready')):
            n = len(ladder.levels(self._mode(), self._primary))
            reason = f'{NAMES[self._primary]}：{n} 级恢复共 {len(self._steps)} 次尝试均未成功'
        if reason:
            self._fail(now, reason)

    def _mode(self):
        return self._inputs.mode if self._inputs is not None else 'patrol'

    def _fail(self, now, reason, *, immobile: bool = False):
        self.state = 'failed'
        self._phase = None
        self._failure = reason
        self.immobile_alert = bool(immobile)
        self.step_text = '脱困失败，已停止'
        first = min(self._clues.values(), key=lambda c: c.ts) if self._clues else None
        self._event('recovery_failed', now, failure=reason, first_clue=None if first is None else first.kind,
                    immobile=bool(immobile), steps=list(self._steps))

    # ---- 指令 ----

    def next_command(self, now: float):
        """本拍要执行的脱困动作；等待或核验期间返回 ``None``。"""
        if self.state != 'active' or self._frozen or self._phase != 'ready' or self._inputs is None:
            return None
        inputs = self._inputs
        if inputs.nav_pose is None:
            self._enter_wait(self._wait_text())
            return None
        mode = self._mode()
        names = ladder.levels(mode, self._primary)
        while self._level <= len(names):
            command = ladder.build(mode, self._primary, self._level, inputs,
                                   self._clues[self._primary].detail, self.p, self.nearest_route_point)
            if command is not None:
                break
            # 该级在当前现场不适用（例如没有可下跳的边、没有路线点）：直接升级
            self._event('recovery_step', now, skipped=names[self._level-1])
            self._level += 1
            self._attempts = 0
        else:
            self._check_failure(now)
            return None
        self._phase = 'running'
        self._command = command
        self._actions += 1
        self._discard = False
        pose = inputs.nav_pose
        self._pose_before_action = (float(pose['x']), float(pose['feet_y'])) if pose is not None else None
        self._steps.append({'level': self._level, 'attempt': self._attempts+1, 'command': command.brief(),
                            'started': round(now, 3)})
        self.step_text = command.note
        self._event('recovery_step', now, command=command.brief())
        return command

    def on_action_result(self, result: dict, now: float) -> None:
        if self.state != 'active' or self._phase != 'running':
            return
        brief = {'ok': bool(result.get('ok')), 'reason': str(result.get('reason', ''))[:120]}
        self._result = brief
        self._result_ts = now
        self._record_step({'result': brief})
        self._event('recovery_step_result', now, result=brief)
        if self._discard:
            # 动作被暂停或更高优先级线索打断：不算一次尝试，重新核实现场
            self._discard = False
            self._actions -= 1
            if self._steps:
                self._steps[-1]['discarded'] = True
            self._enter_wait('动作被打断，重新核实现场')
            return
        # 动作返回成功也不代表脱困成功：必须等新鲜观测核验
        self._phase = 'settle'
        self.step_text = '动作结束，等待画面稳定'

    # ---- 状态 ----

    @property
    def primary(self):
        return self._primary

    def status(self) -> RecoveryStatus:
        return RecoveryStatus(self.state, self._episode, tuple(sorted(self._clues, key=CLUE_PRIORITY.index)),
                              self._primary if self.state != 'idle' else None, self._level, self._attempts,
                              self._actions, self._elapsed, self._wait, self.p.episode_budget_s,
                              self.step_text, self._result, self._failure)
