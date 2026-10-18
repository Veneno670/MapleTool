"""唯一脱困状态机：接管、预算、核实、成功/失败。

阶段说明：P1 只完成接口、配置解析与接线，``observe`` 恒定返回 ``idle``、``next_command``
恒定返回 ``None``（即“永不接管”）。线索检测、分级动作、核验与预算在 P3 按 06B §4~§7 实现。
本类是纯逻辑对象：不建线程、不直接按键、不读全局状态。
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

from src.recovery.contract import (CLUE_PRIORITY, Clue, RecoveryCommand, RecoveryInputs,
                                   RecoveryStatus)

_FLOAT_KEYS = (
    ('frame_stale_s', True),
    ('pose_lost_s', True),
    ('no_progress_s', True),
    ('unexpected_rope_s', True),
    ('verify_settle_s', False),
    ('verify_hold_s', True),
    ('verify_timeout_s', True),
    ('probation_s', False),
    ('same_place_px', False),
    ('episode_budget_s', True),
    ('wait_cap_s', True),
    ('step_back_ms', True),
    ('hop_ms', True),
    ('action_timeout_s', True),
)
_INT_KEYS = (
    ('level_attempts', 1),
    ('max_actions', 1),
)


def _number(seg: dict, key: str, *, positive: bool) -> float:
    if key not in seg:
        raise ValueError(f'缺少配置项 recovery.{key}')
    try:
        value = float(seg[key])
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f'配置项 recovery.{key} 必须是实数') from None
    if not math.isfinite(value):
        raise ValueError(f'配置项 recovery.{key} 必须是有限数')
    if positive and value <= 0:
        raise ValueError(f'配置项 recovery.{key} 必须大于 0')
    if value < 0:
        raise ValueError(f'配置项 recovery.{key} 不能为负')
    return value


def _integer(seg: dict, key: str, *, lo: int) -> int:
    value = _number(seg, key, positive=False)
    if value != int(value):
        raise ValueError(f'配置项 recovery.{key} 必须是整数')
    if int(value) < lo:
        raise ValueError(f'配置项 recovery.{key} 不能小于 {lo}')
    return int(value)


@dataclass(frozen=True)
class RecoveryParams:
    """``recovery`` 段的解析结果；构造时一次性校验，非法值立即抛错。"""

    frame_stale_s: float
    pose_lost_s: float
    no_progress_s: float
    unexpected_rope_s: float
    verify_settle_s: float
    verify_hold_s: float
    verify_timeout_s: float
    probation_s: float
    same_place_px: float
    episode_budget_s: float
    wait_cap_s: float
    level_attempts: int
    max_actions: int
    step_back_ms: float
    hop_ms: float
    action_timeout_s: float

    @classmethod
    def from_cfg(cls, seg: dict | None) -> 'RecoveryParams':
        seg = dict(seg or {})
        values: dict[str, object] = {}
        for key, positive in _FLOAT_KEYS:
            values[key] = _number(seg, key, positive=positive)
        for key, lo in _INT_KEYS:
            values[key] = _integer(seg, key, lo=lo)
        if values['wait_cap_s'] > values['episode_budget_s']:
            raise ValueError('配置项 recovery.wait_cap_s 不能大于 episode_budget_s')
        return cls(**values)


class RecoverySupervisor:
    """脱困过程的唯一入口；调度器只通过它观察线索、取指令、交回结果。"""

    def __init__(self, cfg: dict, *, plan_exists=None, nearest_route_point=None):
        self.params = RecoveryParams.from_cfg((cfg or {}).get('recovery'))
        self.plan_exists = plan_exists
        self.nearest_route_point = nearest_route_point
        self.events: deque = deque(maxlen=200)
        self._state = 'idle'
        self._status = RecoveryStatus(state='idle', budget_s=self.params.episode_budget_s,
                                      step_text='正常运行')
        self._inputs: RecoveryInputs | None = None
        self._frozen = False

    # ---- 查询 ----
    @property
    def state(self) -> str:
        return self._state

    def status(self) -> RecoveryStatus:
        return self._status

    # ---- 输入 ----
    def observe(self, inputs: RecoveryInputs) -> str:
        """每拍调用一次；返回当前状态。P1 恒定 idle（不产生任何线索、不接管）。"""
        if not isinstance(inputs, RecoveryInputs):
            raise ValueError('RecoverySupervisor.observe 需要 RecoveryInputs')
        if self._frozen:
            return self._state
        self._inputs = inputs
        self._status = RecoveryStatus(state=self._state, episode=self._status.episode,
                                      clues=self._status.clues, primary=self._status.primary,
                                      level=self._status.level, attempts=self._status.attempts,
                                      actions_used=self._status.actions_used,
                                      elapsed_s=self._status.elapsed_s,
                                      wait_s=self._status.wait_s,
                                      budget_s=self.params.episode_budget_s,
                                      step_text=self._status.step_text,
                                      last_result=self._status.last_result,
                                      failure=self._status.failure)
        return self._state

    def report(self, clue: Clue) -> None:
        """导航失败、掉落等外部分支提交线索；P1 只做类型校验，合并逻辑在 P3 实现。"""
        if not isinstance(clue, Clue):
            raise ValueError('RecoverySupervisor.report 需要 Clue')

    def next_command(self, now: float) -> RecoveryCommand | None:
        """本拍要执行的动作；``None`` 表示“只等待”（第 0 级或核验等待）。P1 恒定 None。"""
        if not math.isfinite(float(now)):
            raise ValueError('脱困指令时间戳必须是有限数')
        return None

    def on_action_result(self, result: dict, now: float) -> None:
        """动作线程回收后交回结果；P1 只校验参数类型。"""
        if not isinstance(result, dict):
            raise ValueError('脱困动作结果必须是字典')
        if not math.isfinite(float(now)):
            raise ValueError('脱困动作结果时间戳必须是有限数')

    # ---- 生命周期 ----
    def freeze(self, now: float) -> None:
        """测谎/失焦暂停：冻结期间不计时、不检测、不出指令。"""
        if not math.isfinite(float(now)):
            raise ValueError('冻结时间戳必须是有限数')
        self._frozen = True

    def thaw(self, now: float) -> None:
        if not math.isfinite(float(now)):
            raise ValueError('解冻时间戳必须是有限数')
        self._frozen = False

    def reset(self, reason: str) -> None:
        """会话开始/停止：清空一切，停止后的结果不能重新启动会话。"""
        self._state = 'idle'
        self._inputs = None
        self._frozen = False
        self._status = RecoveryStatus(state='idle', budget_s=self.params.episode_budget_s,
                                      step_text='正常运行')
        self.events.clear()

    # ---- 诊断 ----
    @staticmethod
    def priority(kind: str) -> int:
        """线索优先级序号（越小越优先），供 P3 合并线索与诊断排序使用。"""
        return CLUE_PRIORITY.index(kind) if kind in CLUE_PRIORITY else len(CLUE_PRIORITY)
