"""同帧感知流水线：只读截图和 Pose，永不发送游戏按键。"""
from __future__ import annotations
from src.common.skills import selected_skill

from dataclasses import dataclass, replace
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
import logging
import math
import threading
import time

import cv2

from src.perception.attack import AttackView, evaluate_attack
from src.perception.mobs import MobDetector
from src.perception.observation import FrameObservation
from src.perception.player import PlayerDetector, PlayerView
from src.perception.projection import WorldProjection
from src.perception.tracker import MobTracker, TrackedMob

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class PerceptionSnapshot:
    observation: FrameObservation
    player: PlayerView
    mobs: tuple[TrackedMob, ...]
    attack: AttackView
    processing_ms: float
    error: str
    fresh_s: float
    stale_s: float
    warnings: tuple[str, ...] = ()

    def brief(self, now=None):
        now = time.perf_counter() if now is None else now
        age = max(0., now - self.observation.packet.timestamp)
        stale = age > self.stale_s
        mobs = []
        fresh_ids = set()
        for mob in self.mobs:
            fresh = not stale and now - mob.last_seen <= self.fresh_s
            data = mob.brief()
            data.update(fresh=fresh, in_range=fresh and mob.track_id in self.attack.in_range)
            data['min_overlap_area'] = self.attack.min_overlap_area
            mobs.append(data)
            if fresh:
                fresh_ids.add(mob.track_id)
        attack = self.attack.brief()
        attack["in_range"] = tuple(i for i in self.attack.in_range if i in fresh_ids)
        outside = []
        pose = self.observation.pose
        if attack["box_world"] is not None and pose.ok and pose.x is not None and pose.feet_y is not None:
            feet = (pose.x, pose.feet_y)
            for mob in self.mobs:
                if (mob.track_id in fresh_ids and mob.track_id not in self.attack.in_range
                        and mob.world is not None and mob.world_bbox is not None
                        and all(math.isfinite(v) for v in (*feet, *mob.world, *mob.world_bbox))
                        and mob.world_bbox[2] > 0 and mob.world_bbox[3] > 0):
                    outside.append((math.dist(feet, mob.world), mob.track_id))
        attack["nearest_outside"] = min(outside)[1] if outside else None
        if stale:
            attack.update(box_world=None, box_screen=None)
        return {"frame_id": self.observation.packet.frame_id,
                "timestamp": self.observation.packet.timestamp, "age_s": round(age, 3),
                "stale": stale, "pose": self.observation.pose.brief(),
                "player": self.player.brief(), "mobs": mobs, "attack": attack,
                "processing_ms": round(self.processing_ms, 2), "error": self.error,
                "warnings": list(self.warnings)}

    def workspace_overlay(self,now=None):
        return self.overlay(now,workspace=True)

    def overlay(self, now=None, *, workspace=False):
        result = self.brief(now)
        image = self.observation.packet.image.copy()
        def rectangle(box, color):
            x, y, w, h = (int(round(v)) for v in box)
            cv2.rectangle(image, (x, y), (x+w, y+h), color, 1)
        if self.player.found and not result["stale"]:
            if self.player.body_box:
                rectangle(self.player.body_box, (255, 200, 0))
            if self.player.feet:
                cv2.drawMarker(image, tuple(int(round(v)) for v in self.player.feet), (0, 255, 255), cv2.MARKER_CROSS, 12, 1)
            if self.player.nametag_center:
                x, y = self.player.nametag_center
                # 名牌被遮挡、靠整身外观识别时用橙色框，便于实机区分来源
                body = self.player.source == "body"
                rectangle((x-23, y-8, 46, 16), (0, 140, 255) if body else (255, 200, 0))
                if body:
                    cv2.putText(image, "BODY", (int(x-23), int(y+20)), cv2.FONT_HERSHEY_SIMPLEX, .4, (0, 140, 255), 1)
        if result["attack"]["box_screen"]:
            rectangle(result["attack"]["box_screen"], (255, 0, 255))
        for mob in result["mobs"]:
            if workspace and not mob['fresh']:continue
            color = (0,255,0) if workspace else (0, 255, 0) if mob["in_range"] else (0, 150, 255) if mob["fresh"] else (128, 128, 128)
            rectangle(mob["bbox"], color)
            x, y = (int(v) for v in mob["bbox"][:2])
            cv2.putText(image, f'{mob["track_id"]}:{mob["mob_id"]}', (x, max(12, y-3)), cv2.FONT_HERSHEY_SIMPLEX, .4, color, 1)
        cv2.putText(image, f'frame {result["frame_id"]} {self.processing_ms:.1f}ms' + (' STALE' if result["stale"] else ''),
                    (240, 20), cv2.FONT_HERSHEY_SIMPLEX, .5, (0, 255, 255), 1)
        return image


