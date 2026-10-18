"""``SelfTracker`` 门面：每帧把画面证据、身份状态、镜头模型串成一份 ``SelfObservation``。

数据流（06A §10.1）：
    OtherRegions（pose.others → 屏幕排除区域）
    EvidenceExtractor（门控/整帧搜索 → 候选簇）
    IdentityMachine（建立/跟踪/挑战者/歧义/丢失）
    CameraModel + SceneTracker（视觉锚点 + 背景位移 → 估计位置与误差）
    Appearance（门禁通过时补充整身弱证据）
本模块不发任何按键、不自建线程：只在感知引擎的锁内调用。
"""

from __future__ import annotations

import math
import time
from dataclasses import replace
from pathlib import Path

import numpy as np

from src.player.appearance import Appearance
from src.player.camera import CameraModel
from src.player.contract import OtherRegion, SelfObservation, TrackingContext
from src.player.evidence import EvidenceExtractor
from src.player.identity import (AMBIGUOUS, LOCKED, LOST, Frame as IdentityFrame,
                                 IdentityMachine)
from src.player.scene import SceneTracker
from src.player.templates import PlayerTemplates

# 整帧搜索分几横带执行；带宽按画面高度等分，帧内超预算就留到下一帧
WIDE_BANDS = 4


def _number(seg: dict, key: str, *, lo: float | None = None, hi: float | None = None) -> float:
    if key not in seg:
        raise ValueError(f'缺少配置项 perception.self_tracking.{key}')
    try:
        value = float(seg[key])
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f'配置项 perception.self_tracking.{key} 必须是实数') from None
    if not np.isfinite(value):
        raise ValueError(f'配置项 perception.self_tracking.{key} 必须是有限数')
    if lo is not None and value < lo:
        raise ValueError(f'配置项 perception.self_tracking.{key} 不能小于 {lo}')
    if hi is not None and value > hi:
        raise ValueError(f'配置项 perception.self_tracking.{key} 不能大于 {hi}')
    return value


def _integer(seg: dict, key: str, *, lo: int | None = None) -> int:
    value = _number(seg, key, lo=lo)
    if value != int(value):
        raise ValueError(f'配置项 perception.self_tracking.{key} 必须是整数')
    return int(value)


# 浮点配置：(键, 下限, 上限)；上限 None 表示不限
_FLOAT_KEYS = (
    ('min_dot_confidence', 0., 1.),
    ('glyph_s_max', 0., 255.),
    ('glyph_v_min', 0., 255.),
    ('plate_color_min', 0., 1.),
    ('name_strong_score', 0., 1.),
    ('name_strong_margin', 0., 1.),
    ('name_part_score', 0., 1.),
    ('medal_score', 0., 1.),
    ('hat_score', 0., 1.),
    ('body_score', 0., 1.),
    ('cluster_px', 0., None),
    ('acquire_window_s', 0., None),
    ('acquire_residual_px', 0., None),
    ('gate_min_px', 0., None),
    ('gate_error_mult', 0., None),
    ('gate_speed_patrol_px_s', 0., None),
    ('gate_speed_stationary_px_s', 0., None),
    ('gate_max_px', 0., None),
    ('weak_consistency_px', 0., None),
    ('challenger_window_s', 0., None),
    ('challenger_quiet_s', 0., None),
    ('challenger_scan_s', 0., None),
    ('ambiguous_clear_s', 0., None),
    ('identity_hold_patrol_s', 0., None),
    ('identity_hold_stationary_s', 0., None),
    ('patrol_estimate_max_s', 0., None),
    ('resume_gate_px', 0., None),
    ('resume_timeout_s', 0., None),
    ('max_error_px', 0., None),
    ('max_world_jump_px', 0., None),
    ('anchor_error_strong_px', 0., None),
    ('anchor_error_weak_px', 0., None),
    ('scale_error_ratio', 0., None),
    ('scene_min_features', 0., None),
    ('scene_inlier_ratio', 0., 1.),
    ('scene_spread_x', 0., 1.),
    ('scene_spread_y', 0., 1.),
    ('scene_max_shift_px', 0., None),
    ('scene_rebase_px', 0., None),
    ('scene_rebase_inlier_margin', 0., 1.),
    ('scene_residual_floor_px', 0., None),
    ('others_margin_px', 0., None),
    ('wide_budget_ms', 0., None),
    ('learn_interval_s', 0., None),
    ('learn_ttl_s', 0., None),
    ('learn_similar', 0., 1.),
    ('learn_isolation_px', 0., None),
    ('label_tolerance_px', 0., None),
)

