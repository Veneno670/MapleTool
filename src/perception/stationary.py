"""定点模式的位置维持（docs/design/02A_定点模式人物识别重构开发方案.md）。

身份、位置与攻击许可分别表达：

- ``visual_confirmed`` 只来自强身份证据（整牌姓名 + 联合确认）并刷新 ``last_identity_ts``；
  预测、颜色、弱局部匹配都不刷新身份时间。
- ``position_usable`` 只来自同帧可信黄点、平台/比例一致与背景位移约束，并刷新
  ``last_constraint_ts``；黄点仍然存在不等于屏幕坐标可靠。
- 攻击许可仍由战斗层结合朝向、目标新鲜度、技能与安全门禁计算，本模块不输出
  ``can_attack``，也不把预测改写成“直接看见”。

遮挡期间按 ``St = S0 + (Wt - W0) / k + B0t`` 维持屏幕位置（02A §6.1）：
自己屏幕位置的误差只来自视觉锚点标定、小地图量化、比例标定与背景位移残差；
角色世界坐标的量化误差在投影时与自己共享，不重复计入（02A §9.1）。

调用方传入的 ``image`` 必须是本帧独占的只读画面（``FrameObservation`` 已复制），
本模块滚动保存它作为下一次背景位移的参考。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from src.perception.continuity import scene_shift

MODES = ('uninitialized', 'observed', 'estimated', 'uncertain', 'lost')
IDENTITY_STATUS = ('unknown', 'locked', 'ambiguous')
# 联合同帧身份确认后的两种强证据标签（player.PlayerDetector 输出）。
STRONG_IDENTITY = ('labels_confirmed', 'motion_consistent')
MOVING_KEYS = frozenset({'left', 'right', 'up', 'down', 'jump'})
_SOURCES = ('visual', 'minimap_scene', 'none')
# 仍处于定点上下文（尚未退出定点/会话）的观测原因：只有这些原因才由本模块仲裁。
CONTEXT_REASONS = ('', 'worker', 'pose')
_CLUSTER_PX = 12.        # 跳变/冲突候选的同一位置半径（像素）
_STEP_ERROR_PX = .05     # 单次滚动积分本身的误差下限（Lucas-Kanade 亚像素量化，像素）


def in_stationary_context(reason: str = '') -> bool:
    """本帧是否仍处于定点上下文（未被会话结束/退出定点打断）。"""
    return reason in CONTEXT_REASONS


def finite_pair(value):
    """把二元坐标转为有限浮点；不可用时返回 None（不做任何隐式修正）。"""
    try:
        x, y = (float(v) for v in value)
    except (TypeError, ValueError, OverflowError):
        return None
    return (x, y) if math.isfinite(x) and math.isfinite(y) else None


def _positive(cfg, name, default):
    try:
        value = float(cfg.get(name, default))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f'perception.player.stationary_tracking.{name} 必须是数值') from exc
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f'perception.player.stationary_tracking.{name} 必须为有限正数')
    return value


def _ratio(cfg, name, default):
    value = _positive(cfg, name, default)
    if value > 1:
        raise ValueError(f'perception.player.stationary_tracking.{name} 必须在 (0, 1] 内')
    return value


def _count(cfg, name, default):
    value = _positive(cfg, name, default)
    if value != int(value):
        raise ValueError(f'perception.player.stationary_tracking.{name} 必须是整数')
    return int(value)


@dataclass(frozen=True)
class StationaryParams:
    """定点位置维持参数；启用时误差上限/校准必须显式给出（缺省不得默默放开容差）。"""

    enabled: bool = False
    min_dot_confidence: float = .7          # 复用自身黄点置信门限（0~1）
    max_constraint_age_s: float = .5        # 完整位置约束的最长有效期（秒）
    max_position_error_px: float = 20.      # 位置误差半宽上限（屏幕像素）
    actor_margin_px: float = 14.            # 他人排他区域的基础余量（屏幕像素）
    scene_residual_px: float = .5           # 单次背景位移残差的误差下限（屏幕像素）
    anchor_error_px: float = 3.             # 视觉锚点（脚底）标定误差（屏幕像素）
    scale_error_ratio: float = .02          # 世界/屏幕比例标定的相对误差上界
    quantum_error_px: float = 8.            # 缺少地图步长时的小地图半像素量化上界（屏幕像素）
    max_world_jump_px: float = 24.          # 同平台内相对锚点允许的最大位移（世界像素）
    min_actor_confidence: float = .5        # 他人点位最低置信（0~1）
    min_scene_features: int = 12            # 背景光流最少有效特征点数
    jump_confirm_frames: int = 2            # 世界位置跳变后连续多少帧一致才重设参考
    conflict_frames: int = 2                # 强视觉与预测矛盾后连续多少帧一致才重建锚点
    anchor_forget_s: float = 10.          # 完整约束缺失超过此时长即清除锚点（会话结束/长时间离开定点）

    @classmethod
    def from_cfg(cls, cfg: dict | None) -> 'StationaryParams':
        cfg = dict(cfg or {})
        enabled = bool(cfg.get('enabled', False))
        required = ('max_position_error_px', 'actor_margin_px', 'scene_residual_px', 'anchor_error_px')
        if enabled:
            missing = [name for name in required if cfg.get(name) is None]
            if missing:
                raise ValueError('perception.player.stationary_tracking 启用时缺少误差上限/校准: '
                                 + ', '.join(missing))
        return cls(
            enabled=enabled,
            min_dot_confidence=_ratio(cfg, 'min_dot_confidence', .7),
            max_constraint_age_s=_positive(cfg, 'max_constraint_age_s', .5),
            max_position_error_px=_positive(cfg, 'max_position_error_px', 20.),
            actor_margin_px=_positive(cfg, 'actor_margin_px', 14.),
            scene_residual_px=_positive(cfg, 'scene_residual_px', .5),
            anchor_error_px=_positive(cfg, 'anchor_error_px', 3.),
            scale_error_ratio=_positive(cfg, 'scale_error_ratio', .02),
            quantum_error_px=_positive(cfg, 'quantum_error_px', 8.),
            max_world_jump_px=_positive(cfg, 'max_world_jump_px', 24.),
            min_actor_confidence=_ratio(cfg, 'min_actor_confidence', .5),
            min_scene_features=_count(cfg, 'min_scene_features', 12),
            jump_confirm_frames=_count(cfg, 'jump_confirm_frames', 2),
            conflict_frames=_count(cfg, 'conflict_frames', 2),
            anchor_forget_s=_positive(cfg, 'anchor_forget_s', 10.),
        )


@dataclass(frozen=True)
class StationaryPlayerState:
    """定点位置状态；对外不可用时坐标一律为 None（旧锚点只在模块内部保留）。"""

    mode: str = 'uninitialized'
    identity_status: str = 'unknown'
    visual_confirmed: bool = False
    position_usable: bool = False
    feet_screen: tuple[float, float] | None = None
    feet_world: tuple[float, float] | None = None
    error_screen: tuple[float, float] | None = None
    source: str = 'none'
    last_identity_ts: float | None = None
    last_constraint_ts: float | None = None
    frame_id: int = 0
    timestamp: float = 0.
    reason: str = ''
    anchor_ts: float | None = None
    actor_count: int = 0

    def __post_init__(self):
        if self.mode not in MODES:
            raise ValueError(f'未知定点状态: {self.mode!r}')
        if self.identity_status not in IDENTITY_STATUS:
            raise ValueError(f'未知身份状态: {self.identity_status!r}')
        if self.source not in _SOURCES:
            raise ValueError(f'未知位置来源: {self.source!r}')
        if not math.isfinite(float(self.timestamp)):
            raise ValueError('定点状态时间戳必须有限')
        for name in ('last_identity_ts', 'last_constraint_ts', 'anchor_ts'):
            value = getattr(self, name)
            if value is not None and not math.isfinite(float(value)):
                raise ValueError(f'{name} 必须是有限时间戳')
        if self.visual_confirmed and self.identity_status != 'locked':
            raise ValueError('visual_confirmed 需要身份锁定')
        if self.position_usable:
            screen, world = finite_pair(self.feet_screen), finite_pair(self.feet_world)
            error = finite_pair(self.error_screen)
            if screen is None or world is None or error is None:
                raise ValueError('可用位置必须包含有限的屏幕/世界坐标与误差')
            if error[0] < 0 or error[1] < 0:
                raise ValueError('误差半宽不能为负数')
        elif (self.feet_screen is not None or self.feet_world is not None
              or self.error_screen is not None):
            raise ValueError('不可用状态不得对外输出坐标')

    def brief(self) -> dict:
        def pair(value):
            return None if value is None else [round(float(value[0]), 2), round(float(value[1]), 2)]

        def stamp(value):
            return None if value is None else round(float(value), 3)

        return {'mode': self.mode, 'identity_status': self.identity_status,
                'visual_confirmed': bool(self.visual_confirmed),
                'position_usable': bool(self.position_usable),
                'feet_screen': pair(self.feet_screen), 'feet_world': pair(self.feet_world),
                'error_screen': pair(self.error_screen), 'source': self.source,
                'last_identity_ts': stamp(self.last_identity_ts),
                'last_constraint_ts': stamp(self.last_constraint_ts),
                'anchor_ts': stamp(self.anchor_ts),
                'frame_id': int(self.frame_id), 'timestamp': round(float(self.timestamp), 3),
                'reason': self.reason, 'actor_count': int(self.actor_count)}


@dataclass(frozen=True)
class StationaryPrediction:
    """检测前的独立预测：自己的可行区域与他人排他区域（屏幕像素，半径=误差半宽）。"""

    own: tuple[float, float, float] | None = None
    others: tuple = ()
    learning: bool = True
    error: tuple[float, float] | None = None   # 本帧误差（含本帧位移），与 update 同一份


@dataclass(frozen=True)
class _Anchor:
    screen: tuple[float, float]
    world: tuple[float, float]
    raw: tuple[float, float] | None
    ts: float
    platform: int | None
    scale: float
    shape: tuple


@dataclass(frozen=True)
class _Shift:
    step: tuple[float, float]
    total: tuple[float, float]
    residual: float


class StationaryPlayer:
    """定点位置状态机；只在明确的定点上下文启用（02A §2、§4）。"""

    def __init__(self, params: StationaryParams, scale: float = 1.):
        if not isinstance(params, StationaryParams):
            raise TypeError('params 必须是 StationaryParams')
        self.p = params
        self._scale = self._scale_of(scale)
        self._session: int | None = None
        self.reset('uninitialized')

    # ---- 会话/地图重置上下文 ----
    def reset(self, reason: str = '', *, mode: str = 'uninitialized') -> None:
        if mode not in MODES:
            raise ValueError(f'未知定点状态: {mode!r}')
        self._mode, self._reason = mode, reason
        self._lost = mode == 'lost'      # 已失效会话：保持 lost 直到重新确认身份
        self._authority = False          # 本帧是否由本模块仲裁（上下文成立且未主动移动）
        self._committed_ts: float | None = None   # 已记账的背景位移帧（predict/update 只记一次）
        self._identity = 'unknown'
        self._visual = False
        self._identity_ts: float | None = None
        self._constraint_ts: float | None = None
        self._anchor: _Anchor | None = None
        self._ref: tuple | None = None          # (参考画面, 相对锚点的累计位移)
        self._drift = 0.                        # 累计背景位移误差（线性上界累计）
        self._jump: tuple | None = None         # 世界位置跳变候选 (位置, 连续帧数)
        self._conflict: tuple | None = None     # 强视觉与预测矛盾的候选 (位置, 连续帧数)
        self._feet_screen = self._feet_world = self._error = None
        self._source = 'none'
        self._last_ts: float | None = None
        self._pending: tuple | None = None
        self._regions: tuple = ()               # 最近一帧他人预期区域 (x, y, r, trusted)，仅诊断
        self._learning = True
        self._overlapped = False                # 本帧自己与他人区域重叠：身份匹配有歧义
        self._estimate_reason = 'no_estimate'
        self._frames = 0

    # ---- 诊断 ----
    @property
    def mode(self) -> str:
        return self._mode

    @property
    def identity_status(self) -> str:
        return self._identity

    @property
    def regions(self) -> tuple:
        return self._regions

    def brief(self) -> dict:
        anchor = self._anchor
        return {'mode': self._mode, 'identity': self._identity, 'reason': self._reason,
                'session': self._session, 'committed_ts': self._committed_ts,
                'drift_px': round(self._drift, 3), 'frames': self._frames,
                'anchor': None if anchor is None else {
                    'screen': [round(anchor.screen[0], 2), round(anchor.screen[1], 2)],
                    'world': [round(anchor.world[0], 2), round(anchor.world[1], 2)],
                    'ts': round(anchor.ts, 3), 'platform': anchor.platform}}

    # ---- 检测前预测：自己的可行区域 + 他人排他区域 ----
    def predict(self, image, pose, ts, *, stationary_allowed: bool = False, keys=(), scale=None,
                reason: str = '', session: int | None = None):
        """返回本帧检测前约束；不可靠时不给区域、不给学习许可（02A §7、§8）。

        与 ``update`` 共用同一套完整有效性检查（可信黄点、held offset、平台、比例、
        误差上限、锚点年龄），并**先提交本帧的背景位移**，使检测前与提交后使用同一份
        误差（审核 F4）。本帧最终是否允许学习由 ``commit_learning`` 在仲裁之后决定。
        """
        self._pending = None
        if not self.p.enabled:
            return None
        self._authority = self.authoritative(reason, keys)
        self._session_guard(session)
        self._expire_before_use(ts)
        scale = self._scale_of(scale)
        ok, _hard, why = self._context(pose, ts, stationary_allowed, keys, scale, reason, image.shape)
        measured = None
        if ok:
            measured = self._measure(image)
            if measured is not None:
                self._commit_shift(image, measured, ts)
                self._pending = (float(ts), image.shape, measured)
            else:
                self._pending = (float(ts), image.shape, None)
        conflict = self._constraint(pose, measured, scale, image) if ok else (why or 'no_constraint')
        estimate = None
        if ok and self._anchor is not None and measured is not None:
            estimate = self._estimate(pose, measured, scale)
        trusted = (estimate is not None and conflict == ''
                   and max(estimate[2]) <= self.p.max_position_error_px)
        regions = self._other_regions(pose, *estimate, scale) if trusted else ()
        ambiguous = self._ambiguous(estimate[0], estimate[2], regions) if trusted else True
        self._regions = regions
        own = others = error = None
        if trusted:
            own = (estimate[0][0], estimate[0][1], max(estimate[2]))
            error = estimate[2]
            others = tuple((x, y, r) for x, y, r, trusted_actor in regions if trusted_actor)
        return StationaryPrediction(own=own, others=others or (), error=error,
                                    learning=self._learning_allowed(ok, conflict, estimate, ambiguous))

    def authoritative(self, reason='', keys=()) -> bool:
        """本模块是否为当前帧的位置权威：处于定点上下文且没有主动移动。

        方向键/跳跃表示已交回旧策略（例如掉落回归的导航），此时不改变旧的可见性判断；
        其余情况（含施法动作线程占用）都由本模块决定能不能攻击（审核 F1）。
        """
        return in_stationary_context(reason) and not (set(keys or ()) & MOVING_KEYS)

    def _learning_allowed(self, context_ok, conflict, estimate, ambiguous) -> bool:
        """检测期预判：明显不可信时不给学习许可（最终决定见 ``commit_learning``）。

        非权威帧（未进入/已交回旧策略）返回 True，保留旧行为；权威帧要求上一帧已是
        observed、本帧约束完整且无点位歧义（02A §8）。
        """
        if not self._authority:
            return True
        return bool(context_ok and conflict == '' and estimate is not None and not ambiguous
                    and self._mode == 'observed')

    def learning_after_update(self, state) -> bool:
        """本帧仲裁之后的最终学习许可：只有直接视觉确认的 observed 帧才允许写模板。

        检测发生在 ``update`` 之前，检测器的候选可能随后被判成冲突/歧义；
        因此真正的模板写入必须等这里放行（审核 F4，先学习再拒绝不可接受）。
        """
        if not self._authority:
            return True
        return bool(state is not None and state.mode == 'observed'
                    and state.visual_confirmed and state.identity_status == 'locked')

    # ---- 每帧状态转移 ----
    def update(self, image, pose, player, ts, *, stationary_allowed: bool = False, keys=(),
               scale=None, frame_id: int = 0, actors=(), reason: str = '', session: int | None = None):
        try:
            ts = float(ts)
        except (TypeError, ValueError, OverflowError):
            ts = math.nan
        if not math.isfinite(ts):
            return StationaryPlayerState(frame_id=frame_id, timestamp=0., reason='non_finite_timestamp')
        if self._last_ts is not None and ts < self._last_ts:
            # 时间倒退：不推进任何状态，也不使用旧结论
            return self._state(ts, frame_id, actors, reason='time_regressed', usable=False)
        self._last_ts = ts
        self._frames += 1
        if not self.p.enabled:
            self.reset('disabled')
            return StationaryPlayerState(frame_id=frame_id, timestamp=ts, reason='disabled')
        self._authority = self.authoritative(reason, keys)
        self._session_guard(session)
        # 使用旧锚点之前先判过期：恢复帧不能先把约束时间续期再说（02A §6.3）
        expired = self._expire_before_use(ts)
        scale = self._scale_of(scale)
        self._scale = scale
        ok, hard, why = self._context(pose, ts, stationary_allowed, keys, scale, reason, image.shape)
        if not ok:
            self._visual = False
            self._pending = None
            if hard:
                # 主动移动/跳跃/平台切换/比例变化/掉落/退出定点：清除锚点并停止对外输出
                self.reset(why, mode='lost')
            else:
                # 同一会话内的暂时占用（施法动作、定位丢帧）：保留锚点，位置随约束年龄失效
                if self._mode == 'observed':
                    self._mode = 'estimated'
                if not expired:
                    self._reason = why
            return self._state(ts, frame_id, actors)
        measured = None
        reused = False
        pending = self._pending
        if pending is not None and pending[0] == ts and pending[1] == image.shape:
            measured, reused = pending[2], True
        self._pending = None
        if not reused:
            # 没有可复用的检测前测量（predict 未跑或跑在别的帧）：本帧在这里测量并记账
            measured = self._measure(image)
            if measured is not None:
                self._commit_shift(image, measured, ts)
        anchor = self._anchor
        estimate = None
        if anchor is not None and measured is not None:
            estimate = self._estimate(pose, measured, scale)
        conflict = self._constraint(pose, measured, scale, image)
        regions = ()
        ambiguous = False
        if estimate is not None and conflict == '':
            regions = self._other_regions(pose, *estimate, scale)
            ambiguous = self._ambiguous(estimate[0], estimate[2], regions)
        self._regions = regions
        self._learning = self._learning_allowed(True, conflict, estimate, ambiguous)
        self._overlapped = bool(ambiguous)
        strong = self._strong_visual(player) and not ambiguous
        if strong:
            # 身份确认独立于小地图位置：强视觉刷新身份时间，位置是否可用另行判定
            self._identity, self._identity_ts = 'locked', ts
        self._visual = False
        # 视角基准不需要背景位移：位置约束缺失背景光流不影响“直接看见”
        blocking = conflict not in ('', 'no_anchor', 'no_scene_shift')
        if strong and self._trusted_dot(pose) and not blocking:
            self._observe(player, pose, estimate, image, ts, scale)
        else:
            self._maintain(pose, estimate, conflict, ts, ambiguous)
        return self._state(ts, frame_id, actors)

    # ---- 内部：会话与锚点寿命 ----
    def _session_guard(self, session):
        """定点会话标识变化（开始/停止/重开）不得沿用旧锚点。"""
        if session is None:
            return False
        changed = self._session is not None and int(session) != self._session
        self._session = int(session)
        if changed:
            self.reset('session_changed', mode='lost')
        return changed

    def _expire_before_use(self, ts):
        """使用旧锚点前检查约束年龄；需要忘记的锚点不能由恢复帧先续期。"""
        if self._constraint_ts is None:
            return False
        if ts - self._constraint_ts > self.p.anchor_forget_s:
            self.reset('anchor_expired', mode='lost')
            return True
        return False

    # ---- 内部：视觉确认 ----
    def _observe(self, player, pose, estimate, image, ts, scale):
        screen = finite_pair(getattr(player, 'feet', None))
        world = finite_pair((getattr(pose, 'x', None), getattr(pose, 'feet_y', None)))
        if screen is None or world is None:
            self._mode = 'uncertain' if self._anchor else 'uninitialized'
            self._reason = 'visual_no_position'
            return
        if estimate is not None and not self._consistent(screen, estimate):
            # 强证据与预测矛盾：记录冲突并保守暂停，连续一致后才重建锚点
            count = 1
            previous = self._conflict
            if previous is not None and math.dist(previous[0], screen) <= _CLUSTER_PX:
                count = previous[1] + 1
            self._conflict = (screen, count)
            if count < self.p.conflict_frames:
                self._mode, self._reason = 'uncertain', 'visual_conflict'
                return
        self._conflict = None
        self._jump = None
        self._lost = False
        self._anchor = _Anchor(screen, world,
                               finite_pair((getattr(pose, 'raw_x', None), getattr(pose, 'raw_y', None))),
                               ts, getattr(pose, 'platform_id', None), scale, image.shape)
        self._ref = (image, (0., 0.))
        self._drift = 0.
        self._identity, self._identity_ts = 'locked', ts
        self._visual = True
        self._mode, self._reason, self._source = 'observed', 'visual_anchor', 'visual'
        self._constraint_ts = ts
        self._feet_screen, self._feet_world = screen, world
        self._error = self._base_error(pose, world, None, scale)

    def _maintain(self, pose, estimate, conflict, ts, ambiguous):
        anchor = self._anchor
        if anchor is None:
            if self._lost:
                self._mode = 'lost'
            else:
                self._mode = 'uncertain' if self._identity == 'locked' else 'uninitialized'
            self._reason = ('identity_without_anchor' if self._identity == 'locked' and not self._lost
                            else self._reason or 'no_anchor')
            self._feet_screen = self._feet_world = self._error = None
            return
        if conflict in ('platform_changed', 'shape_changed'):
            # 掉落/换平台/分辨率变化：锚点本身失效，必须清除并重新确认身份
            self.reset(conflict, mode='lost')
            return
        if conflict == 'world_jump':
            if self._rebase(pose, estimate, ts):
                return
            self._mode, self._reason = 'uncertain', 'world_jump'
            return
        self._jump = None
        if conflict:
            self._mode, self._reason = 'uncertain', conflict
            return
        if estimate is None:
            self._mode, self._reason = 'uncertain', self._estimate_reason
            return
        screen, world, error = estimate
        if max(error) > self.p.max_position_error_px:
            self._mode, self._reason = 'uncertain', 'error_exceeded'
            return
        self._mode = 'estimated'
        self._reason = 'actor_ambiguous' if ambiguous else 'occluded_constraint'
        self._source = 'minimap_scene'
        self._constraint_ts = ts
        self._feet_screen, self._feet_world, self._error = screen, world, error

    def _rebase(self, pose, estimate, ts):
        """世界位置大幅跳变（击退等）：连续帧读数一致时重设位置参考，不刷新身份时间。"""
        raw = finite_pair((getattr(pose, 'raw_x', None), getattr(pose, 'raw_y', None)))
        key = raw if raw is not None else (None if estimate is None else estimate[:2])
        if key is None or estimate is None:
            return False
        count = 1
        if self._jump is not None and math.dist(self._jump[0], key) <= _CLUSTER_PX:
            count = self._jump[1] + 1
        self._jump = (key, count)
        if count < self.p.jump_confirm_frames:
            return False
        screen, world, error = estimate
        self._anchor = _Anchor(screen, world, raw, ts, getattr(pose, 'platform_id', None),
                               self._scale, self._anchor.shape)
        # 位置参考移到当前画面；累计背景误差保留，不因重设参考而清零
        self._ref = None if self._ref is None else (self._ref[0], (0., 0.))
        self._jump = None
        if max(error) > self.p.max_position_error_px:
            self._mode, self._reason = 'uncertain', 'error_exceeded'
            return True
        self._mode, self._reason, self._source = 'estimated', 'position_rebase', 'minimap_scene'
        self._constraint_ts = ts
        self._feet_screen, self._feet_world, self._error = screen, world, error
        return True

    # ---- 内部：约束 ----
    def _context(self, pose, ts, stationary_allowed, keys, scale, reason='', shape=None):
        """返回 (是否可推进约束, 是否硬失效, 原因)；硬失效会清除锚点并停止对外输出。

        顺序：会话/定点退出 → 主动移动 → 定位/绳梯/平台有效性 → **平台改变** →
        **图像尺寸改变** → 比例 → 定位时效 → 暂时占用。硬失效必须在任何“暂时占用”或
        光流失败之前判定：新定位已经否定旧平台时，不能用时间宽限继续输出旧几何（审核 F2）。
        """
        if reason in ('session', 'off_anchor'):
            return False, True, 'session_ended' if reason == 'session' else 'off_anchor'
        if set(keys or ()) & MOVING_KEYS:
            return False, True, 'moving_input'
        if pose is None or not getattr(pose, 'ok', False):
            return False, False, 'pose_invalid'
        if getattr(pose, 'rope_id', None) is not None:
            return False, True, 'on_rope'
        platform = getattr(pose, 'platform_id', None)
        if not isinstance(platform, int):
            return False, True, 'airborne'
        anchor = self._anchor
        if anchor is not None and platform != anchor.platform:
            return False, True, 'platform_changed'
        if anchor is not None and shape is not None and getattr(shape, '__len__', lambda: 0)() \
                and tuple(shape) != tuple(anchor.shape):
            return False, True, 'shape_changed'
        if anchor is not None and abs(scale - anchor.scale) > 1e-9:
            return False, True, 'scale_changed'
        try:
            pose_t = float(getattr(pose, 't', math.nan))
        except (TypeError, ValueError, OverflowError):
            pose_t = math.nan
        if not math.isfinite(pose_t) or not 0 <= ts - pose_t <= .2:
            return False, False, 'pose_stale'
        if not stationary_allowed:
            # 同一会话内的暂时占用（施法/走位动作线程）：保留锚点，停止刷新约束
            return False, False, 'not_stationary'
        return True, False, ''

    def _constraint(self, pose, measured, scale, image):
        """完整位置约束：平台一致 + 图像尺寸 + 可信黄点 + 可用背景位移。"""
        anchor = self._anchor
        if anchor is None:
            return 'no_anchor'
        if getattr(image, 'shape', None) != anchor.shape:
            return 'shape_changed'
        # 平台必须先于光流判定：背景失配不能掩盖“已经掉到别的平台”
        if getattr(pose, 'platform_id', None) != anchor.platform:
            return 'platform_changed'
        if not self._trusted_dot(pose):
            return 'untrusted_dot'
        if measured is None:
            return 'no_scene_shift'
        jump = 0.
        for current, previous in (
                (finite_pair((getattr(pose, 'raw_x', None), getattr(pose, 'raw_y', None))), anchor.raw),
                (finite_pair((getattr(pose, 'x', None), getattr(pose, 'feet_y', None))), anchor.world)):
            if current is None or previous is None:
                continue
            jump = max(jump, abs(current[0]-previous[0]), abs(current[1]-previous[1]))
        if jump > self.p.max_world_jump_px:
            return 'world_jump'
        return ''

    def _trusted_dot(self, pose) -> bool:
        mm = getattr(pose, 'minimap', None)
        if mm is None:
            return False
        try:
            confidence = float(getattr(mm, 'confidence', 0.) or 0.)
        except (TypeError, ValueError, OverflowError):
            return False
        return (math.isfinite(confidence) and confidence >= self.p.min_dot_confidence
                and not getattr(mm, 'ambiguous', True)
                and not getattr(mm, 'offset_from_hold', True))

    @staticmethod
    def _strong_visual(player) -> bool:
        if player is None or not getattr(player, 'found', False):
            return False
        return (getattr(player, 'identity', '') in STRONG_IDENTITY
                and finite_pair(getattr(player, 'feet', None)) is not None)

    # ---- 内部：位置估计与误差预算 ----
    def _measure(self, image):
        if self._ref is None:
            return None
        reference, total = self._ref
        if reference is None or getattr(reference, 'shape', None) != getattr(image, 'shape', None):
            return None
        feet = self._feet_screen or (self._anchor.screen if self._anchor else None)
        measured = scene_shift(reference, image, feet, min_features=self.p.min_scene_features)
        if measured is None:
            return None
        step = (float(measured[0][0]), float(measured[0][1]))
        residual = float(measured[1])
        if not all(math.isfinite(v) for v in (*step, residual)):
            return None
        return _Shift(step, (total[0]+step[0], total[1]+step[1]), max(0., residual))

    def _commit_shift(self, image, measured, ts=None):
        """滚动积分：参考帧前移，累计位移与累计误差都记账，且只记一次。

        任何可测位移或非零残差都要计入误差——不允许“位移进位置、误差被阈值豁免”
        （审核 F3）；完全静止且残差为零的帧才不增加误差。
        """
        if ts is not None and self._committed_ts == ts:
            return
        if ts is not None:
            self._committed_ts = ts
        self._ref = (image, measured.total)
        if math.hypot(*measured.step) > 0. or measured.residual > 0.:
            self._drift += max(measured.residual, _STEP_ERROR_PX)

    def _estimate(self, pose, measured, scale):
        anchor = self._anchor
        world = finite_pair((getattr(pose, 'x', None), getattr(pose, 'feet_y', None)))
        if anchor is None or world is None:
            self._estimate_reason = 'no_estimate'
            return None
        delta = ((world[0]-anchor.world[0])/scale, (world[1]-anchor.world[1])/scale)
        screen = (anchor.screen[0]+delta[0]+measured.total[0],
                  anchor.screen[1]+delta[1]+measured.total[1])
        if not all(math.isfinite(v) for v in (*screen, *world)):
            self._estimate_reason = 'no_estimate'
            return None
        if len(anchor.shape) >= 2:
            height, width = anchor.shape[0], anchor.shape[1]
            if not (0 <= screen[0] < width and 0 <= screen[1] < height):
                self._estimate_reason = 'estimate_out_of_frame'   # 积分已经不可信
                return None
        return screen, world, self._base_error(pose, world, measured, scale)

    def _base_error(self, pose, world, measured, scale):
        """保守上界相加：锚点标定 + 小地图半像素量化 + 比例 + 背景位移残差（02A §6.3）。"""
        anchor = self._anchor
        step = finite_pair(getattr(pose, 'step', None))
        quantum = ((self.p.quantum_error_px, self.p.quantum_error_px) if step is None
                   else (step[0]/2./scale, step[1]/2./scale))
        moved = 0. if anchor is None else math.hypot(world[0]-anchor.world[0],
                                                    world[1]-anchor.world[1])/scale
        scale_error = moved*self.p.scale_error_ratio
        residual = 0. if measured is None else max(measured.residual, self.p.scene_residual_px)
        scene = self._drift + residual
        return (self.p.anchor_error_px + quantum[0] + scale_error + scene,
                self.p.anchor_error_px + quantum[1] + scale_error + scene)

    # ---- 内部：他人点位 ----
    def _other_regions(self, pose, screen, world, error, scale):
        """So = St + (Wo - Wt) / k；低置信/歧义点位标记歧义但不作为硬排他证据（02A §7）。"""
        regions = []
        for actor in getattr(pose, 'actors', ()) or ():
            if getattr(actor, 'kind', '') not in ('other', 'party'):
                continue
            try:
                confidence = float(getattr(actor, 'confidence', 0.) or 0.)
            except (TypeError, ValueError, OverflowError):
                continue
            if not math.isfinite(confidence) or confidence < self.p.min_actor_confidence:
                continue
            other = finite_pair(getattr(actor, 'world', None))
            if other is None:
                continue
            point = (screen[0] + (other[0]-world[0])/scale, screen[1] + (other[1]-world[1])/scale)
            if not all(math.isfinite(v) for v in point):
                continue
            # 他人点位同样带量化与脚底偏移误差：余量按自己的误差加固定余量累计
            trusted = not bool(getattr(actor, 'ambiguous', False))
            regions.append((point[0], point[1], max(error) + self.p.actor_margin_px, trusted))
        return tuple(regions)

    def _ambiguous(self, screen, error, regions) -> bool:
        own = max(error)
        return any(math.dist(screen, (row[0], row[1])) <= own + row[2] for row in regions)

    def _consistent(self, screen, estimate) -> bool:
        """强视觉与预测是否一致：容差取预测误差加上边界余量。"""
        return math.dist(screen, estimate[0]) <= max(estimate[2]) + self.p.actor_margin_px

    # ---- 内部：状态输出 ----
    def _expire(self, ts):
        if self._constraint_ts is None:
            return
        age = ts - self._constraint_ts
        if age > self.p.anchor_forget_s:
            # 长时间没有完整约束（会话结束/长时间离开定点）：清除锚点，恢复需重新确认身份
            self.reset('anchor_expired', mode='lost')
        elif self._mode in ('observed', 'estimated') and age > self.p.max_constraint_age_s:
            self._mode, self._reason = 'uncertain', 'constraint_stale'
            self._feet_screen = self._feet_world = self._error = None

    def _state(self, ts, frame_id, actors=(), *, reason=None, usable=None):
        self._expire(ts)
        mode = self._mode
        if usable is None:
            usable = (mode in ('observed', 'estimated')
                      and self._feet_screen is not None and self._feet_world is not None
                      and self._error is not None
                      and max(self._error) <= self.p.max_position_error_px
                      and self._constraint_ts is not None
                      and ts - self._constraint_ts <= self.p.max_constraint_age_s)
        identity = 'ambiguous' if (self._identity == 'locked' and self._overlapped) else self._identity
        return StationaryPlayerState(
            mode=mode, identity_status=identity,
            visual_confirmed=bool(self._visual and mode == 'observed'),
            position_usable=bool(usable),
            feet_screen=self._feet_screen if usable else None,
            feet_world=self._feet_world if usable else None,
            error_screen=self._error if usable else None,
            source=self._source if usable else 'none',
            last_identity_ts=self._identity_ts, last_constraint_ts=self._constraint_ts,
            frame_id=frame_id, timestamp=ts, reason=reason or self._reason,
            anchor_ts=None if self._anchor is None else self._anchor.ts,
            actor_count=len(tuple(actors or ())))

    def _scale_of(self, value):
        try:
            value = float(value)
        except (TypeError, ValueError, OverflowError):
            return 1.
        return value if math.isfinite(value) and value > 0 else 1.