class PerceptionEngine:
    def __init__(self, template_root: Path, mob_ids, cfg: dict):
        self.cfg = cfg.get("perception", {})
        self.runtime_cfg = cfg
        self.skill = selected_skill(cfg)
        character=cfg.get('character',{})
        name=character.get('name')
        directory=Path(template_root)/'player'
        if name:
            from m7.character_profiles import character_name
            root=Path(template_root).resolve().parents[1]
            expected=(Path(template_root)/'players'/character_name(name)).resolve()
            relative=character.get('template_dir')
            directory=(root/relative).resolve() if relative else expected
            if not directory.is_relative_to(expected):raise ValueError('角色模板路径越界')
        self.player = PlayerDetector(directory, self.cfg.get("player", {}))
        self.mobs = MobDetector(Path(template_root) / "mobs", mob_ids,
                                {**self.cfg.get("mobs", {}), "exclude": self.cfg.get("exclude", [])})
        self.tracker = MobTracker(self.cfg.get("tracker", {}))
        self._projected = None
        from src.perception.continuity import PlayerContinuity
        self.continuity = PlayerContinuity(self.cfg.get('continuity', {}))
        self._process_lock = threading.RLock()
        self._detector_pool = None
        self._closed = False

    def close(self):
        with self._process_lock:
            self._closed = True
            if self._detector_pool is not None:
                self._detector_pool.shutdown(wait=True, cancel_futures=True)
                self._detector_pool = None

    def replace_mobs(self, detector):
        # 地图切换必须等待当前同帧计算完成，避免旧检测结果污染新地图跟踪器。
        with self._process_lock:
            self.mobs = detector
            self.tracker.reset()
            self.continuity.reset()

    def _detect_mobs(self, packet):
        started = time.perf_counter()
        detections = self.mobs.detect(packet.image, packet.timestamp)
        return detections, time.perf_counter() - started

    def process(self, observation: FrameObservation, detect_mobs=True):
        with self._process_lock:
            if self._closed:
                raise RuntimeError('感知引擎已关闭')
            return self._process(observation, detect_mobs)

    def _process(self, observation, detect_mobs):
        started = time.perf_counter()
        pkt, pose = observation.packet, observation.pose
        future = None
        if detect_mobs and self.cfg.get('parallel_detection', False):
            if self._detector_pool is None:
                self._detector_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='MobDetection')
            future = self._detector_pool.submit(self._detect_mobs, pkt)
        player_started = time.perf_counter()
        try:
            world = ((pose.x, pose.feet_y) if pose is not None and pose.ok
                     and pose.x is not None and pose.feet_y is not None else None)
            mm = getattr(pose, 'minimap', None) if world is not None else None
            trusted = bool(mm is not None and not getattr(mm, 'ambiguous', True)
                           and getattr(mm, 'confidence', 0.) >= float(
                               self.cfg.get('player', {}).get('identity', {}).get('min_dot_confidence', .7)))
            extra = {'world_trusted': trusted} if isinstance(self.player, PlayerDetector) else {}
            player = self.player.detect(pkt.image, pkt.timestamp, observation.facing, world=world, **extra)
        except BaseException:
            # 不留下仍在使用检测器/本帧的任务；下一帧和换图都须等其退出。
            if future is not None:
                wait([future])
            raise
        player_done=time.perf_counter()
        if detect_mobs:
            detections, mobs_elapsed = future.result() if future is not None else self._detect_mobs(pkt)
        tracking_started = time.perf_counter()
        if getattr(self.player, 'joint_identity', False):
            # Do not revive a rejected/expired identity with the old stationary anchor.
            self.continuity.reset()
        else:
            player = self.continuity.update(pkt.image, player, pose, trusted, pkt.timestamp,
                                            float(self.cfg.get('screen_to_world', 1.)),
                                            keys=observation.keys,
                                            stationary_allowed=observation.stationary_allowed)
        projection = None
        if player.found and player.feet and pose.ok and pose.x is not None and pose.feet_y is not None:
            projection = WorldProjection(player.feet, (pose.x, pose.feet_y), float(self.cfg.get("screen_to_world", 1.)))
        projected = projection is not None
        self._projected = projected
        if detect_mobs:
            mobs = self.tracker.update(detections, pkt.timestamp, projection)
        else:
            mobs = self.tracker.predict(pkt.timestamp, projection)
        delays = self.cfg.get('spawn_wait_ms', {}).get(str(self.runtime_cfg.get('bot', {}).get('map_id', '')), {})
        mobs = tuple(replace(m, attack_ready=(m.first_seen is not None and
                     pkt.timestamp >= m.first_seen + float(delays.get(m.mob_id, 0)) / 1000))
                     if delays.get(m.mob_id, 0) else m for m in mobs)
        attack = evaluate_attack((pose.x, pose.feet_y) if projected else None, mobs,
                                 self.skill, observation.facing, projection,
                                 getattr(self.mobs, 'attack_overlap_area', 1500) *
                                 (projection.scale ** 2 if projected else 1))
        finished=time.perf_counter()
        timings=getattr(self,'timings',None)
        if timings is not None:
            timings.add('player',(player_done-player_started)*1000)
            if detect_mobs:timings.add('mobs',mobs_elapsed*1000)
            timings.add('tracking_attack',(finished-tracking_started)*1000)
            timings.add('perception',(finished-started)*1000)
        return PerceptionSnapshot(observation, player, mobs, attack,
                                  (time.perf_counter()-started)*1000, self.mobs.last_error,
                                  float(self.cfg.get("tracker", {}).get("fresh_s", .5)),
                                  float(self.cfg.get("stale_s", .5)),
                                  tuple(getattr(self.mobs, "asset_warnings", ())))