# 整数配置：(键, 下限)
_INT_KEYS = (
    ('acquire_peaks', 1),
    ('acquire_hits', 1),
    ('challenger_hits', 1),
    ('conflict_frames', 1),
    ('learn_max_templates', 0),
)


class SelfParams:
    """``perception.self_tracking`` 段的解析结果；构造时一次性校验，非法值立即抛错。"""

    __slots__ = tuple(key for key, *_ in _FLOAT_KEYS) + tuple(key for key, *_ in _INT_KEYS) + \
        ('scene_self_mask', 'learn_enabled')

    def __init__(self, **values):
        for key, value in values.items():
            setattr(self, key, value)

    @classmethod
    def from_cfg(cls, seg: dict | None) -> 'SelfParams':
        seg = dict(seg or {})
        values: dict[str, object] = {}
        for key, lo, hi in _FLOAT_KEYS:
            values[key] = _number(seg, key, lo=lo, hi=hi)
        for key, lo in _INT_KEYS:
            values[key] = _integer(seg, key, lo=lo)
        if values['acquire_window_s'] <= 0:
            raise ValueError('配置项 perception.self_tracking.acquire_window_s 必须大于 0')
        if values['scene_rebase_px'] <= 0:
            raise ValueError('配置项 perception.self_tracking.scene_rebase_px 必须大于 0')
        from src.player.scene import FLOW_RELIABLE_PX
        if values['scene_rebase_px'] > FLOW_RELIABLE_PX:
            raise ValueError('配置项 perception.self_tracking.scene_rebase_px 不能超过光流可靠'
                             f'覆盖范围（约 {FLOW_RELIABLE_PX:g}px），否则永远等不到换参考')
        try:
            width, height = (int(v) for v in seg['scene_self_mask'])
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ValueError('配置项 perception.self_tracking.scene_self_mask 必须是 [宽, 高] 两个整数') from None
        if width <= 0 or height <= 0:
            raise ValueError('配置项 perception.self_tracking.scene_self_mask 的宽高必须为正')
        values['scene_self_mask'] = (width, height)
        enabled = seg.get('learn_enabled')
        if not isinstance(enabled, bool):
            raise ValueError('配置项 perception.self_tracking.learn_enabled 必须是布尔值')
        values['learn_enabled'] = enabled
        return cls(**values)

    def brief(self) -> dict:
        return {key: getattr(self, key) for key in self.__slots__}


def _finite_pair(value):
    try:
        x, y = (float(v) for v in value)
    except (TypeError, ValueError):
        return None
    return (x, y) if math.isfinite(x) and math.isfinite(y) else None


