"""Bridge native player identity to the host's same-frame SelfObservation."""
import json
import math
from pathlib import Path
import time
from types import SimpleNamespace

from src.player.contract import SelfObservation, OtherRegion
from .templates import TemplateBridge, CalibratedLocalizer

MAPS_ROOT = Path(__file__).resolve().parents[3]/'data'/'maps'


def camera_bounds(map_id, maps_root=MAPS_ROOT):
    """Client camera limits (WZ VRLeft/Right/Top/Bottom) in world coordinates.

    Same source as the reference lab's vrBounds. Maps without VR fields keep
    {} there too: platform extents are deliberately NOT camera bounds.
    """
    try:
        info = json.loads((Path(maps_root)/str(map_id)/'map.json').read_text(encoding='utf-8')).get('info') or {}
        left, right, top, bottom = (float(info[k]) for k in ('VRLeft', 'VRRight', 'VRTop', 'VRBottom'))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}
    if not all(math.isfinite(v) for v in (left, right, top, bottom)) or right <= left or bottom <= top:
        return {}
    return dict(left=left, right=right, top=top, bottom=bottom)


class StandaloneSelfTracker:
    def __init__(self, directory, cfg, scale, exclude, *, map_id='', maps_root=MAPS_ROOT):
        self.cfg, self.scale, self.exclude = cfg, float(scale), tuple(exclude or ())
        if not math.isfinite(self.scale) or self.scale <= 0:
            raise ValueError('screen_to_world 必须为正数')
        self.map_id = str(map_id)
        self.maps_root = Path(maps_root)
        self._bounds_map, self._bounds = None, {}
        self.bridge = self.native = None
        self.missing = []
        self._context = None
        self._session = self._shape = None
        self._last_seen = self._last_strong = None
        self._stale_since = None
        self.policy = str(self.cfg.get('identity_policy', 'strict'))
        try:
            if self.policy not in ('balanced', 'strict'):
                raise ValueError(f'perception.self_tracking.identity_policy 只能是 balanced 或 strict，当前为 {self.policy}')
            self.bridge = TemplateBridge(directory)
            # Reference lab strategies: strict = 严格·独立身份确认 (body parts /
            # static / trajectory proof; default here), balanced = 折中·单特征可定位.
            self.native = CalibratedLocalizer(self.bridge, config={
                'player_localization_mode': 'world_camera',
                'player_name_matching_enabled': True, 'player_feature_matching_enabled': True,
                'enable_two_stage_feature': True, 'player_feature_identity_policy': self.policy})
            self.native.player_location_context_getter = lambda: self._context
            # With a fresh minimap context the native locator accepts nameplate
            # votes only through glyph identity; body/feature calibration alone
            # never acquires the player, so it cannot make this backend ready.
            identity = self.native.nameplate_identity
            if identity is None or identity.gray is None:
                width = identity.template_shape[1] if identity is not None else 0
                self.missing.append(
                    f'名牌截图宽 {width}px，新版名字识别至少需要 48px：请重新截取角色模板，名牌框左右多框一些底色'
                    if width < 48 else '新版无法从名牌截图提取名字字形，请重新截取清晰的名牌，并只框住名字文字')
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
        self._stale_since = None

    def _camera_bounds(self):
        if self._bounds_map != self.map_id:  # map_id is reassigned on map change
            self._bounds_map, self._bounds = self.map_id, camera_bounds(self.map_id, self.maps_root)
        return self._bounds

    def update(self, frame, pose, context, timestamp, frame_id, mob_boxes=(), keys=()):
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
            # Reference lab: a stale/unreliable frame only withholds the world
            # context; the native camera, guard and identity gates expire on
            # their own (camera prior resets after a 0.5 s gap). One slow frame
            # must not wipe a locked identity. A real outage still clears it,
            # so no stale camera/identity reappears afterwards.
            if self._stale_since is None:
                self._stale_since = timestamp
            if timestamp-self._stale_since > float(self.cfg.get('stale_reset_s', .5)):
                self.reset('minimap_unreliable')
            return unusable('minimap_unreliable')
        self._stale_since = None
        # Reference lab: horizontal_moving comes from the held direction input.
        # Camera prior and feature motion checks use it to tell walking from
        # rest before the coarse minimap cell changes.
        keys = frozenset(keys or ())
        self._context = dict(fresh=True, world=(pose.raw_x, pose.feet_y),
                             filtered_world=(pose.x, pose.feet_y), observed_at=timestamp,
                             frame_at=timestamp, map_id=self.map_id,
                             world_basis=(self.map_id, self._session), steps=pose.step or (1., 1.),
                             world_screen_scale=1/self.scale, camera_bounds=self._camera_bounds(),
                             horizontal_moving=('left' in keys) != ('right' in keys), same_frame=True,
                             alignment_age_ms=0., input_frame_seq=frame_id, world_frame_seq=frame_id)
        boxes = list(self.exclude) + ([mm.inner_box] if mm.inner_box else [])
        self.native.set_exclusion_regions([dict(zip(('x', 'y', 'w', 'h'), box), player=True)
                                            for box in boxes])
        self.native.tracked_monsters = [SimpleNamespace(bbox=box) for box in mob_boxes]
        found, feet, bbox = self.native.detect_player(frame)
        source = self.native.last_player_source
        prior = self.native._player_camera_prior.packet or {}
        blocked = bool(self.native.feature_identity_blocked)
        diag = dict(source=source, nameplate=self.native.last_nameplate_diagnostics, policy=self.policy,
                    feature=self.native.last_feature_identity, feature_blocked=blocked,
                    timings=self.native.last_player_timings_ms)
        if self.native.player_localization_conflicted:
            return unusable('identity_conflict', 'ambiguous', diag)
        # The core treats a blocked/pending hat as "not visually fresh" and
        # still publishes its camera estimate (player_localization_is_fresh);
        # only the unconfirmed hat is withheld. Map it the same way instead of
        # discarding the independent minimap+camera estimate.
        if blocked and not (found and source == 'world_camera_estimate' and prior.get('estimated')):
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
