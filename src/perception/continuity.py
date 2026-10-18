"""Bounded visual bridge; synthetic observations never refresh the visual anchor."""
from dataclasses import replace
import math

import cv2
import numpy as np


def scene_shift(old, image, feet=None, *, min_features: int = 12, max_shift: float = 100.):
    """两帧之间的纯背景位移 (dx, dy) 与残差；不满足分布/质量要求时返回 None。

    复用：灰度光流、往返（前后向）误差检查、空间覆盖检查；HUD 与人物附近区域不参与。
    残差是与中位位移偏离的第 90 百分位（像素），供定点模式的误差预算使用；
    检测失败必须返回 None，调用方不得以零位移代替（02A §6.2）。
    """
    a = cv2.cvtColor(old, cv2.COLOR_BGR2GRAY)
    b = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    h, w = a.shape
    mask = np.zeros_like(a)
    mask[int(h*.2):int(h*.85), int(w*.05):int(w*.95)] = 255
    if feet is not None:
        x, y = (int(v) for v in feet)
        mask[max(0, y-110):min(h, y+65), max(0, x-100):min(w, x+100)] = 0
    pts = cv2.goodFeaturesToTrack(a, 160, .03, 18, mask=mask)
    if pts is None or len(pts) < min_features:
        return None
    nxt, status, _ = cv2.calcOpticalFlowPyrLK(a, b, pts, None)
    if nxt is None:
        return None
    back, backwards, _ = cv2.calcOpticalFlowPyrLK(b, a, nxt, None)
    if back is None:
        return None
    good = (status.ravel() == 1) & (backwards.ravel() == 1)
    good &= np.linalg.norm((back-pts).reshape(-1, 2), axis=1) < 1
    positions = pts.reshape(-1, 2)[good]
    shifts = (nxt-pts).reshape(-1, 2)[good]
    if len(shifts) < min_features:
        return None
    shift = np.median(shifts, axis=0)
    inliers = np.linalg.norm(shifts-shift, axis=1) < 2
    stable = positions[inliers]
    if (len(stable) < min_features or inliers.mean() < .7 or np.linalg.norm(shift) > max_shift
            or np.ptp(stable[:, 0]) < w*.3 or np.ptp(stable[:, 1]) < h*.2):
        return None
    residual = float(np.percentile(np.linalg.norm(shifts-shift, axis=1)[inliers], 90))
    if not np.isfinite(residual):
        return None
    return shift, residual


class PlayerContinuity:
    def __init__(self, cfg):
        self.max_s = float(cfg.get('max_s', .4))
        self.settle_s = float(cfg.get('settle_s', .3))
        self.stable_px = float(cfg.get('stable_px', 3))
        self.camera_px = float(cfg.get('camera_stable_px', 1.5))
        self.anchor = None
        self.stationary = None

    def reset(self):
        self.anchor = None
        self.stationary = None

    def update(self, image, player, pose, trusted, ts, scale, *, keys=(), stationary_allowed=False):
        moving_input = bool(set(keys) & {'left', 'right', 'up', 'down', 'jump'})
        raw = (getattr(pose, 'raw_x', None), getattr(pose, 'raw_y', None))
        valid = (stationary_allowed and not moving_input and trusted and pose is not None
                 and pose.ok and pose.rope_id is None and isinstance(pose.platform_id, int)
                 and all(isinstance(v, (int, float)) and math.isfinite(v)
                         for v in (*raw, pose.x, pose.feet_y, pose.t))
                 and 0 <= ts-pose.t <= .2)
        ref = self.stationary
        if valid and ref is not None:
            old, visual, world, raw_then, pid, start, previous, old_scale = ref
            shift = (self._scene_shift(old, image, visual.feet)
                     if image.shape == old.shape else None)
            stable = (scale == old_scale and pose.platform_id == pid
                      and 0 <= ts-previous <= .2
                      and math.dist(raw, raw_then) <= self.stable_px
                      and math.dist((pose.x, pose.feet_y), world) <= self.stable_px
                      and shift is not None and np.linalg.norm(shift) <= self.camera_px)
            # A single changed casting pose must not drag the locked feet.
            # A conflicting name observation or large body displacement invalidates the lock.
            if player.found and player.feet:
                limit = self.stable_px if player.source == 'nametag' else 20
                stable = stable and math.dist(player.feet, visual.feet) <= limit
            if stable:
                self.stationary = (*ref[:6], ts, old_scale)
                if ts-start >= self.settle_s:
                    self.anchor = None
                    return replace(player, found=True, feet=visual.feet, source='stationary',
                                   ts=ts, reason='verified_stationary_anchor',
                                   body_box=None, nametag_center=None)
            else:
                self.stationary = None
                self.anchor = None
        elif not valid:
            self.stationary = None
        if valid and self.stationary is None and player.found and player.feet:
            self.stationary = (image.copy(), player, (pose.x, pose.feet_y), raw,
                               pose.platform_id, ts, ts, scale)
        # Stationary acquisition uses direct visual observations; compensation is for motion.
        if valid:
            if player.found:
                self._moving(image, player, pose, trusted, ts, scale)
            return player
        return self._moving(image, player, pose, trusted, ts, scale)

    def _moving(self, image, player, pose, trusted, ts, scale):
        valid = (trusted and pose is not None and pose.ok
                 and all(isinstance(v, (int, float)) and math.isfinite(v)
                         for v in (pose.x, pose.feet_y, pose.t))
                 and 0 <= ts-pose.t <= .2 and pose.rope_id is None
                 and isinstance(pose.platform_id, int))
        if player.found and player.feet:
            self.anchor = ((image.copy(), player, pose.x, pose.feet_y, ts, scale, pose.platform_id)
                           if valid else None)
            return player
        if not valid or self.anchor is None or self.max_s <= 0:
            return player
        old, visual, wx, wy, when, old_scale, pid = self.anchor
        if (not 0 <= ts-when <= self.max_s or image.shape != old.shape or scale != old_scale
                or pose.platform_id != pid or abs(pose.feet_y-wy) > 12
                or math.hypot(pose.x-wx, pose.feet_y-wy) > 120):
            return player
        shift = self._scene_shift(old, image, visual.feet)
        if shift is None:
            return player
        # Background shift supplies camera motion; minimap supplies player motion.
        dx, dy = shift + np.array([(pose.x-wx)/scale, (pose.feet_y-wy)/scale])
        feet = (float(visual.feet[0]+dx), float(visual.feet[1]+dy))
        h, w = image.shape[:2]
        if not (0 <= feet[0] < w and 0 <= feet[1] < h):
            return player
        return replace(player, found=True, feet=feet, source='continuity', ts=ts,
                       reason='short_occlusion_visual_motion', body_box=None, nametag_center=None)

    @staticmethod
    def _scene_shift(old, image, feet):
        # Track distributed scene features, excluding HUD and the occluded player.
        measured = scene_shift(old, image, feet)
        return None if measured is None else measured[0]
