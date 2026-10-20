"""身份状态机：建立、跟踪、挑战者、歧义、丢失（06A §6）。

纯逻辑：不碰像素，只接收本帧的候选簇、他人区域、镜头估计和定位，输出本帧的决定。
核心约束——只有整牌名字（强证据）能**建立**或**替换**身份；别人更清晰、更像、更近都不是换人的
理由；弱证据只能在门控内、与估计位置一致时维持已建立的跟踪。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from src.player.evidence import Cluster

UNKNOWN, ACQUIRING, LOCKED, AMBIGUOUS, LOST = 'unknown', 'acquiring', 'locked', 'ambiguous', 'lost'


@dataclass(frozen=True)
class Hit:
    """一次强证据命中：屏幕脚底、同帧世界脚底与背景位移（不可测为 None）。"""
    ts: float
    feet: tuple[float, float]
    world: tuple[float, float] | None
    shift: tuple[float, float] | None


@dataclass
class Frame:
    """身份状态机的本帧输入（由 ``SelfTracker`` 组装）。"""
    ts: float
    mode: str
    clusters: list = field(default_factory=list)       # 门控内的候选簇
    wide: list | None = None                           # 本帧完成的整帧扫描里的强证据
    local: list = field(default_factory=list)          # 挑战者局部复核得到的强证据
    estimate: object | None = None                     # CameraEstimate（本帧镜头估计）
    estimate_ok: bool = False                          # 估计满足 §7.4 的全部条件（视觉证据除外）
    regions: tuple = ()                                # OtherRegion
    world: tuple[float, float] | None = None
    shift: tuple[float, float] | None = None
    gate: tuple | None = None                          # (center, radius)
    dot_same: bool = False                             # 小地图读数与暂停前完全相同（恢复用）


@dataclass
class Decision:
    identity: str
    accepted: object | None = None       # 被接受的 Cluster
    level: str = 'none'                  # strong / weak / none
    reason: str = ''
    ambiguous: bool = False
    void: bool = False                   # 估计被矛盾作废（§7.5）
    switched: bool = False
    alone: bool = True                   # 门控内没有第二个簇（外观学习门禁）
    rejected: list = field(default_factory=list)
    challenger: dict | None = None
    became_lost: bool = False


class IdentityMachine:
    def __init__(self, params, scale: float):
        self.p, self.k = params, float(scale)
        self.reset()

    def reset(self, state: str = UNKNOWN):
        self.state = state
        self.hits: list[Hit] = []
        self.last_seen_ts = self.last_strong_ts = None
        self.accepted_feet = None
        self.last_feet = None               # 最近一次对外输出的脚底（视觉或估计）
        self._ambiguous_ts = None           # 最近一次满足歧义进入条件的时间
        self._conflict = None               # (feet, 连续帧数)
        self.void = False
        self._challenger: list[Hit] = []
        self.resume = None                  # 暂停恢复门控：{'center', 'deadline'}

    @property
    def tracking(self) -> bool:
        return self.state in (LOCKED, AMBIGUOUS)

    # ---- 时间平移：暂停时长不计入任何保持/观察计时 ----

    def shift_time(self, dt: float):
        if dt <= 0:
            return
        for name in ('last_seen_ts', 'last_strong_ts', '_ambiguous_ts'):
            value = getattr(self, name)
            if value is not None:
                setattr(self, name, value+dt)
        self.hits = [Hit(h.ts+dt, h.feet, h.world, None) for h in self.hits]
        self._challenger = []

    def begin_resume(self, ts: float):
        """暂停结束后的第一帧：背景参考作废，只在暂停前位置附近接受证据（06A §6.7）。"""
        if not self.tracking:
            return
        center = self.last_feet or self.accepted_feet
        if center is None:
            self._lose()
            return
        self.resume = {'center': center, 'deadline': ts+self.p.resume_timeout_s}
        self._conflict, self.void = None, False

    # ---- 门控 ----

    def gate(self, estimate, ts: float, mode: str):
        """本帧门控 (中心, 半径)；未在跟踪时返回 None。"""
        if not self.tracking:
            return None
        p = self.p
        if self.resume is not None:
            return self.resume['center'], p.resume_gate_px
        if estimate is not None:
            # 估计被矛盾作废时也仍是一致性的参照：作废只是不对外输出，不能因此放宽门控
            return estimate.feet, max(p.gate_min_px, p.gate_error_mult*estimate.radius)
        center = self.accepted_feet or self.last_feet
        if center is None:
            return None
        speed = p.gate_speed_stationary_px_s if mode == 'stationary' else p.gate_speed_patrol_px_s
        since = 0. if self.last_seen_ts is None else max(0., ts-self.last_seen_ts)
        return center, min(p.gate_max_px, p.gate_min_px+speed*since)

    # ---- 运动一致性 ----

    def _consistent(self, a: Hit, b: Hit, limit: float) -> bool:
        """两次命中是否是同一个人：屏幕位移应等于世界位移/k + 背景位移。"""
        ds = (b.feet[0]-a.feet[0], b.feet[1]-a.feet[1])
        if a.world is not None and b.world is not None and a.shift is not None and b.shift is not None:
            pred = ((b.world[0]-a.world[0])/self.k+b.shift[0]-a.shift[0],
                    (b.world[1]-a.world[1])/self.k+b.shift[1]-a.shift[1])
            return math.dist(ds, pred) <= limit
        return math.hypot(*ds) <= limit

    def _trusted_region_at(self, feet, regions):
        return next((r for r in regions if r.trusted and r.contains(feet)), None)

    # ---- 主入口 ----

    def step(self, f: Frame) -> Decision:
        if self.tracking:
            decision = self._track(f)
        else:
            decision = self._acquire(f)
        return decision

    def _acquire(self, f: Frame) -> Decision:
        p = self.p
        base = LOST if self.state == LOST else UNKNOWN
        self.hits = [h for h in self.hits if f.ts-h.ts <= p.acquire_window_s]
        if f.wide is None:
            return Decision(ACQUIRING if self.hits else base,
                            reason='acquiring' if self.hits else 'no_strong_evidence')
        strong = [e for e in f.wide if e.strong]
        if len(strong)+sum(e.part == 'rival' for e in f.wide) >= 2:
            return Decision(ACQUIRING if self.hits else base, reason='acquire_multiple_strong')
        if not strong:
            return Decision(ACQUIRING if self.hits else base,
                            reason='acquiring' if self.hits else 'no_strong_evidence')
        ev = strong[0]
        # 可信他人区域只在镜头模型存在时才有；没有区域时跳过这条 ≠ 通过，运动一致性照常要求
        if self._trusted_region_at(ev.feet, f.regions) is not None:
            return Decision(ACQUIRING if self.hits else base, reason='acquire_in_other_region',
                            rejected=[{'feet': list(ev.feet), 'why': 'other_player'}])
        hit = Hit(f.ts, ev.feet, f.world, f.shift)
        if not all(self._consistent(h, hit, p.acquire_residual_px) for h in self.hits):
            self.hits = []
        self.hits.append(hit)
        if len(self.hits) < p.acquire_hits:
            self.state = ACQUIRING
            return Decision(ACQUIRING, reason='acquiring')
        cluster = Cluster(ev.feet, (ev,), frozenset({ev.kind}))
        self.state = LOCKED
        self.hits = []
        self._accept(f.ts, cluster, True)
        return Decision(LOCKED, cluster, 'strong', 'tracked_strong')

    def _accept(self, ts, cluster, strong: bool):
        self.last_seen_ts = ts
        if strong:
            self.last_strong_ts = ts
        self.accepted_feet = cluster.feet
        self.last_feet = cluster.feet
        self._conflict, self.void, self.resume = None, False, None

    def _lose(self) -> None:
        self.reset(LOST)

    def _track(self, f: Frame) -> Decision:
        p = self.p
        gate = f.gate
        est = f.estimate if (f.estimate is not None and self.resume is None) else None
        rejected = []
        # 自己的可行区域：有估计时是估计 ± 误差（加弱一致余量），否则就是门控
        if est is not None:
            own_center, own_r = est.feet, est.radius+p.weak_consistency_px
        elif gate is not None:
            own_center, own_r = gate
        else:
            own_center, own_r = None, 0.
        overlap = own_center is not None and any(
            r.trusted and math.dist((r.x, r.y), own_center) < r.r+own_r for r in f.regions)
        allowed = []
        for c in f.clusters:
            region = self._trusted_region_at(c.feet, f.regions)
            if region is not None and own_center is not None \
                    and math.dist((region.x, region.y), own_center) >= region.r+own_r:
                # 落在与自己明显分离的他人区域里：判为他人，丢弃
                rejected.append({'feet': [round(v, 1) for v in c.feet], 'why': 'other_player'})
                continue
            allowed.append(c)
        weak = [c for c in allowed if not c.strong]
        split = any(math.dist(a.feet, b.feet) > 2*p.cluster_px
                    for i, a in enumerate(weak) for b in weak[i+1:])
        entering = overlap or split
        if entering:
            self._ambiguous_ts = f.ts
        ambiguous = self.state == AMBIGUOUS or entering
        center = own_center if own_center is not None else (gate[0] if gate else (0., 0.))
        strong = sorted((c for c in allowed if c.strong), key=lambda c: math.dist(c.feet, center))
        accepted, level, reason = None, 'none', ''
        if strong:
            accepted, level, reason = strong[0], 'strong', 'tracked_strong'
        elif not ambiguous and weak:
            limit = (est.radius+p.weak_consistency_px) if est is not None else gate[1] if gate else 0.
            consistent = sorted((c for c in weak if math.dist(c.feet, center) <= limit),
                                key=lambda c: math.dist(c.feet, center))
            if self.resume is not None and not f.dot_same:
                consistent = []       # 恢复期：弱证据只在小地图读数与暂停前完全相同时接受
            if consistent:
                accepted, level, reason = consistent[0], 'weak', 'tracked_weak'
            elif est is not None:
                self._note_conflict(weak, center, limit)
        if accepted is not None:
            self._accept(f.ts, accepted, level == 'strong')
            if level == 'strong':
                ambiguous = False       # 接受到强簇立即退出歧义
                self._ambiguous_ts = None
        elif not weak:
            self._conflict = None
        if ambiguous and level != 'strong':
            if not entering and self._ambiguous_ts is not None and f.ts-self._ambiguous_ts >= p.ambiguous_clear_s:
                ambiguous = False
        self.state = AMBIGUOUS if ambiguous else LOCKED
        decision = Decision(self.state, accepted, level, reason, ambiguous, self.void,
                            alone=len(allowed) <= 1, rejected=rejected)
        if accepted is None:
            decision.reason = ('ambiguous_overlap' if overlap else 'ambiguous_clusters' if split
                               else 'visual_conflict' if self.void else '')
        self._challenge(f, gate, decision)
        if decision.switched:
            return decision
        self._expire(f, decision)
        return decision

    def _note_conflict(self, weak, center, limit):
        """门控内有弱簇却与估计不一致：同一位置连续 ``conflict_frames`` 帧就作废估计（§7.5）。"""
        far = min(weak, key=lambda c: math.dist(c.feet, center))
        if self._conflict is not None and math.dist(self._conflict[0], far.feet) <= self.p.cluster_px:
            self._conflict = (far.feet, self._conflict[1]+1)
        else:
            self._conflict = (far.feet, 1)
        if self._conflict[1] >= self.p.conflict_frames:
            self.void = True

    def _challenge(self, f: Frame, gate, decision: Decision):
        """门控外的强簇累计命中；全部条件满足才换人（§6.5）。弱簇永远不能触发切换。"""
        p = self.p
        outside = [e for e in list(f.wide or ())+list(f.local) if e.strong
                   and (gate is None or math.dist(e.feet, gate[0]) > gate[1])]
        self._challenger = [h for h in self._challenger if f.ts-h.ts <= p.challenger_window_s]
        if not outside:
            if self._challenger:
                decision.challenger = {'feet': list(self._challenger[-1].feet), 'hits': len(self._challenger)}
            return
        ev = outside[0]
        hit = Hit(f.ts, ev.feet, f.world, f.shift)
        if self._challenger and not self._same_place(self._challenger[-1], hit):
            self._challenger = []
        self._challenger.append(hit)
        hits = self._challenger
        why = None
        if len(hits) < p.challenger_hits:
            why = 'hits'
        elif self.last_strong_ts is not None and f.ts-self.last_strong_ts < p.challenger_quiet_s:
            why = 'quiet'
        elif self._trusted_region_at(ev.feet, f.regions) is not None:
            why = 'other_region'
        elif not all(self._consistent(hits[0], h, p.acquire_residual_px) for h in hits[1:]):
            why = 'motion'
        decision.challenger = {'feet': [round(v, 1) for v in ev.feet], 'hits': len(hits),
                               'rejected': why}
        if why is not None:
            decision.reason = f'challenger_rejected_{why}'
            return
        cluster = Cluster(ev.feet, (ev,), frozenset({ev.kind}))
        old = self.accepted_feet
        self._challenger = []
        self._ambiguous_ts = None
        self.state = LOCKED
        self._accept(f.ts, cluster, True)
        decision.identity, decision.accepted, decision.level = LOCKED, cluster, 'strong'
        decision.ambiguous, decision.void, decision.switched = False, False, True
        decision.reason = 'identity_switched'
        decision.challenger = dict(decision.challenger, previous=None if old is None else list(old))

    def _same_place(self, a: Hit, b: Hit) -> bool:
        """经背景位移补偿后是否同一位置。"""
        if a.shift is not None and b.shift is not None:
            pa = (a.feet[0]-a.shift[0], a.feet[1]-a.shift[1])
            pb = (b.feet[0]-b.shift[0], b.feet[1]-b.shift[1])
        else:
            pa, pb = a.feet, b.feet
        return math.dist(pa, pb) <= self.p.acquire_residual_px

    def _expire(self, f: Frame, decision: Decision):
        """遮挡与丢失（§6.4）及恢复超时（§6.7）。"""
        p = self.p
        if decision.accepted is not None:
            return
        if self.resume is not None and f.ts >= self.resume['deadline']:
            self._lose()
            decision.identity, decision.reason, decision.became_lost = LOST, 'lost_timeout', True
            return
        since = math.inf if self.last_seen_ts is None else f.ts-self.last_seen_ts
        if f.mode == 'stationary':
            # 定点：只要镜头模型给出的位置可用，身份一直保持，没有时间上限
            if f.estimate_ok and not self.void:
                return
            hold = p.identity_hold_stationary_s
        else:
            hold = p.identity_hold_patrol_s
        if since > hold:
            self._lose()
            decision.identity, decision.reason, decision.became_lost = LOST, 'lost_timeout', True
