"""同帧感知流水线：只读截图和 Pose，永不发送游戏按键。"""
from __future__ import annotations
from src.common.skills import selected_skill

from dataclasses import dataclass, field, replace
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
    stationary_player: object | None = None   # StationaryPlayerState；关闭时恒为 None
    stationary_regions: tuple = ()             # 他人预期区域 (x, y, r, trusted)，只供调试画面
    projection_source: str | None = None       # visual / stationary：本帧攻击几何的来源
    player_diag: dict = field(default_factory=dict)   # 识别阶段诊断（拒绝原因等），只读诊断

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
        stationary = self.stationary_player
        return {"frame_id": self.observation.packet.frame_id,
                "timestamp": self.observation.packet.timestamp, "age_s": round(age, 3),
                "stale": stale, "pose": self.observation.pose.brief(),
                "player": self.player.brief(), "mobs": mobs, "attack": attack,
                "player_diag": {k: v for k, v in self.player_diag.items()
                                if k in ('rejected', 'identity', 'clusters', 'projection_conflict')},
                "projection_source": None if stale else self.projection_source,
                "stationary_player": None if stationary is None else stationary.brief(),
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
        state = result.get("stationary_player")
        if state is not None and state["position_usable"] and not result["stale"]:
            # 估计位置与误差框用红色虚标：不得画成成功视觉识别（02A §10）
            x, y = state["feet_screen"]
            ex, ey = state["error_screen"]
            cv2.drawMarker(image, (int(round(x)), int(round(y))), (0, 0, 255), cv2.MARKER_TILTED_CROSS, 14, 1)
            rectangle((x-ex, y-ey, 2*ex, 2*ey), (0, 0, 255))
            cv2.putText(image, f'EST {state["mode"]} +-{max(ex, ey):.0f}px',
                        (int(round(x))-46, int(round(y-ey))-4), cv2.FONT_HERSHEY_SIMPLEX, .4, (0, 0, 255), 1)
        stationary = self.stationary_regions
        for rx, ry, radius, trusted in stationary:
            cv2.circle(image, (int(round(rx)), int(round(ry))), int(round(radius)),
                       (255, 0, 0) if trusted else (120, 120, 120), 1)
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
        from src.perception.stationary import StationaryParams, StationaryPlayer
        self.stationary_params = StationaryParams.from_cfg(
            self.cfg.get('player', {}).get('stationary_tracking'))
        self.stationary = (StationaryPlayer(self.stationary_params,
                                            float(self.cfg.get('screen_to_world', 1.)))
                           if self.stationary_params.enabled else None)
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
            # 换图/会话结束：清除定点锚点，不跨会话复活（02A §4）
            if self.stationary is not None:
                self.stationary.reset('map_changed', mode='lost')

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
            scale = float(self.cfg.get("screen_to_world", 1.))
            reason = getattr(observation, 'stationary_reason', '')
            session = getattr(observation, 'stationary_session', None)
            # 本帧是否由定点模块仲裁：只取决于上下文与是否主动移动，检测前即可确定
            arbitrate = bool(self.stationary is not None
                             and self.stationary.authoritative(reason, observation.keys))
            # 检测前先算独立预测：自己的可行区域与他人排他区域必须在接受候选前生效（02A §7）
            prediction = None
            if self.stationary is not None:
                prediction = self.stationary.predict(
                    pkt.image, pose, pkt.timestamp,
                    stationary_allowed=observation.stationary_allowed,
                    keys=observation.keys, scale=scale, reason=reason, session=session)
            extra = {}
            if isinstance(self.player, PlayerDetector):
                extra['world_trusted'] = trusted
                extra['defer_learn'] = arbitrate       # 模板写入推迟到仲裁之后（审核 F4）
                if prediction is not None:
                    extra['own'] = prediction.own
                    extra['others'] = prediction.others
                    extra['learn'] = prediction.learning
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
        stationary_state = None
        if self.stationary is not None:
            stationary_state = self.stationary.update(
                pkt.image, pose, player, pkt.timestamp,
                stationary_allowed=observation.stationary_allowed, keys=observation.keys,
                scale=scale, frame_id=pkt.frame_id, actors=getattr(pose, 'actors', ()),
                reason=reason, session=session)
        # 模板学习放到仲裁之后：检测期只登记候选，这里才真正写入（审核 F4）
        if isinstance(self.player, PlayerDetector):
            self.player.commit_learning(
                True if self.stationary is None else self.stationary.learning_after_update(stationary_state))
        if getattr(self.player, 'joint_identity', False):
            # Do not revive a rejected/expired identity with the old stationary anchor.
            self.continuity.reset()
        elif arbitrate:
            # 定点会话由新模块负责位置维持：不恢复旧合成 found=True 路径
            self.continuity.reset()
        else:
            player = self.continuity.update(pkt.image, player, pose, trusted, pkt.timestamp,
                                            scale, keys=observation.keys,
                                            stationary_allowed=observation.stationary_allowed)
        projection = None
        feet_world = None
        error_screen = None
        projection_source = None
        if arbitrate:
            # 由同一个位置可用性决策控制所有投影分支：原始检测结果不能绕过仲裁（02A §9.1）
            allowed = bool(stationary_state is not None
                           and stationary_state.position_usable
                           and stationary_state.mode in ('observed', 'estimated')
                           and stationary_state.feet_screen is not None
                           and stationary_state.feet_world is not None)
            if allowed:
                projection = WorldProjection(stationary_state.feet_screen,
                                             stationary_state.feet_world, scale)
                feet_world = stationary_state.feet_world
                # 直接确认（observed）的脚底就是视觉脚底，不额外内缩；
                # 只有估计位置才带误差
                if stationary_state.mode == 'estimated':
                    error_screen = stationary_state.error_screen
                    projection_source = 'stationary'
                else:
                    projection_source = 'visual'
        elif player.found and player.feet and pose.ok and pose.x is not None and pose.feet_y is not None:
            projection = WorldProjection(player.feet, (pose.x, pose.feet_y), scale)
            feet_world = (pose.x, pose.feet_y)
            projection_source = 'visual'
        elif (stationary_state is not None and stationary_state.position_usable
              and stationary_state.feet_screen is not None and stationary_state.feet_world is not None):
            # 未启用新模块的兜底路径；预测不改写 player.found，也不延长怪物新鲜度
            projection = WorldProjection(stationary_state.feet_screen,
                                         stationary_state.feet_world, scale)
            feet_world = stationary_state.feet_world
            error_screen = stationary_state.error_screen
            projection_source = 'stationary'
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
        attack = evaluate_attack(feet_world if projected else None, mobs,
                                 self.skill, observation.facing, projection,
                                 getattr(self.mobs, 'attack_overlap_area', 1500) *
                                 (projection.scale ** 2 if projected else 1),
                                 error_screen=error_screen)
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
                                  tuple(getattr(self.mobs, "asset_warnings", ())),
                                  stationary_state,
                                  tuple(self.stationary.regions) if self.stationary is not None else (),
                                  projection_source,
                                  dict(getattr(self.player, 'diag', {}) or {}))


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
