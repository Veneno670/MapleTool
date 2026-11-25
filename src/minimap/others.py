"""Native red markers and independent party-marker adapter for Pose.others.

The package exposes red markers but no orange party markers. Party detection
is an integration extension; neither path calls the legacy OtherDotDetector.
These markers are exclusion evidence only, never proof of self identity.
"""
import cv2
import numpy as np

from src.player.contract import OtherDot


class StandaloneOthers:
    def __init__(self, tracker, geometry, feet_offset, cfg, overlay_diff):
        self.tracker, self.geo, self.feet_offset = tracker, geometry, feet_offset
        self.cfg, self.overlay_diff = cfg, overlay_diff
        self.reset()

    def reset(self):
        self.previous = []

    def update(self, frame, minimap, timestamp):
        native = self.tracker.last_native
        if not minimap.ok or native is None:
            self.reset()
            return ()
        x, y, w, h = minimap.inner_box
        crop = frame[y:y+h, x:x+w]
        ox, oy = minimap.offset
        # A static red/orange map decoration must not become a player marker.
        yy, xx = np.indices((h, w))
        cy, cx = yy+oy, xx+ox
        canvas = self.tracker.canvas
        inside = (cx >= 0) & (cx < canvas.shape[1]) & (cy >= 0) & (cy < canvas.shape[0])
        changed = np.ones((h, w), bool)
        changed[inside] = np.max(np.abs(crop[inside].astype(np.int16)-canvas[cy[inside], cx[inside]].astype(np.int16)), axis=1) >= self.overlay_diff
        found = [('other', float(px), float(py)) for px, py in native.other_players
                 if 0 <= px < w and 0 <= py < h and changed[int(py), int(px)]]
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        party = np.zeros((h, w), np.uint8)
        for h0, s0, v0, h1, s1, v1 in self.cfg.get('orange_hsv', []):
            ranges = [(h0, h1)] if h0 <= h1 else [(h0, 179), (0, h1)]
            for lo, hi in ranges:
                party |= cv2.inRange(hsv, (lo, s0, v0), (hi, s1, v1))
        party[~changed] = 0
        count, _, stats, centers = cv2.connectedComponentsWithStats(party)
        for index in range(1, count):
            _, _, bw, bh, area = stats[index]
            if (self.cfg.get('min_pixels', 6) <= area <= self.cfg.get('max_pixels', 30)
                    and self.cfg.get('min_side', 2) <= min(bw, bh)
                    and max(bw, bh) <= self.cfg.get('max_side', 8)
                    and area/(bw*bh) >= self.cfg.get('min_fill', .5)):
                found.append(('party', *centers[index]))
        current, output = [], []
        for kind, px, py in found[:32]:
            point = (float(px+ox), float(py+oy))
            hits = 1 + max((hits for old_kind, old, hits in self.previous
                            if kind == old_kind and np.hypot(point[0]-old[0], point[1]-old[1])
                            <= self.cfg.get('match_px', 4)), default=0)
            current.append((kind, point, hits))
            wx, wy = self.geo.canvas_to_world(*point)
            overlap = np.hypot(px-minimap.dot_local[0], py-minimap.dot_local[1]) <= self.cfg.get('self_overlap_px', 4)+3
            output.append(OtherDot(kind, point, (wx, wy+self.feet_offset), .8,
                                   hits >= self.cfg.get('confirm_frames', 2), bool(overlap)))
        self.previous = current
        return tuple(output)
