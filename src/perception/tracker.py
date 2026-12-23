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
    raw_action: str = ''            # 识别器给出的原始动作（action 是确认死亡后的对外标签）
    hp_empty: bool = False          # 头顶出现过清空血条、死亡还没确认（怪还在画面里）：按住的技能可以先松开
    hp_ratio: float | None = None   # 最近未被伤害数字遮挡时读到的血条填充比例 (0, 1]；遮挡期间短暂保留供残怪补刀与卡怪判定
    die_vanished: bool = False      # 见过视觉死亡动作且已从画面消失满 die_release_vanish_s（死亡尚未满 death_vanish_s 正式确认）：战斗层可先松键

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
    killed_until: float | None = None   # 确认死亡后保持死亡到此刻：死亡动画末尾读成活体动作也不复活
    raw_action: str = ''                # 最近一次检测的原始动作
    die_since: float | None = None      # 死亡迹象（死亡动作 / 清空血条）挂起起点，尚未确认
    die_anim_seen: bool = False         # 本次死亡迹象期间是否亲眼见过视觉死亡动作（区别于仅由血条触发）
    hp_empty: bool = False              # 挂起期间见过清空血条：确认后标成 die_hp
    hp_until: float | None = None       # 清空血条后到此刻前，读成活体也不撤销死亡迹象
    hp_since: float | None = None       # 这次挂起里第一次看到清空血条的时刻（不随后续帧刷新）
    hp_release_until: float | None = None  # 12-04 本只怪本次空血暂放截止时刻（偏右对数正态抽样，避免 600ms 固定尖峰）
    hp_ratio: float | None = None       # 最近读到的非空血条比例 (0, 1]
    hp_ratio_ts: float | None = None    # 最近读到非空血条的帧时刻


def _is_die(action) -> bool:
    return str(action).lower().startswith('die')


HP_KILLED_ACTION = 'die_hp'   # 以 die 开头：live_mobs 排除、击杀统计计入
# 有死亡迹象但还没确认：对外当受击（以 hit 开头，命中反馈计入、仍是活怪）。
# 11-25 打不死一击的号：按住技能时怪被连续击中，受击僵直被 YOLO 连续几百毫秒认成死亡，
# 「死亡标签满 0.4 秒就确认」有 46% 过早（满 0.8 秒也 48%）；清空血条在多段血时也会误报。
# 真死的怪做完动画就淡出：改成「有死亡迹象后，怪从画面消失满 death_vanish_s 才确认」，
# 同一次运行回放 0.5 秒时过早确认 8%（确认比首次判死晚 p50 0.68s）。
DEATH_SUSPECT_ACTION = 'hit_suspect'


