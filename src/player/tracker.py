"""人物识别门面 ``SelfTracker``：每帧把画面证据、身份状态、镜头模型串成一份 ``SelfObservation``（06A §10.1）。

只在 ``PerceptionEngine._process`` 的锁内调用，不建线程，不发按键。
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, fields
from pathlib import Path

import cv2
import numpy as np

from src.player.appearance import Appearance
from src.player.camera import CameraModel
from src.player.contract import ConfigReader, SelfObservation, TrackingContext, finite
from src.player.evidence import EvidenceExtractor, cluster
from src.player.identity import AMBIGUOUS, LOCKED, LOST, UNKNOWN, Frame, IdentityMachine
from src.player.others import screen_regions
from src.player.scene import SceneTracker, exclusion_mask
from src.player.templates import PlayerTemplates


@dataclass(frozen=True)
class SelfTrackingParams:
    """``perception.self_tracking`` 段；构造时一次性校验，非法值抛中文 ``ValueError``。"""
    min_dot_confidence: float
    glyph_s_max: float
    glyph_v_min: float
    plate_color_min: float
    plate_color_tol: float
    name_strong_score: float
    name_strong_margin: float
    name_part_score: float
    medal_score: float
    hat_score: float
    body_score: float
    body_block_score: float
    body_blocks_min: int
    cluster_px: float
    region_peaks: int
    acquire_peaks: int
    acquire_hits: int
    acquire_window_s: float
    acquire_residual_px: float
    gate_min_px: float
    gate_error_mult: float
    gate_speed_patrol_px_s: float
    gate_speed_stationary_px_s: float
    gate_max_px: float
    weak_consistency_px: float
    challenger_hits: int
    challenger_window_s: float
    challenger_quiet_s: float
    challenger_scan_s: float
    challenger_local_px: float
    ambiguous_clear_s: float
    identity_hold_patrol_s: float
    identity_hold_stationary_s: float
    patrol_estimate_max_s: float
    resume_gate_px: float
    resume_timeout_s: float
    max_error_px: float
    max_world_jump_px: float
    anchor_error_strong_px: float
    anchor_error_weak_px: float
    scale_error_ratio: float
    conflict_frames: int
    scene_min_features: int
    scene_max_features: int
    scene_fb_px: float
    scene_inlier_px: float
    scene_inlier_ratio: float
    scene_spread_x: float
    scene_spread_y: float
    scene_max_shift_px: float
    scene_rebase_px: float
    scene_rebase_inlier_margin: float
    scene_residual_floor_px: float
    scene_self_mask: tuple
    others_margin_px: float
    wide_budget_ms: float
    wide_bands: int
    coarse_scale: float
    coarse_score: float
    learn_enabled: bool
    learn_interval_s: float
    learn_max_templates: int
    learn_ttl_s: float
    learn_similar: float
    learn_isolation_px: float
    learn_body_size: tuple
    label_tolerance_px: float

    @classmethod
    def from_cfg(cls, section) -> 'SelfTrackingParams':
        r = ConfigReader(section, 'perception.self_tracking')
        unit = dict(lo=0, hi=1)
        ints = {'body_blocks_min': dict(lo=1, hi=4), 'region_peaks': dict(lo=1),
                'acquire_peaks': dict(lo=1), 'acquire_hits': dict(lo=1), 'challenger_hits': dict(lo=1),
                'conflict_frames': dict(lo=1), 'scene_min_features': dict(lo=3),
                'scene_max_features': dict(lo=3), 'wide_bands': dict(lo=1),
                'learn_max_templates': dict(lo=1)}
        scores = ('min_dot_confidence', 'plate_color_min', 'name_strong_score', 'name_strong_margin',
                  'name_part_score', 'medal_score', 'hat_score', 'body_score', 'body_block_score',
                  'scene_inlier_ratio', 'scene_spread_x', 'scene_spread_y', 'scene_rebase_inlier_margin',
                  'coarse_score', 'learn_similar')
        positive = ('cluster_px', 'acquire_window_s', 'acquire_residual_px', 'gate_min_px', 'gate_error_mult',
                    'gate_max_px', 'challenger_window_s', 'challenger_scan_s', 'challenger_local_px',
                    'identity_hold_patrol_s', 'identity_hold_stationary_s', 'patrol_estimate_max_s',
                    'resume_gate_px', 'resume_timeout_s', 'max_error_px', 'max_world_jump_px',
                    'scene_fb_px', 'scene_inlier_px', 'scene_max_shift_px', 'scene_rebase_px',
                    'wide_budget_ms', 'learn_interval_s', 'learn_ttl_s', 'label_tolerance_px')
        values = {}
        for f in fields(cls):
            name = f.name
            if name in ints:
                values[name] = r.integer(name, **ints[name])
            elif name in ('scene_self_mask', 'learn_body_size'):
                values[name] = r.pair(name, positive=True)
            elif name == 'learn_enabled':
                values[name] = r.flag(name)
            elif name in scores:
                values[name] = r.number(name, **unit)
            elif name in positive:
                values[name] = r.number(name, positive=True)
            elif name == 'coarse_scale':
                values[name] = r.number(name, lo=.1, hi=1)
            elif name in ('glyph_s_max', 'glyph_v_min', 'plate_color_tol'):
                values[name] = r.number(name, lo=0, hi=255)
            else:
                values[name] = r.number(name, lo=0)
        params = cls(**values)
        for low, high in (('gate_min_px', 'gate_max_px'), ('name_part_score', 'name_strong_score'),
                          ('anchor_error_strong_px', 'anchor_error_weak_px'),
                          ('scene_min_features', 'scene_max_features'),
                          ('scene_rebase_px', 'scene_max_shift_px')):
            if getattr(params, low) > getattr(params, high):
                raise ValueError(f'配置项 perception.self_tracking.{low} 不能大于 {high}')
        return params


def _world(pose):
    if pose is None or not getattr(pose, 'ok', False):
        return None
    x, y = getattr(pose, 'x', None), getattr(pose, 'feet_y', None)
    return (float(x), float(y)) if finite(x, y) else None


def _camera_world(pose):
    """镜头模型用的世界脚底：x 取黄点原始读数（不经 Kalman），y 取脚底。

    Kalman 在移动、跳跃时有滞后；在移动中建立的锚点会把滞后固化成持续的偏差（实测 12~16 px），
    而误差预算里只有小地图量化项（step/2），没有滞后项。原始读数的误差正好就是量化项。
    """
    if pose is None or not getattr(pose, 'ok', False):
        return None
    x, y = getattr(pose, 'raw_x', None), getattr(pose, 'feet_y', None)
    return (float(x), float(y)) if finite(x, y) else None


def _grounded(pose) -> bool:
    """站在平台上：脚底 y 是平台表面。空中/绳上的 y 是黄点加固定偏移，不能用来建立锚点。"""
    return bool(pose is not None and getattr(pose, 'ok', False)
                and isinstance(getattr(pose, 'platform_id', None), int) and getattr(pose, 'rope_id', None) is None)


def _dot_trusted(pose, threshold: float) -> bool:
    mm = getattr(pose, 'minimap', None) if pose is not None else None
    return bool(pose is not None and pose.ok and mm is not None and getattr(mm, 'ok', False)
                and finite(mm.confidence) and mm.confidence >= threshold
                and not mm.ambiguous and not mm.offset_from_hold)


def _dot_reading(pose):
    mm = getattr(pose, 'minimap', None) if pose is not None else None
    if mm is None or not getattr(mm, 'ok', False):
        return None
    return (tuple(mm.offset) if mm.offset is not None else None,
            tuple(mm.dot_local) if mm.dot_local is not None else None)


class SelfTracker:
    def __init__(self, template_dir: Path, cfg: dict, screen_to_world: float, exclude=()):
        self.p = SelfTrackingParams.from_cfg(cfg)
        self.k = float(screen_to_world)
        self.exclude = tuple(tuple(v) for v in (exclude or ()))
        self.templates = PlayerTemplates(template_dir, self.p.glyph_s_max, self.p.glyph_v_min)
        self.extractor = EvidenceExtractor(self.templates, self.p, self.exclude) if self.templates.ready else None
        self.camera = CameraModel(self.p, self.k)
        self.scene = SceneTracker(self.p)
        self.identity = IdentityMachine(self.p, self.k)
        self.appearance = Appearance(self.p, self.extractor) if self.extractor else None
        self._session = None
        self._paused_at = None
        self._paused_reading = None
        self._prev_world = None
        self._shape = None
        self._last_wide = None
        self._last_reading = None

    @property
    def ready(self) -> bool:
        return self.templates.ready

    @property
    def missing(self) -> list[str]:
        return list(self.templates.missing)

    def reset(self, reason: str = '') -> None:
        self.identity.reset(UNKNOWN)
        self.camera.reset()
        self.scene.reset()
        if self.appearance is not None:
            self.appearance.reset()
        if self.extractor is not None:
            self.extractor.reset_scan()
        self._prev_world = None
        self._last_wide = None
        self._paused_at = None
        self._reset_reason = reason

    def _lose_visual_model(self):
        self.camera.reset()
        self.scene.reset()
        if self.appearance is not None:
            self.appearance.reset()

    def locate_once(self, frame: np.ndarray):
        """离线实验脚本用：单帧整帧找**唯一**的强整牌名字，返回 (脚底, 名牌框) 或 None。

        不经过身份状态机、不改变任何跟踪状态；运行时一律走 ``update``。
        """
        if not self.ready:
            return None
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        self.extractor.reset_scan()
        found, _ = self.extractor.wide_scan(gray, frame, float('inf'), self.extractor.coarse_inputs(gray))
        self.extractor.reset_scan()
        strong = [e for e in found if e.strong]
        if len(strong) != 1:
            return None
        return strong[0].feet, self.extractor.nametag_box(strong[0].feet)

    # ---- 输出 ----

    def _observation(self, ts, frame_id, reason, *, identity=None, seen=False, evidence='none',
                     position='unusable', feet=None, world=None, error=None, regions=(),
                     tag=None, body=None, diag=None) -> SelfObservation:
        m = self.identity
        return SelfObservation(ts=float(ts), frame_id=int(frame_id),
                               identity=identity or m.state, seen=seen, evidence=evidence,
                               position=position, feet_screen=feet, feet_world=world,
                               error_screen=error, nametag_box=tag, body_box=body,
                               others=tuple(regions), last_seen_ts=m.last_seen_ts,
                               last_strong_ts=m.last_strong_ts, reason=reason, diag=diag or {})

    def update(self, frame: np.ndarray, pose, context: TrackingContext, ts: float, frame_id: int,
               mob_boxes=()) -> SelfObservation:
        if not isinstance(context, TrackingContext):
            raise ValueError('SelfTracker.update 需要 TrackingContext')
        if not finite(ts):
            raise ValueError('帧时间必须是有限数')
        started = time.perf_counter()
        if not self.ready:
            return SelfObservation(ts=float(ts), frame_id=int(frame_id), identity='unknown', seen=False,
                                   evidence='none', position='unusable', feet_screen=None,
                                   feet_world=None, error_screen=None, reason='templates_missing',
                                   diag={'missing': self.missing})
        note = None
        if self._session is not None and context.session != self._session:
            self.reset('session_changed')
            note = 'session_changed'
        self._session = context.session
        if getattr(self, '_reset_reason', '') == 'map_changed':
            note = 'map_changed'
        self._reset_reason = ''
        if context.mode == 'paused':
            # 暂停：不做检测，身份冻结，不输出任何位置
            if self._paused_at is None:
                self._paused_at = ts
                self._paused_reading = self._last_reading
            return self._observation(ts, frame_id, 'paused')
        if self._paused_at is not None:
            self.identity.shift_time(max(0., ts-self._paused_at))
            # 暂停期间镜头可能已经变了：背景参考作废，只在暂停前位置附近重新接受证据
            self.camera.reset()
            self.scene.reset()
            self.identity.begin_resume(ts)
            self._paused_at = None
            self._prev_world = None
        if frame.ndim != 3 or frame.shape[2] != 3:
            raise ValueError('画面必须是 BGR 三通道')
        if self._shape is not None and frame.shape[:2] != self._shape:
            # 分辨率变化：旧的屏幕坐标全部失效，重新建立身份
            self.reset('shape_changed')
            note = 'shape_changed'
        self._shape = frame.shape[:2]
        obs = self._update(frame, pose, context, ts, frame_id, mob_boxes, note)
        obs.diag['ms'] = round((time.perf_counter()-started)*1000, 2)
        if isinstance(obs.diag.get('stages_ms'), dict):
            obs.diag['stages_ms'] = {k: round(v, 1) for k, v in obs.diag['stages_ms'].items()}
        return obs

    def _update(self, frame, pose, context, ts, frame_id, mob_boxes, note):
        p, m = self.p, self.identity
        mode = context.mode
        # 时限口径：没有运行会话（idle）时工具不按键、不攻击，人物多半站着被观察——按定点规则，
        # 遮挡估计不设时间上限（位置依据照常逐帧核验）；巡逻/脱困才用短时限
        limits = 'stationary' if mode in ('stationary', 'idle') else mode
        world = _world(pose)
        cam_world = _camera_world(pose)
        trusted = _dot_trusted(pose, p.min_dot_confidence)
        reading = _dot_reading(pose)
        self._last_reading = reading
        jump = (world is not None and self._prev_world is not None
                and math.dist(world, self._prev_world) > p.max_world_jump_px)
        if world is not None:
            self._prev_world = world
        step = getattr(pose, 'step', None) if pose is not None else None
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        mm = getattr(pose, 'minimap', None) if pose is not None else None
        rects = list(self.exclude)+[tuple(b) for b in mob_boxes if b is not None and finite(*b)]
        if mm is not None and getattr(mm, 'inner_box', None) is not None:
            rects.append(tuple(mm.inner_box))
        mask = exclusion_mask(gray.shape, rects, m.last_feet, p.scene_self_mask)
        clock = time.perf_counter()
        shift = self.scene.measure(gray, mask) if self.scene.ready else None
        stages = {'scene': (time.perf_counter()-clock)*1000}
        est = (self.camera.estimate(cam_world, shift, step)
               if cam_world is not None and self.camera.anchored else None)
        h, w = gray.shape
        # 估计位置的几何条件（§7.4 第 2~6 条）；第 7 条巡逻时限单独判断
        why_not = None
        if world is None or cam_world is None:
            why_not = 'pose_unavailable'
        elif jump:
            why_not = 'world_jump'
        elif not trusted:
            why_not = 'dot_untrusted'
        elif shift is None or not shift.ok:
            why_not = 'scene_unmeasured'
        elif est is None:
            why_not = 'scene_unmeasured'
        elif max(est.error) > p.max_error_px:
            why_not = 'error_over_limit'
        elif not (0 <= est.feet[0] < w and 0 <= est.feet[1] < h):
            why_not = 'out_of_frame'
        geo_ok = why_not is None
        estimate_ok = geo_ok
        if geo_ok and limits != 'stationary' and m.last_seen_ts is not None \
                and ts-m.last_seen_ts > p.patrol_estimate_max_s:
            estimate_ok, why_not = False, 'estimate_expired'
        error = est.radius if est is not None else self.camera.anchor_error
        regions = screen_regions(getattr(pose, 'others', ()) if pose is not None else (),
                                 self.camera, shift, error, p.others_margin_px, step, self.k)
        diag = {'scene': None if shift is None else shift.brief()}
        # 分阶段耗时（诊断，实机性能分析用）；字典引用在后面继续填
        diag['stages_ms'] = stages
        if note:
            diag['note'] = note

        gate = m.gate(est if geo_ok else None, ts, limits)
        clusters, names = [], []
        learned = self.appearance.templates(ts) if self.appearance else ()
        if gate is not None:
            clock = time.perf_counter()
            names, weak = self.extractor.track(gray, frame, gate[0], gate[1], learned)
            stages['track'] = (time.perf_counter()-clock)*1000
            diag['learned'] = len(learned)
            clusters = cluster(names+weak, p.cluster_px)
            diag['gate'] = [round(gate[0][0], 1), round(gate[0][1], 1), round(gate[1], 1)]
            diag['clusters'] = [c.brief() for c in clusters[:6]]
        wide = None
        if not m.tracking or self._last_wide is None or ts-self._last_wide >= p.challenger_scan_s:
            clock = time.perf_counter()
            found, complete = self.extractor.wide_scan(gray, frame, p.wide_budget_ms,
                                                       self.extractor.coarse_inputs(gray))
            stages['wide'] = (time.perf_counter()-clock)*1000
            if complete:
                wide, self._last_wide = found, ts
                diag['wide'] = [{'feet': [round(v, 1) for v in e.feet], 'score': round(e.score, 3),
                                 'strong': e.strong} for e in found if e.score >= p.name_part_score][:6]
        local = []
        pending = m._challenger[-1] if m._challenger else None
        if m.tracking and pending is not None and wide is None:
            # 挑战者出现后逐帧局部复核，而不是等下一次整帧扫描
            center = pending.feet
            if pending.shift is not None and shift is not None and shift.ok:
                center = (center[0]+shift.dx-pending.shift[0], center[1]+shift.dy-pending.shift[1])
            local = self.extractor.local_names(gray, frame, center, p.challenger_local_px)
        if not m.tracking and wide and any(e.strong for e in wide) and not self.scene.ready:
            # 建立身份时就开始测背景位移：后续命中要用“世界位移/k + 背景位移”核对是不是同一个人
            ev = next(e for e in wide if e.strong)
            if self.scene.set_reference(gray, exclusion_mask(gray.shape, rects, ev.feet, p.scene_self_mask)):
                from src.player.scene import SceneShift
                shift = SceneShift(True)
        shift_xy = (shift.dx, shift.dy) if shift is not None and shift.ok else None
        was_tracking = m.tracking
        decision = m.step(Frame(ts, limits, clusters, wide, local, est if geo_ok else None, estimate_ok,
                                regions, world, shift_xy, gate,
                                dot_same=reading is not None and reading == self._paused_reading))
        if decision.rejected:
            diag['rejected'] = decision.rejected
        if decision.challenger:
            diag['challenger'] = decision.challenger
        if decision.became_lost or (was_tracking and not m.tracking):
            self._lose_visual_model()
        if decision.switched and self.appearance is not None:
            self.appearance.reset()
        if est is not None:
            diag['estimate'] = {'feet': [round(v, 1) for v in est.feet],
                                'error': [round(v, 2) for v in est.error]}
        accepted = decision.accepted
        if accepted is not None:
            return self._seen(frame, gray, rects, ts, frame_id, mode, decision, world, shift,
                              est if estimate_ok else None, regions, diag, cam_world, _grounded(pose))
        reason = decision.reason
        if m.state in (LOCKED, AMBIGUOUS) and estimate_ok and not decision.void:
            m.last_feet = est.feet
            return self._observation(ts, frame_id, reason or 'occluded_estimated', position='estimated',
                                     feet=est.feet, world=world, error=est.error, regions=regions,
                                     diag=diag)
        if m.state in (LOCKED, AMBIGUOUS):
            reason = reason or why_not or 'occluded_unusable'
        else:
            reason = note or reason or 'no_strong_evidence'
        return self._observation(ts, frame_id, reason, regions=regions, diag=diag)

    def _seen(self, frame, gray, rects, ts, frame_id, mode, decision, world, shift, est, regions, diag,
              cam_world=None, grounded=True):
        p, m = self.p, self.identity
        c = decision.accepted
        strong = decision.level == 'strong'
        feet = c.feet
        tag = self.extractor.nametag_box(feet)
        body_ev = next((e for e in c.evidence if e.kind == 'body'), None)
        body = body_ev.box if body_ev is not None else self.extractor.body_box(feet)
        if world is None:
            # 看见了自己但没有可信定位：身份照常维持，位置不可用（不能建立锚点）
            return self._observation(ts, frame_id, 'pose_unavailable', seen=True,
                                     evidence=decision.level, regions=regions, tag=tag, body=body,
                                     diag=diag)
        error = None
        if not grounded or cam_world is None:
            # 空中/绳上：脚底 y 不可靠，不建立/重建锚点；已有锚点继续由背景位移维持
            diag['anchor'] = 'skipped_airborne'
            base = p.anchor_error_strong_px if strong else p.anchor_error_weak_px
            error = (base, base) if est is None else (max(base, est.error[0]), max(base, est.error[1]))
        elif not strong and est is not None:
            # 已有镜头估计时，弱证据只确认、不重建锚点：它可能是贴着自己的别人，
            # 不能让它把镜头模型拖走；误差也不因弱证据缩小
            error = (max(p.anchor_error_weak_px, est.error[0]), max(p.anchor_error_weak_px, est.error[1]))
        elif shift is not None and shift.ok:
            self.camera.anchor(feet, cam_world, strong, shift)
        else:
            mask = exclusion_mask(gray.shape, rects, feet, p.scene_self_mask)
            self.scene.set_reference(gray, mask)
            self.camera.anchor(feet, cam_world, strong, None)
        m.last_feet = feet
        if strong and self.appearance is not None:
            why = self.appearance.gate(decision, mode, regions, feet, ts)
            clock = time.perf_counter()
            diag['learn'] = why or self.appearance.learn(frame, feet, ts)
            diag.setdefault('stages_ms', {})['learn'] = round((time.perf_counter()-clock)*1000, 1)
        if error is None:
            error = (self.camera.anchor_error, self.camera.anchor_error)
        return self._observation(ts, frame_id, decision.reason or ('tracked_strong' if strong else 'tracked_weak'),
                                 seen=True, evidence=decision.level, position='visual', feet=feet,
                                 world=world, error=error, regions=regions, tag=tag, body=body,
                                 diag=diag)
