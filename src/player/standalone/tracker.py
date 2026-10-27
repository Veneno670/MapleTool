"""Bridge native player identity to the host's same-frame SelfObservation."""
import math
import time
from types import SimpleNamespace

from src.player.contract import SelfObservation, OtherRegion
from .templates import TemplateBridge, CalibratedLocalizer


class StandaloneSelfTracker:
    def __init__(self, directory, cfg, scale, exclude, *, map_id=''):
        self.cfg, self.scale, self.exclude = cfg, float(scale), tuple(exclude or ())
        if not math.isfinite(self.scale) or self.scale <= 0:
            raise ValueError('screen_to_world 必须为正数')
        self.map_id = str(map_id)
        self.bridge = self.native = None
        self.missing = []
        self._context = None
        self._session = self._shape = None
        self._last_seen = self._last_strong = None
        try:
            self.bridge = TemplateBridge(directory)
            self.native = CalibratedLocalizer(self.bridge, config={
                'player_localization_mode': 'world_camera',
                'player_name_matching_enabled': True, 'player_feature_matching_enabled': True,
                'enable_two_stage_feature': True, 'player_feature_identity_policy': 'balanced'})
            self.native.player_location_context_getter = lambda: self._context
            # With a fresh minimap context the native locator accepts nameplate
            # votes only through glyph identity; body/feature calibration alone
            # never acquires the player, so it cannot make this backend ready.
            identity = self.native.nameplate_identity
            if identity is None or identity.gray is None:
                width = identity.template_shape[1] if identity is not None else 0
                self.missing.append(
                    f'名牌截图宽 {width}px，新版名字识别至少需要 48px：请重新截取角色模板，名牌框左右多框一些底色'
                    if width < 48 else '新版无法从名牌截图提取名字字形，请重新截取清晰、只含名字的名牌')
        except (ValueError, OSError) as exc:
            self.missing.append(str(exc))
            self.close()

    @property
    def ready(self):
        return self.native is not None and not self.missing

    def close(self):
        if self.native is not None:
            self.native.reset_player_tracking()
            self.native = None
        if self.bridge is not None:
            self.bridge.close()
            self.bridge = None

    def reset(self, reason=''):
        if self.native is not None:
            self.native.reset_player_tracking()
        self._context = None
        self._last_seen = self._last_strong = None

    def update(self, frame, pose, context, timestamp, frame_id, mob_boxes=()):
        def unusable(reason, identity='unknown', diag=None):
            return SelfObservation(timestamp, frame_id, identity, False, 'none', 'unusable',
                                   last_seen_ts=self._last_seen, last_strong_ts=self._last_strong,
                                   reason=reason, diag={'backend': 'standalone', **(diag or {})})
        if not self.ready:
            return unusable('templates_missing', diag={'missing': self.missing})
        shape = frame.shape[:2]
        if self._session != context.session or self._shape != shape:
            self.reset('session_or_resolution_changed')
            self._session, self._shape = context.session, shape
        mm = getattr(pose, 'minimap', None)
        fresh = bool(pose and pose.ok and pose.t == timestamp and 0 <= time.perf_counter()-timestamp <= .25
                     and mm and mm.ok and mm.timestamp == timestamp
                     and not mm.ambiguous and not mm.offset_from_hold
                     and mm.confidence >= self.cfg.get('min_dot_confidence', .6)
                     and all(isinstance(v, (int, float)) and math.isfinite(v)
                             for v in (pose.raw_x, pose.x, pose.feet_y)))
        if not fresh:
            # No stale camera/identity may reappear after a minimap outage.
            self.reset('minimap_unreliable')
            return unusable('minimap_unreliable')
        self._context = dict(fresh=True, world=(pose.raw_x, pose.feet_y),
                             filtered_world=(pose.x, pose.feet_y), observed_at=timestamp,
                             frame_at=timestamp, map_id=self.map_id,
                             world_basis=(self.map_id, self._session), steps=pose.step or (1., 1.),
                             world_screen_scale=1/self.scale, camera_bounds={}, same_frame=True,
                             alignment_age_ms=0., input_frame_seq=frame_id, world_frame_seq=frame_id)
        boxes = list(self.exclude) + ([mm.inner_box] if mm.inner_box else [])
        self.native.set_exclusion_regions([dict(zip(('x', 'y', 'w', 'h'), box), player=True)
                                            for box in boxes])
        self.native.tracked_monsters = [SimpleNamespace(bbox=box) for box in mob_boxes]
        found, feet, bbox = self.native.detect_player(frame)
        source = self.native.last_player_source
        prior = self.native._player_camera_prior.packet or {}
        diag = dict(source=source, nameplate=self.native.last_nameplate_diagnostics,
                    feature=self.native.last_feature_identity, timings=self.native.last_player_timings_ms)
        if self.native.player_localization_conflicted or self.native.feature_identity_blocked:
            return unusable('identity_conflict', 'ambiguous', diag)
        if not found or feet is None or not all(math.isfinite(float(v)) for v in feet):
            return unusable('not_found', 'lost' if self._last_seen is not None else 'acquiring', diag)
        seen = bool(self.native.last_player_matched_this_frame)
        # Retained output is not current visual evidence. Only the native
        # anchored camera's bounded estimate can bridge a missed visual frame.
        if not seen:
            if not prior.get('estimated') or self._last_strong is None:
                return unusable('awaiting_visual_identity', 'acquiring', diag)
            feet = tuple(float(v) for v in prior['screen'])
            error = tuple(3*float(v) for v in prior['sigma'])
        else:
            feet = tuple(float(v) for v in feet)
            strong = source in ('nametag_text', 'nametag_feature_joint') or source.startswith('two_stage_identity_')
            error = (0., 0.) if strong else (float(self.cfg.get('anchor_error_weak_px', 16)),)*2
        if not (0 <= feet[0] < shape[1] and 0 <= feet[1] < shape[0]):
            return unusable('outside_frame', 'lost', diag)
        others = []
        for dot in pose.others:
            px = feet[0] + (dot.world_feet[0]-pose.x)/self.scale
            py = feet[1] + (dot.world_feet[1]-pose.feet_y)/self.scale
            radius = max(error)+max(pose.step or (1, 1))/(2*self.scale)+float(self.cfg.get('other_margin_px', 24))
            region = OtherRegion(px, py, radius, dot.kind, dot.confirmed and not dot.ambiguous)
            others.append(region)
            if region.contains(feet):
                return unusable('other_player_overlap', 'ambiguous', diag)
        if seen:
            self._last_seen = timestamp
            if strong:
                self._last_strong = timestamp
        return SelfObservation(timestamp, frame_id, 'locked', seen,
                               ('strong' if strong else 'weak') if seen else 'none',
                               'visual' if seen else 'estimated', feet_screen=feet,
                               feet_world=(pose.x, pose.feet_y), error_screen=error,
                               body_box=tuple(float(v) for v in bbox) if seen and bbox else None,
                               others=tuple(others), last_seen_ts=self._last_seen,
                               last_strong_ts=self._last_strong, reason=source,
                               diag={'backend': 'standalone', **diag})
