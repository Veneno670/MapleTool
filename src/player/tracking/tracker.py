"""人物识别入口（2026-11 重写；11-18 起唯一实现，旧的 StandaloneSelfTracker 已删）。

思路（docs/specs/PLAYER_RECOGNITION_REWRITE.md）：
- 身份只由完整名字建立；锁定后，勋章行、外貌只负责“在哪”。
- 每帧把画面对到地图渲染图上得到镜头位置，人物位置记成**世界坐标**（精确到像素）。
  人物停稳后世界坐标不变，镜头怎么滑都能换算回屏幕位置——这就是“原地保持”，不会过期。
  实测（2026-11-16 素材）：停稳 0.4 秒后，连续读到名字的帧换算出的世界坐标九成相差 0px、最大 5px。
- 人物在动且没有视觉证据时，用小地图坐标加一个学到的固定偏差，误差按小地图一格算。
"""
from __future__ import annotations

from dataclasses import replace
import json
import math
from pathlib import Path
import time

import cv2
import numpy as np

from src.player.contract import OtherRegion, SelfObservation

from .camera import SceneCamera
from .facing import FacingEstimator
from .name import NameReader

MAPS_ROOT = Path(__file__).resolve().parents[3]/'data'/'maps'
MOVE_KEYS = frozenset(('left', 'right', 'up', 'down', 'jump', 'teleport'))

DEFAULTS = {
    'min_dot_confidence': .6,
    'stale_reset_s': .5,
    'other_margin_px': 24.,
    'settle_s': .4,             # 松开移动键、黄点不再变之后多久算停稳
    'acquire_interval_s': .2,   # 未锁定时全屏找名字的间隔（一次约 13ms）
    'recheck_interval_s': 1.,   # 锁定但没读到名字时，隔这么久全屏核对一次
    'recheck_seen_interval_s': 5.,   # 同上，但其他线索刚确认过位置时用这个更长的间隔
    'name_margin_px': (28., 18.),   # 在预测位置周围找名字的最小范围（半宽、半高）
    'camera_lost_name_s': .8,       # 镜头偶发对不上时，刚见过自己这么久内仍在上一脚点小范围续跟名牌，防进 0.2s 盲区
    'camera_lost_name_margin_px': (64., 36.),
    'camera_radius_px': 48,
    'cue_error_px': {'medal': 2., 'appearance': 5.},
    'hold_error_px': 3.,        # 停稳后保持时对外报告的误差下限
    'moving_error_px': 16.,     # 在动且没有视觉证据时的横向误差（没有量化步长时用）
    'vertical_error_px': 4.,
    'lost_after_s': 8.,         # 镜头对不上、又一直没有任何视觉证据，超过这么久算丢失
}


def _read_image(path, flags=cv2.IMREAD_COLOR):
    path = Path(path)
    if not path.is_file():
        return None
    data = path.read_bytes()
    return cv2.imdecode(np.frombuffer(data, np.uint8), flags) if data else None


