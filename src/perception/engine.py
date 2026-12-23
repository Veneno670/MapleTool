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
import numpy as np

from src.perception.attack import AttackView, evaluate_attack
from src.perception.observation import FrameObservation
from src.perception.projection import WorldProjection
from src.perception.hp_bars import find_hp_bars
from src.perception.mob_yolo import mob_backend
from src.perception.tracker import DEATH_SUSPECT_ACTION, MobTracker, TrackedMob
from src.player.contract import SelfObservation

log = logging.getLogger(__name__)


def _mob_rows(snapshot, now):
    """掉台回位期间每条感知记录附带的怪物：[轨迹, 怪物, 世界 x, 世界脚底 y, 动作, 新鲜, 在技能框内]。
    10-31：P19→P18 落地后被推回，日志里只有心跳的怪物数（0），查不出是哪只怪、为什么没识别到。"""
    in_range = set(snapshot.attack.in_range)
    rows = []
    for mob in snapshot.mobs:
        world = mob.world
        rows.append([mob.track_id, mob.mob_id,
                     None if world is None else round(world[0], 1),
                     None if world is None else round(world[1], 1),
                     mob.action, now - mob.last_seen <= snapshot.fresh_s, mob.track_id in in_range])
    return rows


# 怪物轨迹记录每只怪一行的列（docs/backlog/MOB_CHASE.md 阶段 0，离线验证追怪用）
MOB_TRACK_COLUMNS = ('track_id', 'mob_id', 'world_x', 'world_feet_y', 'world_bbox', 'velocity',
                     'action', 'seen_age_s', 'fresh', 'in_range', 'attack_ready', 'killed_by_hp',
                     'score', 'bbox', 'first_seen_age_s', 'raw_action', 'hp_empty', 'die_vanished')


def _rounded(values, digits=1):
    return None if values is None else [round(float(v), digits) for v in values]


def _mob_track_record(snapshot, observation):
    """一次怪物识别帧的全部轨迹：人物位置 + 每只怪（列见 MOB_TRACK_COLUMNS）。
    时间都以本帧截图时刻为基准，离线回放不依赖记录时的墙钟。"""
    ts = observation.packet.timestamp
    in_range = set(snapshot.attack.in_range)
    rows = []
    for mob in snapshot.mobs:
        world = mob.world
        rows.append([mob.track_id, mob.mob_id,
                     None if world is None else round(world[0], 1),
                     None if world is None else round(world[1], 1),
                     _rounded(mob.world_bbox), _rounded(mob.velocity), mob.action,
                     round(ts - mob.last_seen, 3), ts - mob.last_seen <= snapshot.fresh_s,
                     mob.track_id in in_range, mob.attack_ready, mob.killed_by_hp,
                     round(mob.score, 3), _rounded(mob.bbox),
                     None if mob.first_seen is None else round(ts - mob.first_seen, 3),
                     getattr(mob, 'raw_action', '') or mob.action, getattr(mob, 'hp_empty', False),
                     getattr(mob, 'die_vanished', False)])
    pose, me = observation.pose, snapshot.self_obs
    return {'frame_id': observation.packet.frame_id, 'timestamp': ts,
            'context': observation.context.brief(), 'keys': sorted(observation.keys),
            'facing': observation.facing,
            'pose': {'ok': pose.ok, 'x': None if pose.x is None else round(pose.x, 1),
                     'feet_y': None if pose.feet_y is None else round(pose.feet_y, 1),
                     'raw': None if pose.raw_x is None else [round(pose.raw_x, 1), round(pose.raw_y, 1)],
                     'platform': pose.platform_id, 'rope': pose.rope_id},
            'self': {'position': me.position, 'feet_world': _rounded(me.feet_world),
                     'feet_screen': _rounded(me.feet_screen)},
            'projection_source': snapshot.projection_source,
            'attack_box_world': _rounded(snapshot.attack.box_world),
            'attack_inset': [_rounded(getattr(snapshot.attack, 'error_world', None)),
                             getattr(snapshot.attack, 'inset_reason', None)],
            'mobs': rows}


