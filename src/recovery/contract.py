"""统一脱困的数据契约与配置（06B §3、§11）。

只依赖标准库；``src/recovery`` 与 ``src/player`` 互不导入，两边各有自己的契约。
"""

from __future__ import annotations

import math
from dataclasses import MISSING, dataclass, field, fields

# 线索优先级从高到低（06B §3.1）：数据都不可靠时一切动作都是盲动，所以断流/丢定位最高
CLUE_PRIORITY = ('frame_stale', 'pose_lost', 'unexpected_rope', 'off_route', 'navigation_failed',
                 'no_progress')
DATA_ONLY = ('frame_stale', 'pose_lost')            # 只允许第 0 级等待
NO_PROBATION = ('off_route', 'unexpected_rope')     # 核验通过就是问题本身消失，不需要观察期
MODES = ('stationary', 'patrol')
STATES = ('idle', 'active', 'probation', 'failed')
COMMANDS = ('navigate', 'walk', 'step_back', 'hop', 'descend', 'rope_exit', 'rope_side_jump',
            'rope_slide')


def finite(*values) -> bool:
    return all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in values)


@dataclass(frozen=True)
class Clue:
    kind: str
    ts: float
    detail: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.kind not in CLUE_PRIORITY:
            raise ValueError(f'未知脱困线索：{self.kind!r}')
        if not finite(self.ts):
            raise ValueError('线索时间必须是有限数')
        if not isinstance(self.detail, dict):
            raise ValueError('线索 detail 必须是字典')

    @property
    def rank(self) -> int:
        return CLUE_PRIORITY.index(self.kind)


def valid_nav_pose(pose) -> bool:
    """可信小地图位置：字典且 x/feet_y/t 都是有限数。"""
    return (isinstance(pose, dict) and finite(pose.get('x'), pose.get('feet_y'))
            and finite(pose.get('t', pose.get('timestamp'))))


@dataclass(frozen=True)
class RecoveryInputs:
    """每拍输入（06B §3.2）。``facing``、``goal`` 是本实现补充的字段：
    小步后退要反着最近的朝向走；无进展时第 3 级要回到原动作的目标。"""
    now: float
    mode: str
    frame_fresh: bool
    nav_pose: dict | None
    moving_action: bool
    progress_ts: float
    climbing_expected: bool
    anchor: tuple | None = None
    on_route: bool | None = None
    self_brief: dict | None = None
    facing: str | None = None
    goal: tuple | None = None
    cannot_attack: bool = False

    def __post_init__(self):
        if not finite(self.now, self.progress_ts):
            raise ValueError('脱困输入的时间必须是有限数')
        if self.mode not in MODES:
            raise ValueError(f'未知脱困模式：{self.mode!r}')
        if self.nav_pose is not None and not valid_nav_pose(self.nav_pose):
            # 失败关闭：坐标不完整的定位一律视为“没有可信定位”
            object.__setattr__(self, 'nav_pose', None)

    @property
    def pose_t(self):
        if self.nav_pose is None:
            return None
        return float(self.nav_pose.get('t', self.nav_pose.get('timestamp')))

    @property
    def grounded(self) -> bool:
        p = self.nav_pose
        return bool(p is not None and p.get('grounded') is True and isinstance(p.get('platform'), int)
                    and p.get('rope') is None)


@dataclass(frozen=True)
class RecoveryCommand:
    kind: str
    platform_id: int | None = None
    x: float | None = None
    params: tuple = ()
    timeout_s: float = 10.
    level: int = 0
    note: str = ''

    def __post_init__(self):
        if self.kind not in COMMANDS:
            raise ValueError(f'未知脱困动作：{self.kind!r}')
        if not finite(self.timeout_s) or self.timeout_s <= 0:
            raise ValueError('脱困动作超时必须是正数')
        if self.kind in ('navigate', 'walk') and (not isinstance(self.platform_id, int) or not finite(self.x)):
            raise ValueError('导航/行走动作必须带平台与 x')

    def param(self, key, default=None):
        return dict(self.params).get(key, default)

    def brief(self) -> dict:
        return {'kind': self.kind, 'platform_id': self.platform_id,
                'x': None if self.x is None else round(self.x, 1), 'params': dict(self.params),
                'level': self.level, 'note': self.note}


@dataclass(frozen=True)
class RecoveryStatus:
    state: str = 'idle'
    episode: int = 0
    clues: tuple = ()
    primary: str | None = None
    level: int = 0
    attempts: int = 0
    actions_used: int = 0
    elapsed_s: float = 0.
    wait_s: float = 0.
    budget_s: float = 0.
    step_text: str = ''
    last_result: dict | None = None
    failure: str = ''

    def brief(self) -> dict:
        return {'state': self.state, 'episode': self.episode, 'clues': list(self.clues),
                'primary': self.primary, 'level': self.level, 'attempts': self.attempts,
                'actions_used': self.actions_used, 'elapsed_s': round(self.elapsed_s, 2),
                'wait_s': round(self.wait_s, 2), 'budget_s': self.budget_s,
                'step_text': self.step_text, 'last_result': self.last_result, 'failure': self.failure}


@dataclass(frozen=True)
class RecoveryParams:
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
    clear_mobs_s: float
    # 动作已报失败、新鲜观测也不满足成功条件时，只等这么久就进入下一次尝试（不再空等 verify_timeout_s）
    verify_fail_fast_s: float = 1.0
    # 定点掉台：导航已报成功、新鲜定位就在定点平台上时只核验这么久（0=沿用 verify_hold_s）。
    # 10-31 实测：回到 P18 边缘后原地不攻击核验 2s，被身边的怪打飞又掉回 P20
    verify_hold_return_s: float = 0.
    # 同一情形下动作结束后等画面稳定的时长（0=沿用 verify_settle_s）。导航自己已确认落地站稳 0.3s，
    # 10-31 实测 P11 下跳落在 5 只怪中间，settle 0.3s + 核验 0.3s 站着不出手，被推到离 P18 右端 42px
    verify_settle_return_s: float = 0.

    @classmethod
    def from_cfg(cls, cfg: dict) -> 'RecoveryParams':
        section = cfg.get('recovery') if isinstance(cfg, dict) else None
        if not isinstance(section, dict):
            raise ValueError('缺少配置段 recovery')
        values = {}
        for f in fields(cls):
            if f.name not in section:
                if f.default is not MISSING:
                    continue
                raise ValueError(f'缺少配置项 recovery.{f.name}')
            raw = section[f.name]
            if isinstance(raw, bool) or not finite(raw) or raw <= 0:
                raise ValueError(f'配置项 recovery.{f.name} 必须是正的有限数')
            if f.type == 'int' or f.type is int:
                if raw != int(raw):
                    raise ValueError(f'配置项 recovery.{f.name} 必须是整数')
                raw = int(raw)
            values[f.name] = raw if isinstance(raw, int) and f.type in ('int', int) else float(raw)
        params = cls(**values)
        if params.verify_hold_s > params.verify_timeout_s:
            raise ValueError('配置项 recovery.verify_hold_s 不能大于 verify_timeout_s')
        if params.wait_cap_s > params.episode_budget_s:
            raise ValueError('配置项 recovery.wait_cap_s 不能大于 episode_budget_s')
        return params