class MobTracker:
    """时间戳使用同一单调时钟；reset 清轨迹，但不重用 ID。"""

    def __init__(self, cfg: dict):
        defaults = dict(fresh_s=.5, drop_s=.6, max_distance=90, min_iou=.05,
                        distance_weight=1., iou_weight=.35, ema_alpha=.6,
                        velocity_alpha=.4, max_predict_s=.5, damping=.85,
                        max_speed=500, max_dt=.6, death_vanish_s=.5, die_release_vanish_s=.15,
                        death_hold_s=1., hp_release_s=.6, hp_ratio_ttl_s=3.5)
        self.cfg = {key: _time(cfg.get(key, value)) for key, value in defaults.items()}
        for key, value in self.cfg.items():
            if value < 0:
                raise ValueError(f"{key} 不能为负")
        for key in ("ema_alpha", "velocity_alpha", "damping", "min_iou"):
            if self.cfg[key] > 1:
                raise ValueError(f"{key} 必须在 [0, 1]")
        if self.cfg["max_distance"] <= 0 or self.cfg["max_dt"] <= 0:
            raise ValueError("max_distance/max_dt 必须为正数")
        hp_rng = cfg.get("hp_release_ms")
        self._hp_release_sampler = None
        if isinstance(hp_rng, (list, tuple)) and len(hp_rng) == 3:
            from src.input.humanize import HoldSampler
            self._hp_release_sampler = HoldSampler({"hp_release": hp_rng}, float(cfg.get("hp_release_sigma", 0.5)))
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
        kept = {}
        for key, t in self._tracks.items():
            if ts - t.last_seen <= self.cfg["drop_s"] or (t.killed_until is not None and ts < t.killed_until):
                # 确认死亡的怪留到保持期结束：死亡要连续发布几帧，战斗层才不会错过击杀
                # （11-25 消失 0.5s 才确认、0.6s 就删，691 次确认里 189 次只发布 1 帧、没记上击杀）
                kept[key] = t
            elif t.die_since is not None:
                # 有死亡迹象的怪消失了：本拍确认死亡并再发布一次（击杀统计要看到它），下一拍再删
                self._confirm_death(t, ts)
                kept[key] = t
        self._tracks = kept

    def _estimate(self, track, ts):
        # 以最后真实命中为基准，重复 predict 不会重复积分或延长寿命。
        dt = min(max(0., ts - track.last_seen), self.cfg["max_predict_s"], self.cfg["max_dt"])
        decay = self.cfg["damping"] ** dt
        dx, dy = (v * dt * decay for v in track.velocity)
        box = (track.box[0] + dx, track.box[1] + dy, *track.box[2:])
        anchor = (track.anchor[0] + dx, track.anchor[1] + dy)
        return box, anchor

    def _confirm_death(self, track, ts) -> None:
        """有死亡迹象后怪从画面消失满 death_vanish_s 才算真死，并保持 death_hold_s。"""
        track.action = (HP_KILLED_ACTION if track.hp_empty
                        else track.raw_action if _is_die(track.raw_action) else 'die1')
        track.die_since = track.hp_until = track.hp_since = track.hp_release_until = None
        track.die_anim_seen = False
        track.hp_empty = False
        track.hp_ratio = track.hp_ratio_ts = None
        track.killed_until = ts + self.cfg["death_hold_s"]

    def _snapshot(self, ts, projection):
        result = []
        for track in self._tracks.values():
            if track.die_since is not None and ts - track.last_seen >= self.cfg["death_vanish_s"]:
                self._confirm_death(track, ts)
            box, anchor = self._estimate(track, ts)
            screen = box
            if track.projected:
                screen = (_box(projection.box_to_screen(box))
                          if projection is not None else track.screen_box)
            hp_until = (track.hp_release_until if track.hp_release_until is not None
                        else (track.hp_since + self.cfg["hp_release_s"]) if track.hp_since is not None else None)
            hp_ratio = (track.hp_ratio if (track.hp_ratio is not None and track.hp_ratio_ts is not None
                                           and track.killed_until is None
                                           and ts - track.hp_ratio_ts <= self.cfg["hp_ratio_ttl_s"])
                        else None)
            die_vanish_s = self.cfg["die_release_vanish_s"]
            die_vanished = (
                die_vanish_s > 0
                and track.die_anim_seen
                and track.die_since is not None
                and track.killed_until is None
                and ts - track.last_seen >= die_vanish_s
            )
            result.append(TrackedMob(
                track.track_id, track.mob_id, screen, track.score, track.action,
                ts, track.last_seen, track.velocity,
                anchor if track.projected else None,
                box if track.projected and projection is not None else None,
                ts - track.last_seen <= self.cfg["fresh_s"], track.first_seen,
                killed_by_hp=track.killed_until is not None and track.action == HP_KILLED_ACTION,
                raw_action=track.raw_action or track.action,
                # 只在第一次看到空血条后 hp_release 窗口内对外标空：剩一丝血读成空条时，过后接着打（11-29/12-04）
                hp_empty=(track.hp_empty and track.killed_until is None and hp_until is not None
                          and ts < hp_until),
                hp_ratio=hp_ratio,
                die_vanished=die_vanished))
        return tuple(result)

    def mark_killed(self, track_ids, ts: float, hold_s: float = 1.5) -> None:
        """头顶清空血条：一击必杀时是可靠的死亡信号；打不死一击时多段血条会误报（11-25 活怪上 14 次），
        所以和死亡动作一样只算死亡迹象，等怪消失再确认。一击必杀时本体在消失前偶尔还被认成活体：
        hold_s 内读成活体也不撤销；过了 hold_s 还活着在画面里才撤销。"""
        for key in track_ids:
            track = self._tracks.get(key)
            if track is not None and track.killed_until is None:
                track.hp_empty, track.hp_until = True, float(ts) + float(hold_s)
                if track.hp_since is None:
                    track.hp_since = float(ts)
                    dur = (self._hp_release_sampler.seconds("hp_release", self.cfg["hp_release_s"])
                           if self._hp_release_sampler is not None else self.cfg["hp_release_s"])
                    track.hp_release_until = track.hp_since + dur
                if track.die_since is None:
                    track.die_since = float(ts)
                track.hp_ratio = 0.0
                track.hp_ratio_ts = float(ts)
                track.action = DEATH_SUSPECT_ACTION

    def update_hp_ratios(self, ratios: dict[int, float], ts: float) -> None:
        """记录未被伤害数字遮挡时读到的非空血条比例；若之前误挂了空血迹象，看到实打实的绿血立即撤销空血标记。"""
        now = float(ts)
        for key, fill in ratios.items():
            track = self._tracks.get(key)
            if track is None or track.killed_until is not None:
                continue
            track.hp_ratio = float(fill)
            track.hp_ratio_ts = now
            if track.hp_empty and fill > 0.0:
                track.hp_empty = False
                track.hp_until = track.hp_since = track.hp_release_until = None
                if track.action == DEATH_SUSPECT_ACTION and not _is_die(track.raw_action):
                    track.die_since = None
                    track.action = track.raw_action or 'stand'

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
            if track.killed_until is not None and ts < track.killed_until:
                # 已确认死亡（怪已从画面消失 death_vanish_s）：只留着发布死亡，不再接新检测。
                # 原处再出现的是别的怪，接上会把活怪当死怪藏 1 秒（11-25 22:12 实测 139 次，79 次吸收了旁边的活怪）
                continue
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
            track.raw_action = str(detection.action)
            track.killed_until = None
            if _is_die(detection.action) or (track.die_since is not None and (
                    str(detection.action).lower().startswith('hit')
                    or (track.hp_until is not None and seen < track.hp_until))):
                # 挂起中读到受击标签不撤销：模板识别会把将死的怪读成 hit1（11-04）；YOLO 的受击僵直站起来是 stand
                track.score = score
                if _is_die(detection.action):
                    track.die_anim_seen = True
                if track.die_since is None:
                    track.die_since = seen
                # 挂起中（怪还在画面里）：按受击的活怪处理，跟随位置、算作新鲜，但击退不计入速度
                track.action = DEATH_SUSPECT_ACTION
                track.box = _blend(track.box, box, self.cfg["ema_alpha"])
                track.anchor = _blend(track.anchor, anchor, self.cfg["ema_alpha"])
                track.raw_anchor, track.screen_box, track.last_seen = anchor, screen, seen
                continue
            if _is_die(track.action):
                track.first_seen = seen     # 确认死亡后又在原处出现活怪：当新刷的怪
                track.hp_ratio = track.hp_ratio_ts = None
            track.die_since = track.hp_until = track.hp_since = track.hp_release_until = None   # 站起来了：挂起的死亡是受击僵直
            track.die_anim_seen = False
            track.hp_empty = False
            track.score, track.action = score, detection.action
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
                                       projection is not None, score, detection.action, seen, first_seen=seen,
                                       raw_action=str(detection.action))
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