class SelfTracker:
    """人物识别门面：持有模板、镜头、身份与外观，每帧返回 ``SelfObservation``。"""

    def __init__(self, template_dir, cfg: dict, screen_to_world: float, exclude=None):
        self.params = SelfParams.from_cfg(cfg)
        try:
            scale = float(screen_to_world)
        except (TypeError, ValueError, OverflowError):
            raise ValueError('屏幕↔世界比例必须是实数') from None
        if not math.isfinite(scale) or scale <= 0:
            raise ValueError('屏幕↔世界比例必须是有限正数')
        self.screen_to_world = scale
        self.exclude = tuple(tuple(int(v) for v in box) for box in (exclude or ()))
        self.templates = PlayerTemplates(Path(template_dir), cfg)
        self.missing = tuple(self.templates.missing)
        self.camera = CameraModel(self.params, scale)
        self.scene = SceneTracker(self.params, self.exclude)
        self.appearance = Appearance(self.params, self.templates)
        self.extractor = EvidenceExtractor(self.templates, self.params)
        self.identity = IdentityMachine(self.params, scale)
        self._session = None
        self._pending_reason = ''
        self._paused = False
        self._band = 0
        self._last_scan_ts = None
        self._wide_cache = []        # 上一整圈扫到的强簇（带 detected_ts）
        self._wide_pending = []      # 本圈已扫到的强簇（跨帧累计，带 detected_ts）
        self._challenger_at = None   # 门控外强簇的位置：出现后逐帧在附近复核
        self._challenger_missed = 0
        self._resumed = False        # 暂停恢复窗口尚未接受证据
        self._was_paused = False
        self._paused_world = None    # 暂停前的世界坐标（恢复门控中心）
        self._frames = 0
        self.diag: dict = {}

    # ---- 生命周期 ----
    @property
    def ready(self) -> bool:
        return self.templates.ready

    def reset(self, reason: str) -> None:
        self.identity.reset(reason)
        self.camera.reset()
        self.scene.reset()
        self.appearance.reset()
        self._band = 0
        self._last_scan_ts = None
        self._wide_cache = []
        self._wide_pending = []
        self._challenger_at = None
        self._challenger_missed = 0
        self._resumed = self._was_paused = False
        self._paused_world = None
        self._pending_reason = str(reason or 'reset')
        self._session = None

    # ---- 主入口 ----
    def update(self, frame: np.ndarray, pose, context: TrackingContext, ts: float,
               frame_id: int, mob_boxes=()) -> SelfObservation:
        if not isinstance(context, TrackingContext):
            raise ValueError('SelfTracker.update 需要 TrackingContext')
        if frame is None or getattr(frame, 'size', 0) == 0:
            raise ValueError('SelfTracker.update 需要非空画面')
        self._frames += 1
        if self._session != context.session:
            first_frame = self._session is None
            self._session = context.session
            if not first_frame:
                # 会话代号变化 = 新会话：身份、锚点、外观全部清空
                self.reset('session_changed')
                self._session = context.session
            self._pending_reason = self._pending_reason or 'session_changed'
        if not self.templates.ready:
            return self._unusable(ts, frame_id, 'templates_missing', context)
        if context.mode == 'paused':
            trusted = self._pose_trusted(pose)
            self.identity.pause(self._pose_world(pose) if trusted else None, ts)
            self._was_paused = True
            self._paused_world = self.identity.anchor_world
            return self._unusable(ts, frame_id, 'paused', context)
        if self._was_paused:
            # §6.7：恢复后旧背景参考画面已作废（暂停期间镜头可能已经移动）
            self._was_paused = False
            self._resumed = True
            self.scene.reset()
        self._paused = False
        world = self._pose_world(pose)
        trusted = self._pose_trusted(pose)
        shift, scene_residual, scene_reason = self._measure_scene(frame, pose, mob_boxes)
        estimate, estimate_reason = self._estimate(world, shift, scene_residual, pose, frame,
                                                   trusted)
        gate = self._gate(estimate, context, ts)
        regions = self._others_regions(pose, estimate, shift)
        candidates = self._collect(frame, gate, context, ts, regions, world, estimate)
        self.diag = {'scene_ok': shift is not None, 'estimate_ok': estimate is not None,
                     'gate': gate is not None, 'regions': len(regions),
                     'candidates': len(candidates['strong']) + len(candidates['weak_in_gate'])}
        identity_frame = IdentityFrame(
            ts=ts, mode=context.mode, strong=candidates['strong'],
            strong_in_gate=candidates['strong_in_gate'],
            weak_in_gate=candidates['weak_in_gate'], gate=gate,
            estimate=estimate, estimate_reason=estimate_reason or scene_reason,
            pose_world=world, pose_trusted=trusted, shift=shift,
            others=regions, frame_size=frame.shape[:2], resume=self._resumed,
            resumed_world=self._paused_world)
        decision = self.identity.update(identity_frame)
        if decision.lost:
            # §6.4/§9：本帧发生了丢失（包括同一帧又重建）→ 在线外观模板作废
            self.appearance.reset()
            self.extractor.learned_body = ()
        # 锚点必须落在“小地图可信”的帧上：世界坐标带系统偏差时重建原点会把偏差写进镜头模型
        if decision.anchor is not None and decision.feet_world is not None and trusted:
            self.camera.anchor(decision.feet_world, decision.feet_screen, ts,
                               strong=decision.strong_accepted)
            self.scene.anchor(frame, feet_screen=decision.feet_screen, mob_boxes=mob_boxes)
        self._learn(frame, decision, context, ts, regions, candidates['in_gate'])
        if decision.seen or decision.lost:
            self._resumed = False
        return self._observation(ts, frame_id, context, decision, regions)

    # ---- 输入整理 ----
    @staticmethod
    def _pose_world(pose):
        if pose is None or not getattr(pose, 'ok', False):
            return None
        return _finite_pair((getattr(pose, 'x', None), getattr(pose, 'feet_y', None)))

    def _pose_trusted(self, pose) -> bool:
        if pose is None or not getattr(pose, 'ok', False):
            return False
        minimap = getattr(pose, 'minimap', None)
        if minimap is None or not getattr(minimap, 'ok', False):
            return False
        if getattr(minimap, 'ambiguous', True) or getattr(minimap, 'offset_from_hold', True):
            return False
        if getattr(minimap, 'confidence', 0.) < self.params.min_dot_confidence:
            return False
        return all(isinstance(v, (int, float)) and math.isfinite(v)
                   for v in (getattr(pose, 't', math.nan), getattr(pose, 'raw_x', math.nan),
                             getattr(pose, 'raw_y', math.nan)))

    def _measure_scene(self, frame, pose, mob_boxes):
        if not self.scene.has_reference:
            return None, 0., 'no_reference'
        if self._pose_world(pose) is None:
            return None, 0., 'pose_unavailable'
        measured = self.scene.measure(frame, feet_screen=self.identity.anchor_screen,
                                      mob_boxes=mob_boxes)
        if not measured.ok:
            return None, 0., 'scene_unmeasured'
        return (measured.dx, measured.dy), self.scene.residual + measured.residual, ''

    def _estimate(self, world, shift, scene_residual, pose, frame, trusted: bool):
        if world is None:
            return None, 'pose_unavailable'
        if not self.camera.anchored:
            return None, 'no_anchor'
        if shift is None:
            return None, 'scene_unmeasured'
        if not trusted:
            return None, 'pose_untrusted'
        height, width = frame.shape[:2]
        estimate = self.camera.estimate(world, shift, pose_step=getattr(pose, 'step', None),
                                        scene_residual=scene_residual,
                                        frame_size=(width, height))
        return (None, estimate.reason) if not estimate.usable else (estimate, '')

    def _gate(self, estimate, context: TrackingContext, ts: float):
        if estimate is not None:
            radius = min(self.params.gate_max_px,
                         max(self.params.gate_min_px,
                             self.params.gate_error_mult * max(estimate.error)))
            return (estimate.feet_screen[0], estimate.feet_screen[1], radius)
        anchor = self.identity.anchor_screen
        if anchor is None or self.identity.last_seen_ts is None:
            return None
        gap = max(0., ts - self.identity.last_seen_ts)
        speed = (self.params.gate_speed_stationary_px_s if context.mode == 'stationary'
                 else self.params.gate_speed_patrol_px_s)
        radius = min(self.params.gate_max_px, self.params.gate_min_px + speed * gap)
        return (anchor[0], anchor[1], radius)

    def _others_regions(self, pose, estimate, shift) -> tuple:
        dots = getattr(pose, 'others', ()) or ()
        if not dots or shift is None or not self.camera.anchored:
            return ()
        origin = self.camera.origin(shift)
        margin = self.params.others_margin_px
        error = max(estimate.error) if estimate is not None else self.params.max_error_px
        step = getattr(pose, 'step', None)
        quantum = (max(step) / 2. / self.screen_to_world) if step else 0.
        regions = []
        for dot in dots:
            world = getattr(dot, 'world_feet', None)
            if world is None:
                continue
            regions.append(OtherRegion((world[0] - origin[0]) / self.screen_to_world,
                                       (world[1] - origin[1]) / self.screen_to_world,
                                       error + margin + quantum, dot.kind,
                                       bool(getattr(dot, 'confirmed', False)
                                            and not getattr(dot, 'ambiguous', False))))
        return tuple(regions)

    # ---- 搜索 ----
    def _inside_exclude(self, feet) -> bool:
        return any(x <= feet[0] < x + w and y <= feet[1] < y + h
                   for (x, y, w, h) in self.exclude)

    def _template_extent(self) -> tuple[int, int]:
        heights = [1]
        widths = [1]
        for image in (self.templates.nametag, self.templates.medal, self.templates.body):
            if image is not None:
                heights.append(int(image.shape[0]))
                widths.append(int(image.shape[1]))
        for feature in self.templates.feature:
            heights.append(int(feature.image.shape[0]))
            widths.append(int(feature.image.shape[1]))
        return max(widths), max(heights)

    def _wide_scan(self, frame, now: float, ts: float):
        """整帧只找强簇：按横带分帧执行，**只返回本帧扫到的结果**（带 detected_ts）。

        §5.4 要求“剩余区域留到下一帧继续扫”，不是复用旧结果：跨帧缓存会把同一次检测
        重复计成多次命中（建立身份、挑战者、锚点都会被污染）。
        """
        height, width = frame.shape[:2]
        band_height = max(1, height // WIDE_BANDS)
        pad = self._template_extent()[1]
        deadline = now + self.params.wide_budget_ms / 1000.
        # 建立/丢失时多扫一条横带，保证 4 条带在两帧内走完（否则 3 次命中凑不进 1 秒窗口）
        minimum = 2 if self.identity.state not in (LOCKED, AMBIGUOUS) else 1
        found = []
        scanned = 0
        while scanned < WIDE_BANDS:
            top = self._band * band_height
            bottom = height if self._band == WIDE_BANDS - 1 else min(height, top + band_height)
            region = (0, max(0, top - pad), width, min(height, bottom + pad))
            found.extend(replace(cluster, detected_ts=ts)
                         for cluster in self.extractor.strong_clusters(frame, region))
            self._band = (self._band + 1) % WIDE_BANDS
            scanned += 1
            if self._band == 0:
                break
            if scanned >= minimum and time.perf_counter() > deadline:
                break
        return [cluster for cluster in self._dedupe(found)
                if not self._inside_exclude(cluster.feet)]

    @staticmethod
    def _dedupe(clusters, radius: float = 4.):
        result = []
        for cluster in clusters:
            if all(math.dist(cluster.feet, kept.feet) > radius for kept in result):
                result.append(cluster)
        return result

    def _collect(self, frame, gate, context, ts, regions, world, estimate) -> dict:
        state = self.identity.state
        strong, weak_in_gate = [], []
        tracking = state in (LOCKED, AMBIGUOUS)
        in_gate = 0
        if tracking and gate is not None:
            pad_x, pad_y = self._template_extent()
            region = (gate[0] - gate[2] - pad_x, gate[1] - gate[2] - pad_y,
                      gate[0] + gate[2] + pad_x, gate[1] + gate[2] + pad_y)
            clusters = [replace(cluster, detected_ts=ts)
                        for cluster in self.extractor.clusters(frame, region)]
            for cluster in clusters:
                distance = math.dist(cluster.feet, (gate[0], gate[1]))
                if distance <= gate[2]:
                    in_gate += 1
                if cluster.strong:
                    strong.append(cluster)
                elif distance <= gate[2]:
                    weak_in_gate.append(cluster)
        # 门控外强簇：整帧扫描负责发现，发现后逐帧在它附近复核（默认配置下也凑得够命中）
        if tracking and self._challenger_at is not None:
            pad_x, pad_y = self._template_extent()
            radius = self.params.gate_max_px
            region = (self._challenger_at[0] - radius - pad_x,
                      self._challenger_at[1] - radius - pad_y,
                      self._challenger_at[0] + radius + pad_x,
                      self._challenger_at[1] + radius + pad_y)
            probed = [replace(cluster, detected_ts=ts)
                      for cluster in self.extractor.strong_clusters(frame, region)]
            probed = [cluster for cluster in probed
                      if not self._inside_exclude(cluster.feet)
                      and (gate is None or math.dist(cluster.feet, (gate[0], gate[1])) > gate[2])]
            if probed:
                strong.extend(probed)
                self._challenger_at = min(probed, key=lambda c: math.dist(
                    c.feet, self._challenger_at)).feet
                self._challenger_missed = 0
            else:
                self._challenger_missed += 1
                if self._challenger_missed > 2:
                    self._challenger_at = None
                    self._challenger_missed = 0
        need_wide = not tracking
        if tracking and (self._last_scan_ts is None
                         or ts - self._last_scan_ts >= self.params.challenger_scan_s):
            need_wide = True
        if need_wide:
            self._last_scan_ts = ts
            known = {(round(cluster.feet[0], 1), round(cluster.feet[1], 1)) for cluster in strong}
            for cluster in self._wide_scan(frame, time.perf_counter(), ts):
                key = (round(cluster.feet[0], 1), round(cluster.feet[1], 1))
                if key not in known:
                    strong.append(cluster)
                    known.add(key)
        # 只把本帧检测到的簇交给身份状态机（跨帧缓存不重复计命中）
        strong = [cluster for cluster in strong if cluster.detected_ts == ts]
        if gate is not None:
            inside = [cluster for cluster in strong
                      if math.dist(cluster.feet, (gate[0], gate[1])) <= gate[2]]
            outside = [cluster for cluster in strong
                       if math.dist(cluster.feet, (gate[0], gate[1])) > gate[2]]
        else:
            inside, outside = [], list(strong)
        if inside:
            # 自己已经看见：不再追挑战者
            self._challenger_at = None
            self._challenger_missed = 0
        elif outside:
            # 本帧又看到门控外的强簇：记下位置，下一帧开始在它附近逐帧复核
            self._challenger_at = outside[0].feet
            self._challenger_missed = 0
        del world, estimate
        return {'strong': tuple(inside + outside), 'strong_in_gate': tuple(inside),
                'weak_in_gate': tuple(weak_in_gate), 'in_gate': in_gate}

    # ---- 学习与输出 ----
    def _learn(self, frame, decision, context, ts, regions, in_gate) -> None:
        if not decision.learn or decision.feet_screen is None:
            return
        feet_offset = self.templates.feet_offset
        if feet_offset is None:
            return
        nametag_center = (decision.feet_screen[0] - feet_offset[0],
                          decision.feet_screen[1] - feet_offset[1])
        self.appearance.maybe_learn(frame, decision.feet_screen, nametag_center, ts,
                                    identity=decision.identity, evidence=decision.evidence,
                                    mode=context.mode, others=regions, clusters=in_gate)
        self.extractor.learned_body = self.appearance.templates_for_match()

    def _unusable(self, ts, frame_id, reason, context) -> SelfObservation:
        return SelfObservation(ts=ts, frame_id=frame_id, identity='unknown', seen=False,
                               evidence='none', position='unusable', reason=reason,
                               diag={'session': context.session, 'mode': context.mode})

    def _observation(self, ts, frame_id, context, decision, regions) -> SelfObservation:
        identity = decision.identity
        reason = decision.reason
        if identity in ('unknown', 'acquiring') and self._pending_reason:
            reason, self._pending_reason = self._pending_reason, ''
        position = decision.position
        feet_screen = decision.feet_screen if position != 'unusable' else None
        feet_world = decision.feet_world if position != 'unusable' else None
        error = decision.error if position != 'unusable' else None
        if position != 'unusable' and (feet_screen is None or feet_world is None or error is None):
            position, feet_screen, feet_world, error = 'unusable', None, None, None
        diag = dict(decision.diag)
        diag.update({'session': context.session, 'mode': context.mode,
                     'state': self.identity.state, 'frames': self._frames,
                     'appearance': len(self.appearance.learned)})
        diag.update(self.diag)
        return SelfObservation(ts=ts, frame_id=frame_id, identity=identity,
                               seen=bool(decision.seen) and position != 'unusable',
                               evidence=decision.evidence if position != 'unusable' else 'none',
                               position=position, feet_screen=feet_screen,
                               feet_world=feet_world, error_screen=error,
                               nametag_box=decision.nametag_box if decision.seen else None,
                               body_box=decision.body_box if decision.seen else None,
                               others=regions, last_seen_ts=self.identity.last_seen_ts,
                               last_strong_ts=self.identity.last_strong_ts,
                               reason=reason, diag=diag)
