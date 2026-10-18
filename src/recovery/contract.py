"""统一脱困模块的数据契约；只依赖标准库，供战斗循环与调度器共用。

所有数据类不可变，构造时校验不变量。字段语义与取值范围以 06B §3 为准。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

CLUE_KINDS = ('frame_stale', 'pose_lost', 'unexpected_rope', 'off_route',
              'navigation_failed', 'no_progress')
# 线索优先级（高 → 低）：用于在同一次脱困里决定主线索
CLUE_PRIORITY = ('frame_stale', 'pose_lost', 'unexpected_rope', 'off_route',
                 'navigation_failed', 'no_progress')
INPUT_MODES = ('stationary', 'patrol')
STATES = ('idle', 'active', 'probation', 'failed')
COMMAND_KINDS = ('navigate', 'walk', 'step_back', 'hop', 'descend',
                 'rope_exit', 'rope_side_jump', 'rope_slide')


def _finite(value, label: str, *, positive: bool = False) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f'{label}必须是实数') from None
    if not math.isfinite(number):
        raise ValueError(f'{label}必须是有限数')
    if positive and number <= 0:
        raise ValueError(f'{label}必须为正数')
    return number


def _count(value, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f'{label}必须是非负整数')
    return value


@dataclass(frozen=True)
class Clue:
    """一条异常线索：各检测分支只提交线索，由脱困模块统一决定后续动作。"""

    kind: str
    ts: float
    detail: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.kind not in CLUE_KINDS:
            raise ValueError(f'未知的线索类型: {self.kind!r}，必须是 {CLUE_KINDS} 之一')
        object.__setattr__(self, 'ts', _finite(self.ts, '线索时间戳'))
        if not isinstance(self.detail, dict):
            raise ValueError('线索 detail 必须是字典')

    def brief(self) -> dict:
        return {'kind': self.kind, 'ts': round(self.ts, 3), 'detail': dict(self.detail)}


@dataclass(frozen=True)
class RecoveryInputs:
    """战斗循环每拍构造的输入；脱困模块不读任何全局状态。"""

    now: float
    mode: str                     # 'stationary' 定点会话（_anchor 非空）；'patrol' 其余策略
    frame_fresh: bool             # 感知快照新鲜、无错误、在 stale_s 内
    nav_pose: dict | None = None  # 可信小地图位置；不可信为 None
    moving_action: bool = False   # 正在执行 walk/navigate，或巡逻 APPROACH
    progress_ts: float = 0.0      # 最近一次进展时间（与 _stuck_elapsed 同口径）
    climbing_expected: bool = False   # 当前动作是 navigate，或 up/down 键按下
    anchor: tuple | None = None   # 定点 (platform_id, x, tolerance_px)
    on_route: bool | None = None  # 有路线时是否在路线平台上；无路线为 None
    self_brief: dict | None = None    # perception['self']，仅写诊断，不参与判断

    def __post_init__(self):
        object.__setattr__(self, 'now', _finite(self.now, '脱困输入时间戳'))
        if self.mode not in INPUT_MODES:
            raise ValueError(f'未知的脱困模式: {self.mode!r}，必须是 {INPUT_MODES} 之一')
        for name in ('frame_fresh', 'moving_action', 'climbing_expected'):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f'脱困输入 {name} 必须是布尔值')
        if self.nav_pose is not None and not isinstance(self.nav_pose, dict):
            raise ValueError('脱困输入 nav_pose 必须是字典或 None')
        object.__setattr__(self, 'progress_ts', _finite(self.progress_ts, '进展时间戳'))
        if self.on_route is not None and not isinstance(self.on_route, bool):
            raise ValueError('脱困输入 on_route 必须是布尔值或 None')
        if self.self_brief is not None and not isinstance(self.self_brief, dict):
            raise ValueError('脱困输入 self_brief 必须是字典或 None')
        if self.anchor is not None:
            try:
                platform_id, x, tolerance = self.anchor
            except (TypeError, ValueError):
                raise ValueError('定点锚点必须是 (platform_id, x, tolerance_px)') from None
            if not isinstance(platform_id, int) or isinstance(platform_id, bool):
                raise ValueError('定点锚点里的平台编号必须是整数')
            _finite(x, '定点锚点 x')
            if _finite(tolerance, '定点锚点容差') < 0:
                raise ValueError('定点锚点容差不能为负')


@dataclass(frozen=True)
class RecoveryCommand:
    """脱困动作指令；由 ``next_command`` 给出，由动作线程执行。"""

    kind: str
    platform_id: int | None = None
    x: float | None = None
    params: tuple = ()           # 例如 (('direction', 'left'), ('ms', 400))
    timeout_s: float = 10.
    level: int = 0
    note: str = ''

    def __post_init__(self):
        if self.kind not in COMMAND_KINDS:
            raise ValueError(f'未知的脱困动作: {self.kind!r}，必须是 {COMMAND_KINDS} 之一')
        if self.platform_id is not None and (not isinstance(self.platform_id, int)
                                             or isinstance(self.platform_id, bool)):
            raise ValueError('脱困动作的平台编号必须是整数或 None')
        if self.x is not None:
            object.__setattr__(self, 'x', _finite(self.x, '脱困动作目标 x'))
        if not isinstance(self.params, tuple):
            raise ValueError('脱困动作参数必须是元组')
        for row in self.params:
            if not isinstance(row, (tuple, list)) or len(row) != 2:
                raise ValueError('脱困动作参数必须是 (键, 值) 对')
        object.__setattr__(self, 'timeout_s', _finite(self.timeout_s, '脱困动作超时', positive=True))
        if not isinstance(self.level, int) or isinstance(self.level, bool) or self.level < 0:
            raise ValueError('脱困动作级别必须是非负整数')
        if not isinstance(self.note, str):
            raise ValueError('脱困动作说明必须是字符串')

    def brief(self) -> dict:
        return {'kind': self.kind, 'platform_id': self.platform_id,
                'x': None if self.x is None else round(self.x, 1),
                'params': [list(row) for row in self.params],
                'timeout_s': round(self.timeout_s, 3), 'level': self.level, 'note': self.note}


@dataclass(frozen=True)
class RecoveryStatus:
    """``RecoverySupervisor.status()`` 的返回值；UI 与诊断只读。"""

    state: str = 'idle'
    episode: int = 0
    clues: tuple = ()
    primary: str = ''
    level: int = 0
    attempts: int = 0
    actions_used: int = 0
    elapsed_s: float = 0.0
    wait_s: float = 0.0
    budget_s: float = 0.0
    step_text: str = '正常运行'
    last_result: str = ''
    failure: str = ''

    def __post_init__(self):
        if self.state not in STATES:
            raise ValueError(f'未知的脱困状态: {self.state!r}，必须是 {STATES} 之一')
        if not isinstance(self.clues, tuple):
            raise ValueError('脱困状态的线索列表必须是元组')
        for kind in self.clues:
            if kind not in CLUE_KINDS:
                raise ValueError(f'脱困状态里出现未知线索: {kind!r}')
        if self.primary and self.primary not in CLUE_KINDS:
            raise ValueError(f'脱困状态的主线索未知: {self.primary!r}')
        for name in ('episode', 'level', 'attempts', 'actions_used'):
            _count(getattr(self, name), f'脱困状态 {name}')
        for name in ('elapsed_s', 'wait_s', 'budget_s'):
            if _finite(getattr(self, name), f'脱困状态 {name}') < 0:
                raise ValueError(f'脱困状态 {name} 不能为负')
        for name in ('step_text', 'last_result', 'failure'):
            if not isinstance(getattr(self, name), str):
                raise ValueError(f'脱困状态 {name} 必须是字符串')

    def brief(self) -> dict:
        return {'state': self.state, 'episode': self.episode, 'clues': list(self.clues),
                'primary': self.primary, 'level': self.level, 'attempts': self.attempts,
                'actions_used': self.actions_used, 'elapsed_s': round(self.elapsed_s, 2),
                'wait_s': round(self.wait_s, 2), 'budget_s': round(self.budget_s, 2),
                'step_text': self.step_text, 'last_result': self.last_result,
                'failure': self.failure}
