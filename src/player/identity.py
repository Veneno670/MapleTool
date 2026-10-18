"""身份状态机（06A §6）：建立、跟踪、挑战者、歧义、丢失。

只有**自己的完整名字**（强簇）能建立或替换身份；名字碎片/勋章/帽子/整身只能维持已建立的
跟踪。别人更清晰、更像、更近都不是换人的理由：门控外的一切候选只进挑战者判断，且必须同时
满足 §6.5 的四个条件。

本文件只做状态与判定，不读像素：候选簇、门控、镜头估计都由 ``tracker.py`` 传进来。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

UNKNOWN = 'unknown'
ACQUIRING = 'acquiring'
LOCKED = 'locked'
AMBIGUOUS = 'ambiguous'
LOST = 'lost'

# 跟踪状态（对外 identity）：ACQUIRING 在对外输出里仍是 acquiring，其余一一对应
STATES = (UNKNOWN, ACQUIRING, LOCKED, AMBIGUOUS, LOST)


@dataclass(frozen=True)
class Frame:
    """一帧的候选与上下文；由 ``tracker`` 组装，状态机不碰画面。"""

    ts: float
    mode: str
    strong: tuple = ()             # 整帧的强簇（门控内外都在）
    strong_in_gate: tuple = ()     # 门控内强簇
    weak_in_gate: tuple = ()       # 门控内弱簇
    gate: tuple | None = None      # (cx, cy, r)
    estimate: object | None = None    # CameraEstimate；不可用时为 None
    estimate_reason: str = ''
    pose_world: tuple | None = None   # 本帧 Pose 的 (x, feet_y)
    pose_trusted: bool = False
    shift: tuple | None = None        # 参考链总位移 B_t（可测时）
    others: tuple = ()                # OtherRegion
    frame_size: tuple | None = None
    resume: bool = False              # 暂停后的第一帧（恢复门控要一直用到接受证据或超时）
    resumed_world: tuple | None = None   # 暂停前的世界坐标（恢复门控中心）


@dataclass
class Decision:
    """状态机的本帧结论；``anchor`` 非空时由 tracker 重建镜头/场景锚点。"""

    identity: str
    seen: bool = False
    evidence: str = 'none'
    position: str = 'unusable'
    feet_screen: tuple | None = None
    feet_world: tuple | None = None
    error: tuple | None = None
    nametag_box: tuple | None = None
    body_box: tuple | None = None
    reason: str = ''
    learn: bool = False
    anchor: object | None = None     # 要重建锚点的簇（强/弱）
    strong_accepted: bool = False
    weak_accepted: bool = False
    switched: bool = False
    lost: bool = False
    events: tuple = ()               # 诊断事件（identity_switched 等）
    diag: dict = field(default_factory=dict)


def _distance(first, second) -> float:
    return float(math.hypot(first[0] - second[0], first[1] - second[1]))


def _trusted_regions(regions) -> tuple:
    return tuple(region for region in regions if getattr(region, 'trusted', False))


class IdentityMachine:
    """身份状态机；一个实例对应一个会话/地图。"""

    def __init__(self, params, screen_to_world: float):
        self.params = params
        self.scale = float(screen_to_world)
        self.state = UNKNOWN
        self.last_seen_ts = None
        self.last_strong_ts = None
        self._anchor_screen = None     # 最近一次接受证据的脚底屏幕坐标
        self._anchor_world = None      # 同一帧的世界坐标
        self._acquire_hits = []        # [(ts, screen, world, shift)]
        self._challenger_hits = []     # 同上
        self._ambiguous_since = None
        self._ambiguous_clear_since = None
        self._conflicts = 0
        self._paused = False
        self._paused_world = None
        self._resume_since = None
        self._prev_world = None
        self._last_world = None
        self._lost_flag = False
        self._last_reason = ''

    # ---- 生命周期 ----
    def reset(self, reason: str = '') -> None:
        self.state = UNKNOWN
        self.last_seen_ts = self.last_strong_ts = None
        self._anchor_screen = self._anchor_world = None
        self._acquire_hits.clear()
        self._challenger_hits.clear()
        self._ambiguous_since = None
        self._ambiguous_clear_since = None
        self._conflicts = 0
        self._paused = self._paused_world = None
        self._resume_since = None
        self._prev_world = None
        self._last_reason = str(reason or '')

    def pause(self, world=None, ts: float | None = None) -> None:
        """暂停：冻结身份与超时时钟，记下暂停前最后一次可信的世界坐标。

        §6.7 要求“暂停期间身份保持”：既不能把暂停时长算进 last_seen/last_strong
        （否则恢复首帧就被判丢失），恢复门控的圆心也要用暂停前的最后一次可信读数，
        而不是上次接受到证据时的锚点。
        """
        if world is not None:
            self._paused_world = world
        if ts is not None:
            for name in ('last_seen_ts', 'last_strong_ts'):
                value = getattr(self, name)
                if value is not None:
                    setattr(self, name, max(value, ts))
        if self._paused:
            return
        self._paused = True
        if self._paused_world is None:
            self._paused_world = self._anchor_world
        self._resume_since = None

    @property
    def anchor_screen(self):
        return self._anchor_screen

    @property
    def anchor_world(self):
        return self._anchor_world

    # ---- 主入口 ----
    def update(self, frame: Frame) -> Decision:
        if frame.mode == 'paused':
            self.pause(world=frame.pose_world if frame.pose_trusted else None, ts=frame.ts)
            return Decision(self._public_state(), reason='paused', diag={'state': self.state})
        was_paused, self._paused = self._paused, False
        if was_paused:
            self._resume_since = frame.ts
        self._lost_flag = False
        self._check_lost(frame)
        decision = self._update(frame, was_paused)
        if self._lost_flag:
            # 同一帧里可能 LOCKED → LOST → ACQUIRING：必须让外部看到“本帧发生过丢失”
            decision.lost = True
        self._prev_world = frame.pose_world
        self._last_world = frame.pose_world
        return decision

    # ---- 各状态 ----
    def _update(self, frame: Frame, was_paused: bool) -> Decision:
        if self.state in (UNKNOWN, LOST, ACQUIRING):
            return self._acquire(frame)
        return self._track(frame, was_paused)

    def _public_state(self) -> str:
        return self.state

    def _acquire(self, frame: Frame) -> Decision:
        params = self.params
        strong = list(frame.strong)
        if len(strong) > 1:
            # 同帧两个相距很远的强簇：本帧不推进，也不拿任何一个当证据
            far = any(_distance(a.feet, b.feet) > params.cluster_px
                      for i, a in enumerate(strong) for b in strong[i + 1:])
            if far:
                self._last_reason = 'acquire_multiple_strong'
                return Decision(self.state, reason='acquire_multiple_strong')
        if not strong:
            self._last_reason = 'no_strong_evidence'
            return Decision(self.state, reason='no_strong_evidence')
        candidate = strong[0]
        if self._inside_trusted(candidate.feet, frame):
            self._last_reason = 'dot_untrusted'
            return Decision(self.state, reason='dot_untrusted')
        self._acquire_hits.append((frame.ts, candidate.feet, frame.pose_world, frame.shift))
        window = params.acquire_window_s
        self._acquire_hits = [hit for hit in self._acquire_hits if frame.ts - hit[0] <= window]
        consistent = self._consistency(self._acquire_hits)
        self.state = ACQUIRING
        if len(self._acquire_hits) < params.acquire_hits:
            return Decision(ACQUIRING, reason='acquiring',
                            diag={'hits': len(self._acquire_hits)})
        if consistent is None:
            return Decision(ACQUIRING, reason='acquire_inconsistent',
                            diag={'hits': len(self._acquire_hits)})
        # 建立身份：用最后一次强命中做视觉锚点
        self.state = LOCKED
        self.last_seen_ts = self.last_strong_ts = frame.ts
        self._anchor_screen, self._anchor_world = candidate.feet, frame.pose_world
        self._acquire_hits.clear()
        self._challenger_hits.clear()
        self._last_reason = 'tracked_strong'
        return self._visual(candidate, strong=True, frame=frame)

    def _track(self, frame: Frame, was_paused: bool) -> Decision:
        params = self.params
        resume = bool(frame.resume or was_paused)
        if resume and self._resume_since is None:
            self._resume_since = frame.ts
        # §7.5 + §6.3：弱簇逐个判断——只有估计位置可用时才要求“离估计足够近”；
        # 镜头模型不可用时只看是否在门控内（误差按 0 算会把正常晃动全拒绝）。
        estimate = frame.estimate
        weak_raw = list(frame.weak_in_gate)
        if estimate is not None:
            limit = max(estimate.error) + params.weak_consistency_px
            consistent = [cluster for cluster in weak_raw
                          if _distance(cluster.feet, estimate.feet_screen) <= limit]
            inconsistent = len(consistent) != len(weak_raw)
        else:
            consistent = weak_raw
            inconsistent = False
        self._conflicts = self._conflicts + 1 if inconsistent else 0
        conflict_void = self._conflicts >= params.conflict_frames
        # §6.6 歧义：进入/保持；连续 ambiguous_clear_s 无歧义才退出
        ambiguous_reason = self._ambiguity(frame)
        if ambiguous_reason:
            self._ambiguous_since = self._ambiguous_since or frame.ts
            self._ambiguous_clear_since = None
            self.state = AMBIGUOUS
        elif self.state == AMBIGUOUS:
            if self._ambiguous_clear_since is None:
                self._ambiguous_clear_since = frame.ts
            if frame.ts - self._ambiguous_clear_since >= params.ambiguous_clear_s:
                self._ambiguous_since = self._ambiguous_clear_since = None
                self.state = LOCKED
        # §6.7 暂停恢复：只在暂停前位置附近接受证据；弱证据还要求小地图读数几乎不变
        if resume:
            strong_candidates = [cluster for cluster in frame.strong_in_gate
                                 if self._resume_accept(frame, cluster, weak=False)]
            weak_candidates = [cluster for cluster in consistent
                               if self._resume_accept(frame, cluster, weak=True)]
        else:
            strong_candidates = list(frame.strong_in_gate)
            weak_candidates = list(consistent)
        if self.state == AMBIGUOUS:
            weak_candidates = []          # 歧义期间只接受强簇
        strong = self._pick(strong_candidates, frame, exclude_trusted=False)
        weak = None if strong is not None else self._pick(weak_candidates, frame)
        if strong is not None:
            self.state = LOCKED
            self.last_seen_ts = self.last_strong_ts = frame.ts
            self._anchor_screen, self._anchor_world = strong.feet, frame.pose_world
            self._conflicts = 0
            self._challenger_hits.clear()
            self._clear_resume()
            decision = self._visual(strong, strong=True, frame=frame)
            decision.reason = 'ambiguous_overlap' if ambiguous_reason else 'tracked_strong'
            decision.learn = bool(not ambiguous_reason
                                  and frame.mode not in ('recovering', 'paused'))
            return decision
        if weak is not None:
            self.last_seen_ts = frame.ts
            self._anchor_screen, self._anchor_world = weak.feet, frame.pose_world
            self._clear_resume()
            decision = self._visual(weak, strong=False, frame=frame)
            decision.reason = 'ambiguous_clusters' if ambiguous_reason else 'tracked_weak'
            decision.learn = False        # 弱证据永远不授权学习
            return decision
        # 暂停恢复超时：这段时间一直接受不了证据 → 判丢失
        if resume and frame.ts - self._resume_since > params.resume_timeout_s:
            self._lose()
            self._clear_resume()
            return Decision(LOST, position='unusable', reason='resume_timeout',
                            lost=True)
        # 门控内没有可接受的证据：交给镜头模型；同时处理门控外的挑战者
        decision = self._estimated(frame, 'visual_conflict' if conflict_void else '')
        challenger = self._challenger(frame)
        if challenger is not None:
            return self._switch(frame, challenger)
        return decision

    def _resume_accept(self, frame: Frame, cluster, weak: bool) -> bool:
        """§6.7：恢复门控内才接受；弱证据还要求暂停前后小地图读数几乎相同。"""
        center = self._anchor_screen
        if center is None:
            return True
        if _distance(cluster.feet, center) > self.params.resume_gate_px:
            return False
        if weak:
            before, now = self._paused_world, frame.pose_world
            if before is None or now is None:
                return False
            # 世界坐标距离换算成屏幕像素再和 weak_consistency_px 比（两边单位必须一致）
            return _distance(before, now) / self.scale <= self.params.weak_consistency_px
        return True

    def _clear_resume(self) -> None:
        self._resume_since = None

    def _switch(self, frame: Frame, candidate) -> Decision:
        self.state = LOCKED
        self.last_seen_ts = self.last_strong_ts = frame.ts
        self._anchor_screen, self._anchor_world = candidate.feet, frame.pose_world
        self._challenger_hits.clear()
        self._conflicts = 0
        decision = self._visual(candidate, strong=True, frame=frame)
        decision.reason = 'identity_switched'
        decision.switched = True
        decision.events = ({'kind': 'identity_switched', 'timestamp': frame.ts,
                            'to_feet': [round(v, 2) for v in candidate.feet]},)
        return decision

    # ---- 判定辅助 ----
    def _pick(self, clusters, frame: Frame, *, exclude_trusted: bool = True):
        """强簇优先、同级取离估计位置最近。

        §8.3：红/橙点只用来排除“别的候选”；自己的完整名字命中即使与点位重叠也照样接受，
        只是这一帧按歧义处理（不许学习）。弱证据没有这种豁免。
        """
        if not clusters:
            return None
        allowed = [cluster for cluster in clusters
                   if not exclude_trusted or not self._inside_trusted(cluster.feet, frame)]
        if not allowed:
            self._last_reason = 'dot_untrusted'
            return None
        center = ((frame.gate[0], frame.gate[1]) if frame.gate else
                  (frame.estimate.feet_screen if frame.estimate is not None else None))
        if center is None:
            return allowed[0]
        return min(allowed, key=lambda cluster: _distance(cluster.feet, center))

    def _inside_trusted(self, feet, frame: Frame) -> bool:
        for region in _trusted_regions(frame.others):
            if _distance(feet, (region.x, region.y)) <= region.r:
                return True
        return False

    def _ambiguity(self, frame: Frame):
        """返回歧义原因；没有歧义返回 None。"""
        gate = frame.gate
        if gate is None:
            return None
        cx, cy, radius = gate
        for region in _trusted_regions(frame.others):
            if _distance((cx, cy), (region.x, region.y)) < radius + region.r:
                return 'ambiguous_overlap'
        weak = [cluster for cluster in frame.weak_in_gate
                if not self._inside_trusted(cluster.feet, frame)]
        far = 2 * self.params.cluster_px
        for i, first in enumerate(weak):
            for second in weak[i + 1:]:
                if _distance(first.feet, second.feet) > far:
                    return 'ambiguous_clusters'
        return None

    def _consistency(self, hits) -> bool | None:
        """命中之间的运动一致性（§6.2 第 2 条）；不一致返回 None。"""
        if len(hits) < 2:
            return None
        limit = self.params.acquire_residual_px
        for i, (ts_a, screen_a, world_a, shift_a) in enumerate(hits):
            for ts_b, screen_b, world_b, shift_b in hits[i + 1:]:
                if not self._consistent_pair(screen_a, world_a, shift_a,
                                             screen_b, world_b, shift_b, limit):
                    return None
        return True

    def _consistent_pair(self, screen_a, world_a, shift_a, screen_b, world_b, shift_b,
                         limit: float) -> bool:
        screen_delta = (screen_b[0] - screen_a[0], screen_b[1] - screen_a[1])
        if world_a is None or world_b is None or shift_a is None or shift_b is None:
            # 缺少世界坐标或背景位移：只能要求屏幕位置几乎不动
            return math.hypot(*screen_delta) <= limit
        world_delta = ((world_b[0] - world_a[0]) / self.scale,
                       (world_b[1] - world_a[1]) / self.scale)
        background = (shift_b[0] - shift_a[0], shift_b[1] - shift_a[1])
        expected = (world_delta[0] + background[0], world_delta[1] + background[1])
        residual = math.hypot(screen_delta[0] - expected[0], screen_delta[1] - expected[1])
        return residual <= limit

    def _challenger(self, frame: Frame):
        """门控外强簇的换人判断（§6.5）：四个条件全满足时返回该簇，否则 None。"""
        params = self.params
        gate = frame.gate
        outside = [cluster for cluster in frame.strong
                   if gate is None or _distance(cluster.feet, (gate[0], gate[1])) > gate[2]]
        if not outside:
            self._challenger_hits.clear()
            return None
        candidate = outside[0]
        if self._inside_trusted(candidate.feet, frame):
            self._last_reason = 'challenger_rejected_other_player'
            return None
        if (self.last_strong_ts is not None
                and frame.ts - self.last_strong_ts < params.challenger_quiet_s):
            self._last_reason = 'challenger_rejected_still_strong'
            return None
        self._challenger_hits.append((frame.ts, candidate.feet, frame.pose_world, frame.shift))
        window = params.challenger_window_s
        self._challenger_hits = [hit for hit in self._challenger_hits
                                 if frame.ts - hit[0] <= window]
        if len(self._challenger_hits) < params.challenger_hits:
            self._last_reason = 'challenger_rejected_hits'
            return None
        if self._consistency(self._challenger_hits) is None:
            self._last_reason = 'challenger_rejected_inconsistent'
            return None
        return candidate

    def _visual(self, cluster, *, strong: bool, frame: Frame) -> Decision:
        error = (self.params.anchor_error_strong_px if strong
                 else self.params.anchor_error_weak_px)
        decision = Decision(self.state, seen=True,
                            evidence='strong' if strong else 'weak', position='visual',
                            feet_screen=cluster.feet, feet_world=frame.pose_world,
                            error=(error, error), nametag_box=cluster.nametag_box,
                            body_box=cluster.body_box, reason='tracked_strong' if strong
                            else 'tracked_weak', anchor=cluster,
                            strong_accepted=strong, weak_accepted=not strong)
        decision.learn = False
        decision.diag = {'kinds': list(cluster.kinds)}
        return decision

    def _estimated(self, frame: Frame, forced_reason: str = '') -> Decision:
        """门控内没有证据时，由镜头模型给出位置（§7.4）。"""
        params = self.params
        if forced_reason == 'visual_conflict':
            return Decision(self.state, position='unusable', reason='visual_conflict')
        if self.state not in (LOCKED, AMBIGUOUS):
            return Decision(self._public_state(), position='unusable', reason='no_strong_evidence')
        if frame.estimate is None:
            return Decision(self.state, position='unusable',
                            reason=frame.estimate_reason or 'occluded_unusable')
        if not frame.pose_trusted:
            return Decision(self.state, position='unusable', reason='pose_untrusted')
        if frame.shift is None:
            return Decision(self.state, position='unusable', reason='scene_unmeasured')
        estimate = frame.estimate
        if not estimate.usable:
            return Decision(self.state, position='unusable', reason=estimate.reason)
        if (frame.mode in ('patrol', 'recovering') and self.last_seen_ts is not None
                and frame.ts - self.last_seen_ts > params.patrol_estimate_max_s):
            return Decision(self.state, position='unusable', reason='patrol_timeout')
        if self._world_jumped(frame.pose_world):
            return Decision(self.state, position='unusable', reason='world_jump')
        return Decision(self.state, seen=False, evidence='none', position='estimated',
                        feet_screen=estimate.feet_screen, feet_world=frame.pose_world,
                        error=estimate.error, reason='occluded_estimated')

    def _world_jumped(self, world) -> bool:
        if world is None or self._prev_world is None:
            return False
        return _distance(world, self._prev_world) > self.params.max_world_jump_px

    def _check_lost(self, frame: Frame) -> None:
        if self.state not in (LOCKED, AMBIGUOUS):
            return
        params = self.params
        if self.last_seen_ts is None:
            return
        # 恢复窗口内不做超时丢失，交给 resume_timeout_s（§6.7）
        if (self._resume_since is not None
                and frame.ts - self._resume_since <= params.resume_timeout_s):
            return
        gap = frame.ts - self.last_seen_ts
        if frame.mode == 'stationary':
            # 定点：只要镜头模型给出的位置可用就保持身份，没有时间上限
            if frame.estimate is not None and frame.estimate.usable and frame.pose_trusted:
                return
            if gap > params.identity_hold_stationary_s:
                self._lose()
            return
        if gap > params.identity_hold_patrol_s:
            self._lose()

    def _lose(self) -> None:
        self._lost_flag = True
        self.state = LOST
        self._anchor_screen = self._anchor_world = None
        self._ambiguous_since = self._ambiguous_clear_since = None
        self._conflicts = 0
        self._challenger_hits.clear()
        self._last_reason = 'lost_timeout'