class SelfTracker:
    def __init__(self, directory, cfg, scale, exclude, *, map_id='', maps_root=MAPS_ROOT, clock=time.perf_counter,
                 cache_dir=None):
        self.cfg = {**DEFAULTS, **(cfg or {})}
        self.scale, self.exclude = float(scale), tuple(tuple(b) for b in (exclude or ()))
        if not math.isfinite(self.scale) or self.scale <= 0:
            raise ValueError('screen_to_world 必须为正数')
        self.directory, self.maps_root, self.clock = Path(directory), Path(maps_root), clock
        self.map_id = str(map_id)
        self.missing: list[str] = []
        self.reader = None
        self.name_to_feet = (0., 0.)
        self.cues = []               # 锁定后的定位线索（勋章行、外貌），按优先级排列
        self._camera_map, self._camera = None, None
        self._session = self._shape = None
        self.cache_path = None if cache_dir is None else Path(cache_dir)/'learned.npz'
        self._signature = ''
        self._saved_at = 0.
        try:
            self._load_templates()
            self._load_cache()
        except (ValueError, OSError) as exc:
            self.missing.append(str(exc))
        # 画面朝向：按配置启用（默认开启；没截头部特征模板时 FacingEstimator 自动禁用），
        # 即使当前技能不要求朝向（needs_facing=false），也持续核对反向瞬移等动作后的真实朝向。
        facing_cfg = dict(self.cfg.get('facing') or {})
        self.facing = FacingEstimator(next((cue for cue in self.cues if cue.name == 'appearance'), None),
                                      facing_cfg)
        self.reset()

    # ---- 学到的勋章模板、外貌样本存盘：下次启动直接用，由各线索在读到名字时自行核对 ----
    def _load_cache(self):
        import hashlib
        digest = hashlib.sha1()
        for name in ('nametag.png', 'feature.png', 'feature_mask.png', 'meta.json'):
            path = self.directory/name
            digest.update(path.read_bytes() if path.is_file() else b'-')
        self._signature = digest.hexdigest()
        if self.cache_path is None or not self.cache_path.is_file():
            return
        try:
            with np.load(self.cache_path, allow_pickle=False) as data:
                if str(data['signature']) != self._signature:
                    return              # 重新截过模板：旧的学习结果作废
                for cue in self.cues:
                    cue.load(data)
        except (OSError, ValueError, KeyError):
            pass                        # 缓存坏了就当没有，重新学

    def save_cache(self, now=None, force=False):
        if self.cache_path is None or not any(getattr(cue, 'dirty', False) for cue in self.cues):
            return False
        if not force and now is not None and now-self._saved_at < 30.:
            return False
        state = {'signature': np.array(self._signature)}
        for cue in self.cues:
            state.update(cue.state())
            cue.dirty = False
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.cache_path.with_name('learned.tmp.npz')
            np.savez(temporary, **state)
            temporary.replace(self.cache_path)
        except OSError:
            return False
        self._saved_at = now or 0.
        return True

    # ---- 模板 ----
    def _load_templates(self):
        meta_path = self.directory/'meta.json'
        if not meta_path.is_file():
            raise ValueError('缺少角色标定 meta.json，请截取角色模板')
        self.meta = json.loads(meta_path.read_text(encoding='utf-8'))
        plate = _read_image(self.directory/'nametag.png')
        if plate is None:
            raise ValueError('缺少名牌截图，请截取角色模板')
        feet = self.meta.get('feet_offset')
        if (not isinstance(feet, list) or len(feet) != 2
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in feet)):
            raise ValueError('缺少有效脚底标定，请重新截取角色模板')
        box = self.meta.get('name_text_box')
        self.reader = NameReader(plate, tuple(box) if box else None)
        # 脚点 = 名牌截图左上角 + (宽/2 + dx, 高/2 + dy)；2026-11-16 用实机日志核对过（差 0px）
        self.name_to_feet = (plate.shape[1]/2+float(feet[0]), plate.shape[0]/2+float(feet[1]))
        from .medal import MedalCue
        if self.cfg.get('medal', True):
            self.cues.append(MedalCue(plate.shape[:2], self.name_to_feet))
        self._load_appearance(feet)

    def _load_appearance(self, feet):
        """手截的帽子/头部特征作起始样本；没有截就没有外貌线索（名字、勋章行、保持仍然工作）。"""
        spec, origin = self.meta.get('feature'), self.meta.get('body_offset')
        feature = _read_image(self.directory/'feature.png')
        mask = _read_image(self.directory/'feature_mask.png', cv2.IMREAD_GRAYSCALE)
        if (not self.cfg.get('appearance', True) or feature is None or mask is None or not isinstance(spec, dict)
                or not isinstance(origin, list) or spec.get('facing') not in ('left', 'right')
                or not isinstance(spec.get('box'), list) or mask.shape != feature.shape[:2]):
            return
        from .appearance import AppearanceCue
        # 全身截图里的脚点 = 名牌中心在全身图里的位置 + 脚底偏移；特征框也在全身图坐标里
        px, py = origin[0]+float(feet[0]), origin[1]+float(feet[1])
        self.cues.append(AppearanceCue(feature, mask, (spec['box'][0]-px, spec['box'][1]-py), spec['facing']))

    @property
    def ready(self):
        return self.reader is not None and not self.missing

    def close(self):
        self.save_cache(force=True)
        for cue in self.cues:
            close = getattr(cue, 'close', None)
            if close:
                close()

    def reset(self, reason=''):
        self._locked = False
        self._offset = None          # 镜头位置（见 camera.py）
        self._world = None           # 人物脚点的精确世界坐标
        self._error = None           # 对应的屏幕误差
        self._bias = None            # 精确世界坐标 − 小地图坐标（学到的固定偏差）
        self._last_bias_world = None
        self._acquiring_since = None
        self._missing_warned = False
        self._prev_raw = None
        self._moved_at = None
        self._last_seen = self._last_strong = None
        self._last_position_at = None
        self._stale_since = None
        self._next_full_search = 0.
        self._last_feet = None
        for cue in getattr(self, 'cues', ()):
            cue.reset()
        facing = getattr(self, 'facing', None)
        if facing is not None:
            facing.reset()

    # ---- 镜头 ----
    def camera(self):
        if self._camera_map != self.map_id:
            self._camera_map, self._camera = self.map_id, None
            if abs(self.scale-1.) < 1e-6 and self.map_id:
                try:
                    self._camera = SceneCamera.from_map_dir(self.maps_root/self.map_id)
                except (OSError, ValueError, KeyError):
                    self._camera = None
        return self._camera

    def _locate_camera(self, gray, guess, exclude, radius=None):
        camera = self.camera()
        if camera is None or guess is None:
            return None
        radius = int(radius or self.cfg['camera_radius_px'])
        found = camera.locate(gray, guess, radius, exclude)
        if found is None and radius < 96:
            found = camera.locate(gray, guess, 96, exclude)
        return found[0] if found else None

    # ---- 主流程 ----
    def update(self, frame, pose, context, timestamp, frame_id, mob_boxes=(), keys=(), key_facing=None):
        """key_facing：本帧的按键朝向（InputDriver.facing），只用来和画面朝向对比。"""
        self._seen = None
        obs = self._update(frame, pose, context, timestamp, frame_id, mob_boxes, keys)
        gray, feet, grounded = self._seen or (None, None, False)
        diag = self.facing.update(gray, feet, timestamp, frozenset(keys or ()), grounded, key_facing)
        return replace(obs, facing=self.facing.facing, diag={**obs.diag, 'facing': diag})

    def _update(self, frame, pose, context, timestamp, frame_id, mob_boxes=(), keys=()):
        def unusable(reason, identity='unknown', diag=None):
            return SelfObservation(timestamp, frame_id, identity, False, 'none', 'unusable',
                                   last_seen_ts=self._last_seen, last_strong_ts=self._last_strong,
                                   reason=reason, diag={'backend': 'tracking', **(diag or {})})
        if not self.ready:
            return unusable('templates_missing', diag={'missing': self.missing})
        shape = frame.shape[:2]
        if self._session != context.session or self._shape != shape:
            self.reset('session_or_resolution_changed')
            self._session, self._shape = context.session, shape
        mm = getattr(pose, 'minimap', None)
        fresh = bool(pose and pose.ok and pose.t == timestamp and 0 <= self.clock()-timestamp <= .25
                     and mm and mm.ok and mm.timestamp == timestamp
                     and not mm.ambiguous and not mm.offset_from_hold
                     and mm.confidence >= self.cfg['min_dot_confidence']
                     and all(isinstance(v, (int, float)) and math.isfinite(v)
                             for v in (pose.raw_x, pose.x, pose.feet_y)))
        if not fresh:
            # 一帧慢或黄点一时不清不清空已锁定的身份；持续不可信才清
            if self._stale_since is None:
                self._stale_since = timestamp
            if timestamp-self._stale_since > float(self.cfg['stale_reset_s']):
                self.reset('minimap_unreliable')
            return unusable('minimap_unreliable')
        self._stale_since = None

        keys = frozenset(keys or ())
        raw = (float(pose.raw_x), float(pose.raw_y if pose.raw_y is not None else pose.feet_y))
        # 用纯小地图的读数（定位接入视觉坐标后 pose.x / feet_y 可能已经是视觉的，拿它学偏差会自己学自己）
        mm_x = getattr(pose, 'minimap_x', None)
        mm_feet = getattr(pose, 'minimap_feet_y', None)
        mm_x = float(pose.x) if mm_x is None else float(mm_x)
        mm_feet = float(pose.feet_y) if mm_feet is None else float(mm_feet)
        if keys & MOVE_KEYS or raw != self._prev_raw or self._moved_at is None:
            self._moved_at = timestamp
        self._prev_raw = raw
        settled = timestamp-self._moved_at >= float(self.cfg['settle_s'])
        grounded = getattr(pose, 'platform_id', None) is not None
        step = pose.step or (1., 1.)
        mini = (mm_x, mm_feet)
        # 滤波后的 x 在瞬移、被撞开后要好几帧才跟上（2026-11-16 素材：瞬移后偏差到 140px）；
        # 它和黄点原始位置差出一格以上时，说明滤波还没跟上，改用原始位置。
        if abs(mini[0]-float(pose.raw_x)) > float(step[0]):
            mini = (float(pose.raw_x)+float(step[0])/2, mini[1])
        diag = {'settled': settled, 'grounded': grounded}

        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        ui = list(self.exclude)+([tuple(mm.inner_box)] if getattr(mm, 'inner_box', None) else [])
        blocked = ui+[tuple(b) for b in mob_boxes]
        camera = self.camera()
        offset = self._locate_camera(gray, self._offset, blocked) if self._offset is not None else None
        if camera is None:
            diag['camera'] = 'no_scene'      # 地图没有渲染图（或画面比例不是 1:1）：只能靠名字，没有保持和估计
        elif self._offset is not None and offset is None:
            diag['camera'] = 'lost'
        self._offset = offset

        # 预测：停稳就保持世界坐标；在动就用小地图坐标 + 学到的偏差
        predicted = error = None
        source = None
        if self._locked and offset is not None and grounded:
            if settled and self._world is not None:
                world, source = self._world, 'hold'
                error = (max(float(self.cfg['hold_error_px']), self._error[0]),
                         max(float(self.cfg['vertical_error_px']), self._error[1]))
            elif self._bias is not None:
                world, source = (mini[0]+self._bias[0], mini[1]+self._bias[1]), 'minimap'
                error = (max(float(step[0])/self.scale, 1.) if pose.step else float(self.cfg['moving_error_px']),
                         float(self.cfg['vertical_error_px']))
                self._world, self._error = world, error
            else:
                world = None
            if world is not None:
                predicted = camera.screen_of(world, offset)

        # 视觉证据：名字 → 其他线索
        feet = evidence = reason = None
        body_box = None
        hit = self._read_name(frame, predicted, error, timestamp, shape)
        if hit is not None:
            feet = (hit.x+self.name_to_feet[0], hit.y+self.name_to_feet[1])
            evidence, reason = 'strong', 'name'
        elif self._locked and predicted is not None:
            for cue in self.cues:
                found = cue.locate(frame, gray, predicted, error, blocked)
                if found is not None:
                    feet, evidence, reason = found, 'weak', cue.name
                    break
        if feet is not None and not (0 <= feet[0] < shape[1] and 0 <= feet[1] < shape[0]):
            feet = None

        regions = None
        if feet is not None:
            regions = self._others(pose, feet, (0., 0.) if evidence == 'strong' else
                                   (float(self.cfg['cue_error_px'].get(reason, 6.)),)*2)
            if any(region.contains(feet) for region in regions):
                # 落在其他玩家点位上：不认，也不拿它更新任何状态
                return unusable('other_player_overlap', 'ambiguous' if self._locked else 'acquiring', diag)
            if evidence == 'strong':
                if not self._locked or offset is None:
                    # 首次锁定或镜头丢了：用名字位置反推镜头的大致位置，再精确对一次
                    if camera is not None:
                        bias = self._bias or (0., 0.)
                        guess = (mini[0]+bias[0]-camera.origin[0]-feet[0], mini[1]+bias[1]-camera.origin[1]-feet[1])
                        offset = self._locate_camera(gray, guess, blocked, radius=64)
                        self._offset = offset
                self._locked = True
                self._last_strong = timestamp
            self._last_seen = timestamp
            self._last_position_at = timestamp
            self._last_feet = feet
            cue_error = (0., 0.) if evidence == 'strong' else (float(self.cfg['cue_error_px'].get(reason, 6.)),)*2
            if offset is not None and grounded:
                self._world, self._error = camera.world_of(feet, offset), cue_error
                if evidence == 'strong':
                    raw_bias = (self._world[0]-mini[0], self._world[1]-mini[1])
                    cap_x = max(12.0, float(step[0]) * 1.5)
                    cap_y = max(12.0, float(step[1]) * 1.5)
                    measured = (min(max(raw_bias[0], -cap_x), cap_x),
                                min(max(raw_bias[1], -cap_y), cap_y))
                    if self._bias is None:
                        self._bias = measured
                        self._last_bias_world = self._world
                    elif settled and (self._last_bias_world is None
                                      or math.hypot(self._world[0]-self._last_bias_world[0],
                                                    self._world[1]-self._last_bias_world[1]) >= 24.0):
                        # 仅在不同驻点更新偏差，防止单点长挂两小时把偏差过拟合到单一小地图量化格
                        self._bias = tuple(.8*old+.2*new for old, new in zip(self._bias, measured))
                        self._last_bias_world = self._world
            self._acquiring_since = None
            self._missing_warned = False
            for cue in self.cues:
                cue.learn(frame, gray, feet, evidence, reason, timestamp, keys, settled,
                          world=self._world if offset is not None and grounded else None)
            self.save_cache(timestamp)
            world_camera = camera.world_of(feet, offset) if camera is not None and offset is not None else None
            self._seen = (gray, feet, grounded)
            # 怪物投影与人物用同一套世界坐标（定位已改用镜头坐标；11-18 统计刷新点时小地图口径整体偏约 9px）
            return SelfObservation(timestamp, frame_id, 'locked', True, evidence, 'visual', feet_screen=feet,
                                   feet_world=world_camera or mini, error_screen=cue_error, body_box=body_box,
                                   others=tuple(regions), last_seen_ts=self._last_seen,
                                   last_strong_ts=self._last_strong, reason=reason,
                                   diag={'backend': 'tracking', **diag}, world_camera=world_camera)

        if not self._locked:
            if self._acquiring_since is None:
                self._acquiring_since = timestamp
            missing_s = round(max(0., timestamp - self._acquiring_since), 1)
            diag['character_missing_s'] = missing_s
            if missing_s >= 6.0 and not self._missing_warned:
                self._missing_warned = True
                import logging
                logging.getLogger(__name__).warning(
                    '连续 %.1f 秒在游戏画面中未找到所选角色名牌（%s），请核对配置角色与当前登录角色是否一致',
                    missing_s, self.meta.get('character', ''))
            return unusable('not_found', 'acquiring', diag)
        if predicted is None or not (0 <= predicted[0] < shape[1] and 0 <= predicted[1] < shape[0]):
            # 镜头对不上、在空中/绳上，或估计出了画面：本帧没有位置
            if self._last_position_at is not None and timestamp-self._last_position_at > float(self.cfg['lost_after_s']):
                self._world = self._error = None
            why = 'airborne' if not grounded else 'camera_unavailable' if offset is None else 'outside_frame'
            return unusable(why, 'lost', diag)
        regions = self._others(pose, predicted, error)
        if any(region.contains(predicted) for region in regions):
            return unusable('other_player_overlap', 'ambiguous', diag)
        self._last_position_at = timestamp
        return SelfObservation(timestamp, frame_id, 'locked', False, 'none', 'estimated',
                               feet_screen=predicted, feet_world=mini, error_screen=error,
                               others=tuple(regions), last_seen_ts=self._last_seen,
                               last_strong_ts=self._last_strong, reason=source,
                               diag={'backend': 'tracking', **diag})

    # ---- 名字 ----
    def _read_name(self, frame, predicted, error, timestamp, shape):
        th, tw = self.reader.shape
        if predicted is not None:
            mx, my = self.cfg['name_margin_px']
            half = (max(float(mx), error[0]+12.), max(float(my), error[1]+10.))
            origin = (predicted[0]-self.name_to_feet[0], predicted[1]-self.name_to_feet[1])
            hits = self.reader.read(frame, (origin[0]-half[0], origin[1]-half[1], tw+2*half[0], th+2*half[1]))
            if hits:
                return min(hits, key=lambda h: abs(h.x-origin[0])+abs(h.y-origin[1]))
        elif (self._locked and self._last_feet is not None and self._last_seen is not None
              and 0 <= timestamp - self._last_seen <= float(self.cfg['camera_lost_name_s'])):
            # 镜头偶发对不上时，在上一帧脚点小范围续跟名牌（<0.3ms），避免掉进 0.2s 全屏冷却盲区清空怪物列表
            mx, my = self.cfg['camera_lost_name_margin_px']
            origin = (self._last_feet[0]-self.name_to_feet[0], self._last_feet[1]-self.name_to_feet[1])
            hits = self.reader.read(frame, (origin[0]-float(mx), origin[1]-float(my), tw+2*float(mx), th+2*float(my)))
            hits = [h for h in hits if not self._in_ui(h.x+tw/2, h.y+th/2)]
            if len(hits) == 1:
                return hits[0]
            if hits:
                return min(hits, key=lambda h: abs(h.x-origin[0])+abs(h.y-origin[1]))
        # 全屏找：未锁定时用来首次锁定；锁定后隔一段时间核对一次，防止估计悄悄跑偏
        tracking = self._locked and predicted is not None
        interval = self.cfg['recheck_interval_s'] if tracking else self.cfg['acquire_interval_s']
        # 勋章行或外貌刚确认过位置时不用急着全屏核对（一次约 13ms），拉长到 recheck_seen_interval_s
        if tracking and self._last_seen is not None and timestamp-self._last_seen < float(self.cfg['recheck_interval_s']):
            interval = self.cfg['recheck_seen_interval_s']
        recent = self._last_strong is not None and timestamp-self._last_strong < float(interval)
        if timestamp < self._next_full_search or (self._locked and predicted is not None and recent):
            return None
        self._next_full_search = timestamp+float(interval)
        hits = self.reader.read(frame, None, limit=3)
        hits = [h for h in hits if not self._in_ui(h.x+tw/2, h.y+th/2)]
        return hits[0] if len(hits) == 1 else None      # 画面里有两个“自己的名字”时谁也不认

    def _in_ui(self, x, y):
        return any(bx <= x < bx+bw and by <= y < by+bh for bx, by, bw, bh in self.exclude)

    # ---- 其他玩家 ----
    def _others(self, pose, feet, error):
        regions = []
        for dot in getattr(pose, 'others', ()) or ():
            px = feet[0]+(dot.world_feet[0]-pose.x)/self.scale
            py = feet[1]+(dot.world_feet[1]-pose.feet_y)/self.scale
            radius = max(error)+max(pose.step or (1, 1))/(2*self.scale)+float(self.cfg['other_margin_px'])
            regions.append(OtherRegion(px, py, radius, dot.kind, dot.confirmed and not dot.ambiguous))
        return regions