@dataclass(frozen=True)
class PerceptionSnapshot:
    observation: FrameObservation
    self_obs: SelfObservation
    mobs: tuple[TrackedMob, ...]
    attack: AttackView
    processing_ms: float
    error: str
    fresh_s: float
    stale_s: float
    warnings: tuple[str, ...] = ()
    projection_source: str | None = None   # visual / estimated：本帧攻击几何的来源；不可用时 None
    # 出手延迟度量：技能框内每只活怪第一次进框的帧时刻；框内从有怪变成没怪的帧时刻（PerceptionLoop 填写）
    in_range_since: tuple = ()
    in_range_empty_since: float | None = None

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
        attack["in_range_since"] = dict(self.in_range_since)
        attack["empty_since"] = self.in_range_empty_since
        if stale:
            attack.update(box_world=None, box_screen=None, polygon_world=None, polygon_screen=None)
        return {"frame_id": self.observation.packet.frame_id,
                "timestamp": self.observation.packet.timestamp, "age_s": round(age, 3),
                "stale": stale, "pose": self.observation.pose.brief(),
                "self": self.self_obs.brief(), "mobs": mobs, "attack": attack,
                "projection_source": None if stale else self.projection_source,
                "processing_ms": round(self.processing_ms, 2), "error": self.error,
                "warnings": list(self.warnings)}

    def workspace_overlay(self,now=None,extras=None):
        return self.overlay(now,workspace=True,extras=extras)

    def _projection(self, result):
        """同帧世界→屏幕换算：人物脚底锚点 + 攻击框世界 / 屏幕宽度之比；不可用时返回 None。"""
        me, attack = result['self'], result['attack']
        if result['stale'] or me.get('position') == 'unusable' or not me.get('feet_screen') or not me.get('feet_world'):
            return None
        scale = 1.
        world, screen = attack.get('box_world'), attack.get('box_screen')
        if world and screen and screen[2] > 0:
            scale = float(world[2])/float(screen[2])
        try:
            return WorldProjection(me['feet_screen'], me['feet_world'], scale)
        except ValueError:
            return None

    def overlay(self, now=None, *, workspace=False, extras=None):
        result = self.brief(now)
        image = self.observation.packet.image.copy()
        def rectangle(box, color, width=1):
            x, y, w, h = (int(round(v)) for v in box)
            cv2.rectangle(image, (x, y), (x+w, y+h), color, width)
        state = result["self"]
        if not result["stale"] and state["position"] != 'unusable':
            if state["position"] == 'visual':
                # 直接看见自己：整牌/弱证据用不同颜色，弱证据额外标注，避免和强证据混淆
                strong = state["evidence"] == 'strong'
                color = (180, 220, 60) if strong else (0, 150, 255)
                if state["nametag_box"]:
                    rectangle(state["nametag_box"], color)
                if state["body_box"]:
                    rectangle(state["body_box"], color)
                if state["feet_screen"]:
                    cv2.drawMarker(image, tuple(int(round(v)) for v in state["feet_screen"]),
                                   (0, 255, 255), cv2.MARKER_CROSS, 12, 1)
                if not strong:
                    x, y = (state["nametag_box"] or state["feet_screen"])[:2]
                    cv2.putText(image, "WEAK", (int(x), int(y)+20), cv2.FONT_HERSHEY_SIMPLEX,
                                .4, (0, 150, 255), 1)
            else:
                # 遮挡估计：红色斜十字与误差框，绝不得画成直接识别的样式（需求 §8）
                x, y = state["feet_screen"]
                ex, ey = state["error_screen"]
                cv2.drawMarker(image, (int(round(x)), int(round(y))), (0, 0, 255),
                               cv2.MARKER_TILTED_CROSS, 14, 1)
                rectangle((x-ex, y-ey, 2*ex, 2*ey), (0, 0, 255))
                cv2.putText(image, f'EST +-{max(ex, ey):.0f}px',
                            (int(round(x))-46, int(round(y-ey))-4), cv2.FONT_HERSHEY_SIMPLEX,
                            .4, (0, 0, 255), 1)
        for region in state["others"]:
            cv2.circle(image, (int(round(region["x"])), int(round(region["y"]))),
                       int(round(region["r"])), (255, 0, 0) if region["trusted"] else (120, 120, 120), 1)
        projection = self._projection(result) if extras else None
        for extra in (extras or ()) if projection is not None else ():
            # 追怪范围等：战斗循环给出的世界坐标框（MOB_CHASE §4.2），颜色与攻击框区分
            color = tuple(extra.get('color', (255, 200, 0)))
            box = extra.get('box_world')
            if box:
                sx, sy, sw, sh = projection.box_to_screen(box)
                rectangle((sx, sy, sw, sh), color, 2)
                if extra.get('label'):
                    cv2.putText(image, extra['label'], (int(sx)+4, int(sy)+14), cv2.FONT_HERSHEY_SIMPLEX, .45, color, 1)
            line = extra.get('line_world')
            if line:
                a, b = (tuple(int(round(v)) for v in projection.to_screen(p)) for p in line)
                cv2.line(image, a, b, color, 3)
                for end in (a, b):
                    cv2.line(image, (end[0], end[1]-10), (end[0], end[1]+10), color, 2)
        if result["attack"].get("polygon_screen"):
            # 攻击范围按实际形状画：梯形技能（双飞斩）跟随朝向、近窄远宽；矩形技能仍是矩形
            points = np.array([[int(round(x)), int(round(y))] for x, y in result["attack"]["polygon_screen"]], np.int32)
            cv2.polylines(image, [points], True, (255, 0, 255), 1)
        elif result["attack"]["box_screen"]:
            rectangle(result["attack"]["box_screen"], (255, 0, 255))
        for mob in result["mobs"]:
            if workspace and not mob['fresh']:continue
            color = (0,255,0) if workspace else (0, 255, 0) if mob["in_range"] else (0, 150, 255) if mob["fresh"] else (128, 128, 128)
            rectangle(mob["bbox"], color)
            x, y = (int(v) for v in mob["bbox"][:2])
            cv2.putText(image, f'{mob["track_id"]}:{mob["mob_id"]}', (x, max(12, y-3)), cv2.FONT_HERSHEY_SIMPLEX, .4, color, 1)
        cv2.putText(image, f'{state["identity"]} / {state["position"]} / {state["reason"]}',
                    (240, 36), cv2.FONT_HERSHEY_SIMPLEX, .4, (0, 255, 255), 1)
        cv2.putText(image, f'frame {result["frame_id"]} {self.processing_ms:.1f}ms' + (' STALE' if result["stale"] else ''),
                    (240, 20), cv2.FONT_HERSHEY_SIMPLEX, .5, (0, 255, 255), 1)
        return image