class PerceptionLoop(threading.Thread):
    def __init__(self, observations, engine, fps=12, tracking_fps=24):
        super().__init__(name="PerceptionLoop", daemon=True)
        self.observations, self.engine = observations, engine
        fps, tracking_fps = float(fps), float(tracking_fps)
        if not all(math.isfinite(v) and v > 0 for v in (fps, tracking_fps)):
            raise ValueError("检测/追踪频率必须为有限正数")
        self.detection_period = 1. / fps
        self.period = 1. / max(fps, tracking_fps)
        self._halt = threading.Event()
        self._lock = threading.Lock()
        self._latest = None
        self.fps, self.last_error = 0., ""
        self.tracking_fps = 0.
        self._last_ts = None
        self._last_detection_ts = None
        self._last_detection_clock = None
        self._detection_due = None
        self._detection_count = self._tracking_count = 0

    @property
    def latest(self):
        with self._lock:
            return self._latest

    def _process_latest(self, clock_now):
        observation = self.observations.latest
        if observation is None:
            return
        packet_ts = observation.packet.timestamp
        if not math.isfinite(packet_ts) or (self._last_ts is not None and packet_ts <= self._last_ts):
            return
        self._last_ts = packet_ts
        # 固定时间栅格避免帧量化把12Hz降成8Hz；只处理最新新帧，错过的栅格不补跑。
        detect_mobs = self._detection_due is None or clock_now >= self._detection_due
        if detect_mobs:
            self._last_detection_ts, self._last_detection_clock = packet_ts, clock_now
            due = clock_now if self._detection_due is None else self._detection_due
            self._detection_due = due + (math.floor(max(0., clock_now-due)/self.detection_period)+1)*self.detection_period
        snapshot = self.engine.process(observation, detect_mobs=detect_mobs)
        with self._lock:
            self._latest = snapshot
        self.last_error = snapshot.error
        self._tracking_count += 1
        self._detection_count += int(detect_mobs)

    def run(self):
        try:
            self._run()
        finally:
            self.engine.close()

    def _run(self):
        t0 = time.perf_counter()
        while not self._halt.is_set():
            due = time.perf_counter()+self.period
            try:
                self._process_latest(time.perf_counter())
            except Exception as exc:
                self.last_error = str(exc)
                log.exception("perception failed")
            now = time.perf_counter()
            if now-t0 >= 1.:
                self.fps = self._detection_count / (now-t0)
                self.tracking_fps = self._tracking_count / (now-t0)
                self._detection_count = self._tracking_count = 0
                t0 = now
            self._halt.wait(max(0., due-time.perf_counter()))

    def stop(self):
        self._halt.set()
        if self.is_alive():
            self.join(timeout=2.)
        elif self.ident is None:
            self.engine.close()
