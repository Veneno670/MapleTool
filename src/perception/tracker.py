"""同种怪物贪心关联；有投影时在世界坐标中平滑和外推。"""
from __future__ import annotations

from dataclasses import dataclass, asdict
import math
from typing import Protocol


class Projection(Protocol):
    def to_world(self, point: tuple) -> tuple: ...
    def to_screen(self, point: tuple) -> tuple: ...
    def box_to_world(self, box: tuple) -> tuple: ...
    def box_to_screen(self, box: tuple) -> tuple: ...


def _values(value, size, name):
    try:
        result = tuple(float(v) for v in value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} 必须为有限坐标") from exc
    if len(result) != size or not all(math.isfinite(v) for v in result):
        raise ValueError(f"{name} 必须为有限坐标")
    return result


def _box(value):
    result = _values(value, 4, "bbox")
    if result[2] <= 0 or result[3] <= 0:
        raise ValueError("bbox 宽高必须为正数")
    return result


def _time(value):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("时间戳必须有限") from exc
    if not math.isfinite(result):
        raise ValueError("时间戳必须有限")
    return result


def _iou(a, b):
    w = max(0.0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    h = max(0.0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    inter = w * h
    return inter / (a[2] * a[3] + b[2] * b[3] - inter)


def _blend(old, new, alpha):
    return tuple((1 - alpha) * a + alpha * b for a, b in zip(old, new))


@dataclass(frozen=True)
class TrackedMob:
    track_id: int
    mob_id: str
    bbox: tuple
    score: float
    action: str
    ts: float
    last_seen: float
    velocity: tuple[float, float]
    world: tuple | None = None
    world_bbox: tuple | None = None
    fresh: bool = False
    first_seen: float | None = None
    attack_ready: bool = True
    killed_by_hp: bool = False      # 头顶出现清空血条判死（比死亡动作识别早）

    def brief(self):
        result = asdict(self)
        result["velocity_coordinates"] = "world" if self.world is not None else "screen"
        result["velocity_unit"] = "px/s"
        return result


@dataclass
class _Track:
    track_id: int
    mob_id: str
    box: tuple
    anchor: tuple
    raw_anchor: tuple
    screen_box: tuple
    projected: bool
    score: float
    action: str
    last_seen: float
    velocity: tuple = (0.0, 0.0)
    first_seen: float | None = None
    killed_until: float | None = None   # 血条判死后保持死亡到此刻：本体还在放活体动作，不能当成新刷的怪


HP_KILLED_ACTION = 'die_hp'   # 以 die 开头：live_mobs 排除、击杀统计计入


class MobTracker:
    """时间戳使用同一单调时钟；reset 清轨迹，但不重用 ID。"""

    def __init__(self, cfg: dict):
        defaults = dict(fresh_s=.5, drop_s=.6, max_distance=90, min_iou=.05,
                        distance_weight=1., iou_weight=.35, ema_alpha=.6,
                        velocity_alpha=.4, max_predict_s=.5, damping=.85,
                        max_speed=500, max_dt=.6)
        self.cfg = {key: _time(cfg.get(key, value)) for key, value in defaults.items()}
        for key, value in self.cfg.items():
            if value < 0:
                raise ValueError(f"{key} 不能为负")
        for key in ("ema_alpha", "velocity_alpha", "damping", "min_iou"):
            if self.cfg[key] > 1:
                raise ValueError(f"{key} 必须在 [0, 1]")
        if self.cfg["max_distance"] <= 0 or self.cfg["max_dt"] <= 0:
            raise ValueError("max_distance/max_dt 必须为正数")
        self._tracks: dict[int, _Track] = {}
        self._next_id = 1
        self._ts: float | None = None
        self._projection = None

    def _reproject(self, projection):
        """Keep identities when coordinates become unavailable or recover."""
        for track in self._tracks.values():
            if track.projected == (projection is not None):
                continue
            if track.projected:
                old = self._projection
                screen = old.box_to_screen(track.box)
                anchor = old.to_screen(track.anchor)
            else:
                screen, anchor = track.box, track.anchor
            track.box = projection.box_to_world(screen) if projection else screen
            track.anchor = projection.to_world(anchor) if projection else anchor
            track.raw_anchor = track.anchor
            track.screen_box = screen
            track.velocity = (0., 0.)  # Different coordinate systems cannot share velocity.
            track.projected = projection is not None
        self._projection = projection

    def _check_time(self, ts):
        ts = _time(ts)
        if self._ts is not None and ts < self._ts:
            raise ValueError("时间戳不能倒退")
        return ts

    def _expire(self, ts):
        self._tracks = {key: t for key, t in self._tracks.items()
                        if ts - t.last_seen <= self.cfg["drop_s"]}

    def _estimate(self, track, ts):
        # 以最后真实命中为基准，重复 predict 不会重复积分或延长寿命。
        dt = min(max(0., ts - track.last_seen), self.cfg["max_predict_s"], self.cfg["max_dt"])
        decay = self.cfg["damping"] ** dt
        dx, dy = (v * dt * decay for v in track.velocity)
        box = (track.box[0] + dx, track.box[1] + dy, *track.box[2:])
        anchor = (track.anchor[0] + dx, track.anchor[1] + dy)
        return box, anchor

    def _snapshot(self, ts, projection):
        result = []
        for track in self._tracks.values():
            box, anchor = self._estimate(track, ts)
            screen = box
            if track.projected:
                screen = (_box(projection.box_to_screen(box))
                          if projection is not None else track.screen_box)
            result.append(TrackedMob(
                track.track_id, track.mob_id, screen, track.score, track.action,
                ts, track.last_seen, track.velocity,
                anchor if track.projected else None,
                box if track.projected and projection is not None else None,
                ts - track.last_seen <= self.cfg["fresh_s"], track.first_seen,
                killed_by_hp=track.killed_until is not None and track.action == HP_KILLED_ACTION))
        return tuple(result)

    def mark_killed(self, track_ids, ts: float, hold_s: float) -> None:
        """头顶清空血条 → 判死。hold_s 内即使本体仍识别为活体动作也保持死亡。"""
        for key in track_ids:
            track = self._tracks.get(key)
            if track is not None:
                track.action = HP_KILLED_ACTION
                track.killed_until = float(ts) + float(hold_s)

    def update(self, detections, ts: float, projection: Projection | None = None) -> tuple[TrackedMob, ...]:
        ts = self._check_time(ts)
        observations = []
        for detection in detections:
            seen = _time(detection.ts)
            if seen > ts or (self._ts is not None and seen < self._ts):
                raise ValueError("检测时间不能超前或倒退")
            screen_box = _box(detection.bbox)
            anchor = getattr(detection, "anchor", None)
            anchor = _values(anchor if anchor is not None else
                             (screen_box[0] + screen_box[2] / 2, screen_box[1] + screen_box[3]), 2, "anchor")
            box = _box(projection.box_to_world(screen_box)) if projection is not None else screen_box
            anchor = _values(projection.to_world(anchor), 2, "world") if projection is not None else anchor
            score = _time(detection.score)
            observations.append((detection, seen, screen_box, box, anchor, score))
        self._expire(ts)
        self._reproject(projection)
        candidates = []
        for key, track in self._tracks.items():
            predicted_box, predicted_anchor = self._estimate(track, ts)
            for index, (detection, seen, screen, box, anchor, score) in enumerate(observations):
                if detection.mob_id != track.mob_id:
                    continue
                distance = math.dist(predicted_anchor, anchor)
                overlap = _iou(predicted_box, box)
                if distance > self.cfg["max_distance"] and not (overlap > 0 and overlap >= self.cfg["min_iou"]):
                    continue
                cost = (self.cfg["distance_weight"] * distance / self.cfg["max_distance"] +
                        self.cfg["iou_weight"] * (1 - overlap))
                candidates.append((cost, key, index))
        used_tracks, used_detections = set(), set()
        for _, key, index in sorted(candidates):
            if key in used_tracks or index in used_detections:
                continue
            used_tracks.add(key)
            used_detections.add(index)
            track = self._tracks[key]
            detection, seen, screen, box, anchor, score = observations[index]
            if track.killed_until is not None and seen < track.killed_until:
                # 血条已判死：继续占住这次检测并跟随位置，但不恢复活体动作
                track.box = _blend(track.box, box, self.cfg["ema_alpha"])
                track.anchor = _blend(track.anchor, anchor, self.cfg["ema_alpha"])
                track.raw_anchor, track.screen_box, track.last_seen = anchor, screen, seen
                continue
            track.killed_until = None
            if str(track.action).lower().startswith('die') and not str(detection.action).lower().startswith('die'):
                track.first_seen = seen
            track.score, track.action = score, detection.action
            if str(detection.action).lower().startswith("die"):
                continue
            dt = seen - track.last_seen
            if dt > 0:
                instant = tuple((b - a) / dt for a, b in zip(track.raw_anchor, anchor))
                speed = math.hypot(*instant)
                if speed > self.cfg["max_speed"]:
                    instant = tuple(v * self.cfg["max_speed"] / speed for v in instant)
                # 超大间隔不再可信，重新建立速度基准。
                track.velocity = (_blend(track.velocity, instant, self.cfg["velocity_alpha"])
                                  if dt <= self.cfg["max_dt"] else (0., 0.))
            track.box = _blend(track.box, box, self.cfg["ema_alpha"])
            track.anchor = _blend(track.anchor, anchor, self.cfg["ema_alpha"])
            track.raw_anchor, track.screen_box, track.last_seen = anchor, screen, seen
        for index, (detection, seen, screen, box, anchor, score) in enumerate(observations):
            if index in used_detections or str(detection.action).lower().startswith("die"):
                continue
            if ts - seen > self.cfg["drop_s"]:
                continue
            key = self._next_id
            self._next_id += 1
            self._tracks[key] = _Track(key, detection.mob_id, box, anchor, anchor, screen,
                                       projection is not None, score, detection.action, seen, first_seen=seen)
        self._ts = ts
        return self._snapshot(ts, projection)

    def predict(self, ts: float, projection: Projection | None = None) -> tuple[TrackedMob, ...]:
        ts = self._check_time(ts)
        self._expire(ts)
        self._reproject(projection)
        self._ts = ts
        return self._snapshot(ts, projection)

    def reset(self):
        self._tracks.clear()
        self._ts = None
        self._projection = None