def root_runtime(template_root) -> Path:
    """data/templates → 仓库根下的 .runtime（测试里 template_root 在临时目录，缓存也跟着落在临时目录）。"""
    return Path(template_root).resolve().parents[1]/'.runtime'


class PerceptionEngine:
    def __init__(self, template_root: Path, mob_ids, cfg: dict, *, persist_player_cache=True):
        self.cfg = cfg.get("perception", {})
        self.runtime_cfg = cfg
        self.skill = selected_skill(cfg)
        character=cfg.get('character',{})
        name=character.get('name')
        directory=Path(template_root)/'player'
        if name:
            from src.common.profiles import character_name
            root=Path(template_root).resolve().parents[1]
            expected=(Path(template_root)/'players'/character_name(name)).resolve()
            relative=character.get('template_dir')
            directory=(root/relative).resolve() if relative else expected
            if not directory.is_relative_to(expected):raise ValueError('角色模板路径越界')
        # 人物识别的门面（06A §10.1）；self.tracker 是怪物跟踪器，名字不能复用。
        tracking_cfg = {"needs_facing": bool(self.skill.get("needs_facing", False)),
                        **self.cfg.get("self_tracking", {})}
        # 2026-11 重写的识别器（docs/specs/PLAYER_RECOGNITION_REWRITE.md）；学到的勋章模板、外貌样本按角色模板目录存盘。
        # 11-18 旧识别器（standalone，参考实现）已删
        from src.player.tracking.tracker import SelfTracker
        self.self_tracker = SelfTracker(directory, tracking_cfg, float(self.cfg.get("screen_to_world", 1.)),
                                        self.cfg.get("exclude", []), map_id=cfg.get('bot', {}).get('map_id', ''),
                                        cache_dir=(root_runtime(template_root)/'player_cache'/directory.name
                                                   if persist_player_cache else None))
        from src.perception.mob_yolo import build_mob_detector
        self.mobs = build_mob_detector(Path(template_root) / "mobs", mob_ids,
                                       {**self.cfg.get("mobs", {}), "exclude": self.cfg.get("exclude", [])},
                                       map_id=cfg.get('bot', {}).get('map_id', ''))
        self.tracker = MobTracker(self.cfg.get("tracker", {}))
        from src.perception.attack_inset import AttackInset
        self.attack_inset = AttackInset(self.cfg.get("attack_inset"))
        self._projected = None
        self._last_mobs: tuple = ()
        self._process_lock = threading.RLock()
        self._detector_pool = None
        self._closed = False

    def close(self):
        with self._process_lock:
            self._closed = True
            if self._detector_pool is not None:
                self._detector_pool.shutdown(wait=True, cancel_futures=True)
                self._detector_pool = None
            close = getattr(self.self_tracker, 'close', None)
            if close is not None:
                close()

    def replace_mobs(self, detector):
        # 地图切换必须等待当前同帧计算完成，避免旧检测结果污染新地图跟踪器。
        with self._process_lock:
            self.mobs = detector
            self.tracker.reset()
            self._last_mobs = ()
            self.self_tracker.map_id = str(self.runtime_cfg.get('bot', {}).get('map_id', ''))
            self.self_tracker.reset('map_changed')
            self.attack_inset.reset()

    def _apply_hp_bars(self, observation, self_obs, mobs):
        """一击必杀时怪物头顶会短暂出现清空血条（52×10 黑框白线），比死亡动作识别早得多：
        10-31 实测 16 个空血条里 14 个同帧本体仍识别为 move/stand。找到就把下方的怪判死。
        只扫人物附近区域（约 1.3ms）；没有人物位置时不整屏扫。有填充的血条只留证据，不改状态。"""
        cfg = self.cfg.get('hp_bars', {})
        if not cfg.get('enabled', False) or self_obs.position == 'unusable' or not self_obs.feet_screen:
            return mobs
        packet = observation.packet
        started = time.perf_counter()
        fx, fy = self_obs.feet_screen
        half, above, below = (float(cfg.get(k, d)) for k, d in
                              (('roi_half_width', 350), ('roi_above', 260), ('roi_below', 60)))
        bars = find_hp_bars(packet.image, (fx-half, fy-above, 2*half, above+below))
        killed, hp_ratios, hp_costs, links = set(), {}, {}, {}
        max_dx = float(cfg.get('max_dx', 24))
        gap_lo, gap_hi = (float(v) for v in cfg.get('gap', (10, 48)))
        # 10-31 长测：独角狮尾巴、移动滞后让框中心偏 16–25px、框顶偏低到 48px，3/4 随后 0.1–0.45s 被死亡动作判死
        # （是同一只怪）。放宽后，超出原核心范围的只在窗口里唯一一只怪时才认，避免把挨着的活怪判死。
        core_dx = float(cfg.get('core_dx', 16))
        core_lo, core_hi = (float(v) for v in cfg.get('core_gap', (10, 32)))
        empty_overlap_dx = float(cfg.get('empty_overlap_dx', 20))
        empty_high_hp_min = float(cfg.get('empty_high_hp_min', 0.45))
        for index, bar in enumerate(bars):
            best = nearest = None
            candidates = 0
            close_mobs = []
            for mob in mobs:
                if mob.bbox is None:
                    continue
                x, y, w, h = mob.bbox
                dx, gap = abs(x+w/2-bar.center_x), y-bar.bottom     # 实测 ±1px、18–24px
                cost = dx + abs(gap-21)
                if nearest is None or cost < nearest[0]:
                    nearest = (cost, mob, dx, gap)
                if dx <= max_dx and gap_lo <= gap <= gap_hi:
                    candidates += 1
                    close_mobs.append((cost, mob, dx, gap))
                    if best is None or cost < best[0]:
                        best = (cost, mob, dx, gap)
            if best is not None and candidates > 1 and not (best[2] <= core_dx and core_lo <= best[3] <= core_hi):
                best = None
            # 重叠怪空血条防串台（2026-12-19 P13 33.2s 实锤）：两只怪紧贴重叠时，死怪的空血条不可误绑到
            # 旁边刚读过中高血量（>=45%）的活怪身上，或有多只活怪紧挨在同一条空血下（<=empty_overlap_dx）时跳过误杀
            if best is not None and bar.empty:
                target_mob = best[1]
                tx, ty, tw, th = target_mob.bbox
                tcx = tx + tw / 2.0
                overlapping_peers = [
                    m for m in mobs
                    if m.track_id != target_mob.track_id and m.bbox is not None
                    and abs((m.bbox[0] + m.bbox[2] / 2.0) - tcx) <= empty_overlap_dx
                    and abs(m.bbox[1] - ty) <= 32.0
                ]
                if overlapping_peers:
                    high_hp = (target_mob.hp_ratio is not None and float(target_mob.hp_ratio) >= empty_high_hp_min)
                    peer_dying = any(
                        str(p.action).lower().startswith('die') or p.hp_empty or p.track_id in killed
                        for p in overlapping_peers
                    )
                    live_peer_under_bar = any(
                        m.track_id != target_mob.track_id and m.fresh
                        and not str(m.action).lower().startswith('die')
                        and dx <= core_dx and core_lo <= gap <= core_hi
                        for _, m, dx, gap in close_mobs
                    )
                    if high_hp or peer_dying or live_peer_under_bar:
                        best = None
            chosen = best or nearest
            if chosen is None:
                continue
            cost, mob, dx, gap = chosen
            # 没关联上的也记最近的怪（linked=False），用来判断对应范围该不该放宽
            links[index] = {'track_id': mob.track_id, 'mob_id': mob.mob_id, 'action': mob.action,
                            'fresh': mob.fresh, 'dx': round(dx, 1), 'gap': round(gap, 1), 'linked': best is not None}
            if best is not None and mob.fresh and not str(mob.action).lower().startswith('die'):
                if bar.empty:
                    killed.add(mob.track_id)
                elif bar.fill > 0.0 and (mob.track_id not in hp_costs or cost < hp_costs[mob.track_id]):
                    hp_ratios[mob.track_id] = bar.fill
                    hp_costs[mob.track_id] = cost
        for tid in killed:
            hp_ratios.pop(tid, None)
        timings = getattr(self, 'timings', None)
        if timings is not None:
            timings.add('hp_bars', (time.perf_counter()-started)*1000)
        if hp_ratios and hasattr(self.tracker, 'update_hp_ratios'):
            self.tracker.update_hp_ratios(hp_ratios, packet.timestamp)
        if killed:
            # 清空血条只算死亡迹象（多段血时会误报），和死亡动作一样等怪消失再确认，见 tracker.mark_killed
            self.tracker.mark_killed(killed, packet.timestamp, float(cfg.get('kill_hold_s', 1.5)))
        if not killed and not hp_ratios:
            return mobs
        out = []
        for m in mobs:
            if m.track_id in killed:
                out.append(replace(m, action=DEATH_SUSPECT_ACTION, hp_ratio=0.0))
            elif m.track_id in hp_ratios:
                out.append(replace(m, hp_ratio=hp_ratios[m.track_id]))
            else:
                out.append(m)
        return tuple(out)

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
            scale = float(self.cfg.get("screen_to_world", 1.))
            # 人物用上一帧怪物框排除自身区域，不等待本帧怪物检测（06A §10.2）。
            mob_boxes = tuple(mob.bbox for mob in self._last_mobs if mob.bbox is not None)
            self_obs = self.self_tracker.update(pkt.image, pose, observation.context,
                                                pkt.timestamp, pkt.frame_id, mob_boxes,
                                                keys=observation.keys, key_facing=observation.facing)
        except BaseException:
            # 不留下仍在使用检测器/本帧的任务；下一帧和换图都须等其退出。
            if future is not None:
                wait([future])
            raise
        player_done=time.perf_counter()
        hook = getattr(self, 'on_self_observation', None)
        if hook is not None:
            try:
                self.last_published = hook(self_obs)   # 11-18：定位用同一帧的镜头世界坐标代替小地图坐标
            except Exception:
                log.exception('视觉坐标交给定位失败')
        if detect_mobs:
            detections, mobs_elapsed = future.result() if future is not None else self._detect_mobs(pkt)
        tracking_started = time.perf_counter()
        projection = None
        feet_world = None
        error_screen = None
        projection_source = None
        if self_obs.position != 'unusable':
            projection = WorldProjection(self_obs.feet_screen, self_obs.feet_world, scale)
            feet_world = self_obs.feet_world
            projection_source = self_obs.position
            # 强视觉锚点不带误差；弱证据按人物识别给的误差内缩；遮挡估计按实测偏差分档内缩
            # （人物识别的 error_screen 是搜索范围、随看不见的时间增长，不能直接拿来缩攻击框）
        self.attack_inset.observe(pkt.timestamp, observation.keys, pose)
        error_screen, inset_reason = self.attack_inset.error(self_obs, pkt.timestamp)
        projected = projection is not None
        self._projected = projected
        if detect_mobs:
            mobs = self.tracker.update(detections, pkt.timestamp, projection)
        else:
            mobs = self.tracker.predict(pkt.timestamp, projection)
        mobs = self._apply_hp_bars(observation, self_obs, mobs)
        self._last_mobs = mobs
        delays = self.cfg.get('spawn_wait_ms', {}).get(str(self.runtime_cfg.get('bot', {}).get('map_id', '')), {})
        if delays:
            mobs = tuple(replace(m, attack_ready=(m.first_seen is not None and
                         pkt.timestamp >= m.first_seen + float(delays.get(m.mob_id, 0)) / 1000))
                         if delays.get(m.mob_id, 0) else m for m in mobs)
        from src.common.skills import hit_mode as _hit_mode
        attack = evaluate_attack(feet_world if projected else None, mobs,
                                 self.skill, observation.facing, projection,
                                 getattr(self.mobs, 'attack_overlap_area', 1500) *
                                 (projection.scale ** 2 if projected else 1),
                                 error_screen=error_screen,
                                 hit_mode=_hit_mode(self.runtime_cfg))
        attack = replace(attack, inset_reason=inset_reason)
        finished=time.perf_counter()
        timings=getattr(self,'timings',None)
        if timings is not None:
            timings.add('player',(player_done-player_started)*1000)
            if detect_mobs:timings.add('mobs',mobs_elapsed*1000)
            timings.add('tracking_attack',(finished-tracking_started)*1000)
            timings.add('perception',(finished-started)*1000)
        return PerceptionSnapshot(observation=observation, self_obs=self_obs, mobs=mobs,
                                  attack=attack, processing_ms=(time.perf_counter()-started)*1000,
                                  error=self.mobs.last_error,
                                  fresh_s=float(self.cfg.get("tracker", {}).get("fresh_s", .5)),
                                  stale_s=float(self.cfg.get("stale_s", .5)),
                                  warnings=tuple(getattr(self.mobs, "asset_warnings", ())),
                                  projection_source=projection_source)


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
        self._processed_at = -math.inf     # 上次真正处理到新帧的时刻（空轮询不算）
        self._last_detection_ts = None
        self._last_detection_clock = None
        self._detection_due = None
        self._mobs_suspended = False
        self._slow_period = None          # 测谎期间人物识别降频后的循环周期；None = 正常频率
        self._wake = threading.Event()    # 退出测谎或停止时立即叫醒，不等完降频后的长周期
        self._detection_count = self._tracking_count = 0
        self._listeners = []
        self._in_range_since: dict = {}
        self._live_in_range: frozenset = frozenset()
        self._empty_since = None
        self.mob_tracks = False          # 每次怪物识别都写一条轨迹记录（diagnostics.mob_tracks）
        subscribe = getattr(observations, 'add_listener', None)
        if subscribe is not None:
            subscribe(self._on_frame)

    def _on_frame(self):
        """新帧一发布就处理，不等下一个轮询点（定时轮询平均多等半个周期，30 帧/秒时约 16ms）。
        测谎降频期间不叫醒，仍按降频周期走。"""
        if self._slow_period is None:
            self._wake.set()

    @property
    def latest(self):
        with self._lock:
            return self._latest

    @property
    def mobs_suspended(self):
        return self._mobs_suspended

    @property
    def throttled(self):
        return self._slow_period is not None

    def set_lie_detector(self, active, *, pause_mobs=True, tracking_fps=0.):
        """测谎期间战斗已暂停；倒计时起人物无敌、按键已松开，位置不会变。
        pause_mobs：怪物检测白算还和 YOLO 抢显卡，暂停期间只外推已有轨迹（约 0.5s 后过期）。
        tracking_fps>0：人物识别降到这个频率而不是全关——保留身份连续，测谎结束马上接上，不用冷启动重新锁定。
        退出后立即叫醒循环，下一帧就检测并回到原频率，不等原来的检测栅格。"""
        active = bool(active)
        suspended = active and bool(pause_mobs)
        slow = 1. / float(tracking_fps) if active and tracking_fps and float(tracking_fps) > 0 else None
        if slow is not None:
            slow = max(slow, self.period)
        if suspended != self._mobs_suspended:
            self._mobs_suspended = suspended
            if not suspended:
                self._detection_due = None
            log.info('怪物检测%s', '暂停（测谎）' if suspended else '恢复')
        if slow != self._slow_period:
            self._slow_period = slow
            log.info('人物识别%s', f'降到 {1 / slow:g} 次/秒（测谎）' if slow else '恢复原频率')
        if not active:
            self._wake.set()

    def add_listener(self, callback):
        """技能框内活怪有变化时调用（感知线程里调用，回调必须很快返回）。"""
        self._listeners.append(callback)

    def _track_in_range(self, snapshot, ts):
        """记下框内每只活怪第一次进框、框内变空的帧时刻；返回 (带时刻的快照, 框内是否有变化)。"""
        if not isinstance(snapshot, PerceptionSnapshot):
            return snapshot, False
        combat_cfg = (getattr(self.engine, 'runtime_cfg', None) or {}).get('combat') or {}
        release_empty = bool(combat_cfg.get('release_on_empty_bar', False))
        release_die_vanish = bool(combat_cfg.get('release_on_die_vanish', True))
        present = frozenset(m.track_id for m in snapshot.mobs if m.track_id in snapshot.attack.in_range
                            and not str(m.action).lower().startswith('die'))
        # 满足提前松键条件的将死怪不算框里的活怪（触发 empty_since 与唤醒），但进框时刻照留：误报恢复后接着打不重新等反应
        live = present - {m.track_id for m in snapshot.mobs
                          if (release_empty and getattr(m, 'hp_empty', False))
                          or (release_die_vanish and getattr(m, 'die_vanished', False))}
        since = {tid: self._in_range_since.get(tid, ts) for tid in present}
        if live:
            self._empty_since = None
        elif self._live_in_range:
            self._empty_since = ts
        changed = bool(live - self._live_in_range) or (bool(self._live_in_range) and not live)
        self._in_range_since, self._live_in_range = since, live
        return replace(snapshot, in_range_since=tuple(since.items()),
                       in_range_empty_since=self._empty_since), changed

    def _effective_detection_period(self) -> float:
        """YOLO 后端按配置全速跑（30Hz）；自动退回模板匹配时按 template_max_fps（默认 12Hz）限频，防 CPU 打满。"""
        detector = getattr(self.engine, 'mobs', None)
        if detector is not None and mob_backend(detector) == 'template':
            mobs_cfg = getattr(self.engine, 'cfg', {}).get('mobs', {})
            cap_fps = float(mobs_cfg.get('template_max_fps', 12) or 12)
            if cap_fps > 0:
                return max(self.detection_period, 1.0 / cap_fps)
        return self.detection_period

    def _process_latest(self, clock_now):
        observation = self.observations.latest
        if observation is None:
            return
        packet_ts = observation.packet.timestamp
        if not math.isfinite(packet_ts) or (self._last_ts is not None and packet_ts <= self._last_ts):
            return
        self._last_ts = packet_ts
        self._processed_at = clock_now
        det_period = self._effective_detection_period()
        # 固定时间栅格避免帧量化把12Hz降成8Hz；只处理最新新帧，错过的栅格不补跑。
        detect_mobs = not self._mobs_suspended and (self._detection_due is None or clock_now >= self._detection_due)
        if detect_mobs:
            self._last_detection_ts, self._last_detection_clock = packet_ts, clock_now
            due = clock_now if self._detection_due is None else self._detection_due
            self._detection_due = due + (math.floor(max(0., clock_now-due)/det_period)+1)*det_period
        snapshot, changed = self._track_in_range(self.engine.process(observation, detect_mobs=detect_mobs),
                                                 packet_ts)
        with self._lock:
            self._latest = snapshot
        self.last_error = snapshot.error
        if changed:
            # 技能框里的活怪从无到有、多了新的、或全没了：立刻叫醒战斗循环出手/松键，不等它下一拍（5 次/秒）
            for listener in list(self._listeners):
                try:
                    listener()
                except Exception:
                    log.exception('感知变化通知失败')
        diagnostics = getattr(self, 'diagnostics', None)
        if diagnostics is not None and detect_mobs and self.mob_tracks and isinstance(snapshot, PerceptionSnapshot):
            # 不经 due() 限频：轨迹要每个识别帧都有，速度和进框时刻才算得准
            diagnostics.offer('mob_tracks', _mob_track_record(snapshot, observation))
        me = snapshot.self_obs if diagnostics is not None else None
        published = getattr(self.engine, 'last_published', None)
        nav = None if published is None else {
            't': published.t, 'x': None if published.x is None else round(published.x, 1),
            'platform': published.platform_id, 'rope': published.rope_id,
            'visual': bool(getattr(published, 'visual', False)),
            'visual_y': None if getattr(published, 'visual_y', None) is None else round(published.visual_y, 1)}
        # 定位实际发布的平台 / 绳 / 是否视觉一变就记一条（查平台闪烁、单帧离地）
        state = None if me is None else (me.identity, me.position, me.evidence, snapshot.error,
                                         None if nav is None else (nav['platform'], nav['rope'], nav['visual']))
        if me is not None and diagnostics.due('perception', state):
            self_brief = me.brief()
            # 人物识别明细（名牌各阶段）占每行大半体积，单独按更低频率保留；状态变化时照记。
            if not diagnostics.due('perception.diag', state, detail=True):
                self_brief.pop('diag', None)
            diagnostics.offer('perception', {
                'frame_id': observation.packet.frame_id, 'timestamp': packet_ts,
                'capture_backend': observation.packet.backend,
                'context': observation.context.brief(), 'keys': sorted(observation.keys),
                'facing': observation.facing, 'pose': observation.pose.brief(), 'published': nav,
                'self': self_brief, 'processing_ms': snapshot.processing_ms,
                'age_s': max(0., time.perf_counter()-packet_ts),
                'detect_mobs': detect_mobs, 'projection_source': snapshot.projection_source,
                'error': snapshot.error, 'warnings': list(snapshot.warnings),
                **({'mobs': _mob_rows(snapshot, clock_now)}
                   if observation.context.mode == 'recovering' else {})})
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
            self._wake.clear()     # 先清再处理：处理期间来的叫醒不会丢
            due = time.perf_counter()+(self._slow_period or self.period)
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
            self._wake.wait(max(0., due-time.perf_counter()))
            # 被新帧提前叫醒时，离上次处理新帧至少隔 0.8 个周期：跟踪频率仍是上限（低档位靠它降频），
            # 又给帧间隔的抖动留了余量
            early = self._processed_at+self.period*.8-time.perf_counter()
            if early > 0 and self._slow_period is None:
                self._halt.wait(early)

    def stop(self):
        self._halt.set()
        self._wake.set()
        if self.is_alive():
            self.join(timeout=2.)
        elif self.ident is None:
            self.engine.close()
