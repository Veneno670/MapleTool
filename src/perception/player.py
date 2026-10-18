"""角色识别：名牌/勋章多分区投票为主，整身外观（帽子至名牌）兜底；纯离线 BGR 图像输入。

名牌、勋章被地形或技能光效遮住时，在上次确认位置附近用整身外观（body.png 静态模板 +
名牌清晰时在线学到的当前姿势）重新定位，反推名牌中心，脚底/攻击框沿用同一几何。
"""

from dataclasses import dataclass, replace
from pathlib import Path
import math
import time

import cv2
import numpy as np

from src.perception.body import BodyModel


@dataclass(frozen=True)
class PlayerView:
    found: bool
    nametag_center: tuple | None = None
    feet: tuple | None = None
    body_box: tuple | None = None
    score: float = 0
    votes: int = 0
    facing: str = "right"
    reason: str = ""
    ts: float = 0
    source: str = ""                 # nametag：名牌/勋章投票；body：整身外观
    visual_facing: str | None = None  # 在线外观模板给出的视觉朝向（仅诊断）
    identity: str = 'unknown'

    def brief(self):
        return {"found": self.found,
                "nametag_center": list(self.nametag_center) if self.nametag_center is not None else None,
                "feet": list(self.feet) if self.feet is not None else None,
                "body_box": list(self.body_box) if self.body_box is not None else None,
                "score": float(self.score), "votes": int(self.votes),
                "facing": self.facing, "reason": self.reason, "ts": float(self.ts),
                "source": self.source, "visual_facing": self.visual_facing, "identity": self.identity}


@dataclass(frozen=True)
class _Part:
    name: str
    gray: np.ndarray
    coarse: np.ndarray
    hsv: np.ndarray
    background: np.ndarray
    offset: tuple
    rect: tuple
    full: bool


@dataclass(frozen=True)
class _Vote:
    part: _Part
    center: tuple
    score: float
    color: float


class PlayerDetector:
    def __init__(self, template_dir: Path, cfg: dict):
        self.cfg = dict(cfg)
        from src.perception.feature import PolygonFeature
        self.feature = PolygonFeature(template_dir, cfg.get('feature', {}))
        self.joint_identity = bool(cfg.get('joint_identity', False) or self.feature.configured)
        self._joint_at = None
        self._full_at = -math.inf       # 有跟踪中心时全屏粗检的最近一次时间
        self._challenger = None         # 跳变候选的 (中心, 连续帧数)：design/02 §3.4 防误认
        self.diag = {}                  # 每帧诊断：阶段、投票数、拒绝原因（只写不读，供实机取证）
        self._own = None                # 自己可行的屏幕区域 (x, y, r)，由定点模块给出
        self._others = ()               # 本帧可信的其他玩家/队友屏幕区域
        self._learn = True              # 是否允许更新在线外观模板
        self._defer_learn = False       # 定点仲裁下推迟到 commit_learning 再写模板
        self._pending_learn = None      # 待仲裁的 (画面, 名牌中心, 时间, 朝向)
        self.parts = []
        self.missing = []
        self._last_center = None
        self._pending_search = []
        self._search_shape = None
        medal_dx, medal_dy = cfg.get("medal_offset", [0, 22])
        for name, delta in (("nametag", (0, 0)), ("medal", (medal_dx, medal_dy))):
            path = Path(template_dir) / f"{name}.png"
            image = None
            if path.is_file():
                try:
                    image = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
                except (OSError, cv2.error):
                    pass
            if image is None or min(image.shape[:2]) < 2:
                self.missing.append(name)
                continue
            self.parts.extend(self._split(name, image, delta))
        # 大范围提名只用中央与两端部件（每块牌 4 个）：粗检成本与模板数成正比，
        # 命中点随后用全部部件在原尺度复核，因此提名可以比验收宽松。
        self.nomination = [p for p in self.parts
                           if p.full or ".edge" in p.name
                           or p.name.endswith(("third1", "row0_1", "row1_1"))] or list(self.parts)
        body_cfg = dict(cfg.get("body", {}))
        self.body = BodyModel(body_cfg) if body_cfg.get("enabled", True) else None
        self._confirmed = None      # (名牌中心, 时间, 来源, 小地图世界坐标)：整身搜索的位置先验
        self._world = None
        self._world_trusted = False
        # 小地图身份核验的参照：最近一次“名牌位移与小地图位移一致”的 (名牌中心, 时间, 世界坐标)。
        # 只在小地图黄点高置信时建立和使用；过期后不再核验，退回居中先验（不让旧参照连锁出错）。
        self._verified = None
        self.last_identity = 'unknown'   # 'verified' / 'unknown' / 'rejected'（诊断用）
        if self.body is not None:
            offset = cfg.get("body_offset")
            meta = Path(template_dir) / "meta.json"
            if offset is None and meta.is_file():
                import json
                try:
                    offset = json.loads(meta.read_text(encoding="utf-8")).get("body_offset")
                except (OSError, ValueError):
                    offset = None
            self.body.load(template_dir, offset)

    @staticmethod
    def _split(name, image, delta):
        h, w = image.shape[:2]
        pw, ph = max(2, math.ceil(w * 0.4)), max(2, math.ceil(h * 2 / 3))
        xs = (0, (w - pw) // 2, w - pw)
        rects = [("full", 0, 0, w, h)]
        # 主分区独立覆盖三等份，避免两根梯边同时污染左右宽分区。
        edges = (0, w // 3, w * 2 // 3, w)
        rects.extend((f"third{i}", edges[i], 0, edges[i + 1] - edges[i], h) for i in range(3))
        # 六个重叠小块沿模板自身坐标保留完整中心偏移。
        if name == "nametag":
            rects.extend((f"row{j}_{i}", x, y, pw, ph)
                         for j, y in enumerate((0, h - ph)) for i, x in enumerate(xs))
        else:
            # 柱子可遮住整个名牌和大半勋章；两端各一成仍保留独立颜色/文字锚点。
            edge_width = max(2, w // 10)
            rects.extend((("edge_left", 0, 0, edge_width, h),
                          ("edge_right", w - edge_width, 0, edge_width, h)))
        for label, x, y, width, height in rects:
            crop = image[y:y + height, x:x + width]
            hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV).astype(np.float32)
            valid = (hsv[:, :, 2] >= 35) & ~((hsv[:, :, 1] < 30) & (hsv[:, :, 2] > 200))
            gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
            coarse = cv2.resize(gray, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
            yield _Part(f"{name}.{label}", gray, coarse,
                        hsv, valid, (w / 2 - x - delta[0], h / 2 - y - delta[1]),
                        (x, y, width, height), label == "full")

    def detect(self, frame: np.ndarray, ts: float, facing: str = "right", world=None,
               world_trusted: bool = False, others=(), own=None, learn: bool = True,
               defer_learn: bool = False) -> PlayerView:
        """world：本帧小地图定位的世界坐标 (x, feet_y)，没有有效定位时为 None。
        整身兜底用它区分自己与外观相近的其他玩家。
        world_trusted：小地图黄点高置信（形状吻合、无歧义、连续帧一致）。只有可信时才用它
        否决名牌候选——黄点识别出错不能反过来把真正的自己判成别人。
        others：本帧可信的其他玩家/队友屏幕区域 ((x, y, r), ...)，在接受候选和学习模板之前生效。
        own：自己可行的屏幕区域 (x, y, r)；与 others 明显分离时，命中他人区域的候选不能成为自己。
        learn：允许更新在线外观模板；estimated/uncertain 与点位重叠期间必须为 False。
        defer_learn：把模板写入推迟到 ``commit_learning``；定点仲裁下必须为 True，
        否则会出现“先学习、后被状态机拒绝”的顺序漏洞（审核 F4）。"""
        self._world = world
        self._world_trusted = bool(world_trusted and world is not None)
        self._own = self._region(own)
        self._others = tuple(r for r in (self._region(item) for item in others or ()) if r)
        self._learn = bool(learn)
        self._defer_learn = bool(defer_learn)
        self._pending_learn = None
        self.last_identity = 'unknown'
        if self.joint_identity:
            return self._detect_joint(frame, ts, facing)
        view = self._detect(frame, ts, facing)
        if view.found and self._identity(view.nametag_center, ts) is True:
            self._verified = (view.nametag_center, ts, self._world)
            self.last_identity = 'verified'
        return view

    def _learn_now(self, frame, center, ts, facing):
        """写模板；defer_learn 时只登记候选，等本帧仲裁通过后再写。"""
        if self._defer_learn:
            self._pending_learn = (frame, center, float(ts), facing)
            return True
        return self.body.learn(frame, center, ts, facing)

    def commit_learning(self, allow: bool) -> bool:
        """仲裁通过后才真正写入在线外观模板；不通过则丢弃（失败关闭）。"""
        pending, self._pending_learn = self._pending_learn, None
        if pending is None:
            return False
        if not allow or self.body is None:
            return False
        frame, center, ts, facing = pending
        self.body.learn(frame, center, ts, facing)
        return True

    @staticmethod
    def _region(value):
        """(x, y, r) 屏幕区域；无效或半径非正时丢弃（不硬排除）。"""
        if value is None:
            return None
        try:
            x, y, r = (float(v) for v in value)
        except (TypeError, ValueError, OverflowError):
            return None
        if not all(math.isfinite(v) for v in (x, y, r)) or r <= 0:
            return None
        return (x, y, r)

    def feet_of(self, center):
        """名牌中心 → 脚底屏幕坐标（与定点模块的 own/others 同一语义）。"""
        try:
            dx, dy = self.cfg.get("feet_offset", [0, -9])
            return (float(center[0])+float(dx), float(center[1])+float(dy))
        except (TypeError, ValueError, IndexError):
            return None

    def _other_conflict(self, center) -> str:
        """候选与他人的关系：'' 可直接使用 / 'other' 他人 / 'ambiguous' 与自己区域重叠。

        own/others 是**脚底**屏幕区域（定点模块按脚底估计），而候选来自名牌/帽子/身体
        中心，因此比较前必须统一换算到脚底；不能靠扩大半径掩盖坐标偏移（审核 R6）。
        """
        if not self._others:
            return ''
        feet = self.feet_of(center)
        if feet is None:
            return ''
        hit = next((r for r in self._others if math.dist(feet, r[:2]) <= r[2]), None)
        if hit is None:
            return ''
        if self._own is not None and math.dist(feet, self._own[:2]) <= self._own[2] + hit[2]:
            return 'ambiguous'
        self.diag.setdefault('rejected', []).append('other_player')
        self.diag['projection_conflict'] = True
        return 'other'

    def _others_allow(self, center) -> bool:
        verdict = self._other_conflict(center)
        if verdict == 'other':
            self.last_identity = 'rejected_other'
            return False
        if verdict == 'ambiguous':
            self.diag.setdefault('rejected', []).append('other_overlap')
            self.last_identity = 'ambiguous'
            return False
        return True

    def _detect_joint(self, frame, ts, facing):
        """Acquire with a full nameplate plus the selected hat; occlusion never establishes or renews identity."""
        self.diag = {'stages': [], 'votes': {}, 'clusters': 0, 'rejected': [], 'identity': 'unknown'}
        if (not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] != 3
                or not frame.size or self.missing):
            return PlayerView(False, reason='missing labels or invalid frame', ts=ts, facing=facing)
        h, w = frame.shape[:2]
        self._frame_shape = h, w
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        hx, hy = self.cfg.get('roi_half_size', [400, 300])
        tx, ty = self.cfg.get('tracking_roi_half_size', [140, 90])
        near, wide = [], [(max(0, int(w/2-hx)), max(0, int(h/2-hy)),
                           min(w, int(w/2+hx)), min(h, int(h/2+hy))), ]
        # 大范围只做半分辨率粗检：命中点在候选附近做原尺度复核，避免整屏原生尺度扫描。
        wide = [(box, True) for box in wide]
        if self._last_center is not None:
            x, y = self._last_center
            # 跟踪阶段也只做一次粗检：候选点已在原尺度复核，不必再跑整块细扫。
            near = [((max(0, int(x-tx)), max(0, int(y-ty)), min(w, int(x+tx)), min(h, int(y+ty))), True)]
        interval = float(self.cfg.get('wide_search_interval_s', .5))
        if self._last_center is None or ts-self._full_at >= interval:
            self._full_at = ts
            # 全屏只做粗检：命中点由粗检在候选附近做原尺度复核，避免整帧原生尺度扫描（实测 98ms/帧）。
            wide.append(((0, 0, w, h), True))
        pending = self._pending_search if self._search_shape == (h, w) else []
        self._pending_search = []
        self._search_shape = h, w
        self._feature_frame = frame
        started = time.perf_counter()
        budget = float(self.cfg.get('search_budget_ms', 80))
        previous = self._last_center
        view = self._nametag(frame, gray, near, 0, started, facing, ts, w, h) if near else None
        if view is None or not view.found:
            tracked = self._occlusion_track(frame, gray, ts, facing)
            if tracked is not None:
                return tracked
            view = self._search_wide(frame, gray, pending+wide, budget, facing, ts, w, h)
            if not view.found:
                if (previous is not None and self._joint_at is not None
                        and ts-self._joint_at <= float(self.cfg.get('identity_hold_s', .8))):
                    # 保持窗口内丢失姓名/称号：保留跟踪锚点，下一帧仍先查局部再试帽子。
                    self._last_center = previous
                return self._expire_identity(ts, replace(view, identity='unconfirmed'))
        if not self._challenger_allows(view.nametag_center, ts, previous):
            tracked = self._occlusion_track(frame, gray, ts, facing)
            if tracked is not None:
                return tracked
            self._last_center = previous
            return replace(view, found=False, nametag_center=None, feet=None, body_box=None,
                           identity='challenger_pending', reason='unconfirmed_jump')
        motion = self._identity(view.nametag_center, ts)
        self.last_identity = 'motion_consistent' if motion is True else 'labels_confirmed'
        self._joint_at = ts
        self._confirmed = (view.nametag_center, ts, 'joint_labels', self._world)
        self._verified = ((view.nametag_center, ts, self._world) if self._world_trusted else None)
        self.diag['identity'] = self.last_identity
        # Learn only after the joint labels plus selected appearance passed; never from medal-only
        # evidence, and never while identity/position is ambiguous (02A §8).
        if self.body is not None and self.feature.configured and self._learn:
            self._learn_now(frame, view.nametag_center, ts, facing)
        match = self._feature_at(frame, view.nametag_center) if self.feature.configured else None
        return replace(view, identity=self.last_identity, reason='name_and_medal_confirmed',
                       visual_facing=match.facing if match else None)

    def _expire_identity(self, ts, view):
        """身份超过保持窗口后清空确认点，帽子命中不续期。"""
        if self._joint_at is not None and ts-self._joint_at > float(self.cfg.get('identity_hold_s', .8)):
            self._confirmed = self._verified = self._last_center = None
            self._challenger = None
            if self.body is not None:
                self.body.dynamic.clear()
        return view

    def _challenger_allows(self, center, ts, previous):
        """单帧跳到远处的候选不算自己；连续帧一致或小地图运动支持时才替换（design/02 §3.4）。"""
        if previous is None:
            self._challenger = None
            return True
        if math.dist(center, previous) <= float(self.cfg.get('challenger_px', 60)):
            self._challenger = None
            return True
        if self._identity(center, ts) is True:
            self._challenger = None
            return True
        count = 1
        if self._challenger is not None and math.dist(center, self._challenger[0]) <= float(
                self.cfg.get('cluster_px', 6)):
            count = self._challenger[1] + 1
        self._challenger = (center, count)
        self.diag['rejected'].append('challenger_jump')
        return count >= max(1, int(self.cfg.get('challenger_frames', 2)))

    def _occlusion_track(self, frame, gray, ts, facing):
        """已确认身份的短时遮挡跟踪：帽子优先，未配置帽子时退回整身外观。

        帽子只维持身份、不续期；小地图不可信时只接受镜头居中先验内的帽子，
        避免把别人的同款帽子当成自己。
        """
        if self._joint_at is None or not 0 <= ts-self._joint_at <= float(self.cfg.get('identity_hold_s', .8)):
            return None
        if self._confirmed is None:
            return None
        if self.feature.configured:
            center, seen, _, world = self._confirmed
            gate = self._gate(center, world, ts-seen, self.cfg.get('body', {}))
            if gate is None:
                return None
            search, accept = gate
            trusted = self._world_trusted
            h, w = self._frame_shape

            def ok(candidate):
                if accept(candidate) is None or self._identity(candidate, ts) is False:
                    return False
                if not self._others_allow(candidate):
                    return False
                return trusted or self._near_center(candidate, w, h)

            match = self.feature.detect(frame, search, ok)
            if match is None:
                return None
            dx, dy = self.cfg.get('feet_offset', [0, -9])
            feet = (match.center[0]+dx, match.center[1]+dy)
            self._last_center = match.center
            self.last_identity = 'tracked_feature'
            self.diag['identity'] = self.last_identity
            return PlayerView(True, match.center, feet, score=match.score, facing=facing,
                              reason='bounded_feature_tracking', ts=ts, source='feature',
                              visual_facing=match.facing, identity=self.last_identity)
        if self.body is not None:
            body = self._body(frame, gray, ts, facing)
            if body is not None:
                self.diag['identity'] = 'tracked_body'
                return replace(body, identity='tracked_body', reason='bounded_body_tracking')
        return None

    def _feature_at(self, frame, center):
        x,y=center
        return self.feature.detect(frame,(x-6,y-6,x+6,y+6))

    def _search_wide(self, frame, gray, stages, budget, facing, ts, w, h):
        """大范围先提名、再在候选附近用全部部件复核；避免整屏原生尺度扫描。"""
        started = time.perf_counter()
        for index, (box, coarse) in enumerate(stages):
            view = self._nametag(frame, gray, [(box, coarse)], 0, started, facing, ts, w, h,
                                 parts=self.nomination)
            if view.found:
                verified = self._verify(frame, gray, view.nametag_center, facing, ts, w, h)
                if verified is not None:
                    return verified
            if budget > 0 and (time.perf_counter()-started)*1000 >= budget and index+1 < len(stages):
                self._pending_search = stages[index+1:]
                break
        self._last_center = None
        return PlayerView(False, facing=facing, reason='no consistent player evidence', ts=ts)

    def _verify(self, frame, gray, center, facing, ts, w, h):
        """提名点的原尺度复核：全部部件重新投票，位置必须与提名点一致才算命中。"""
        tx, ty = self.cfg.get('tracking_roi_half_size', [140, 90])
        box = (max(0, int(center[0]-tx)), max(0, int(center[1]-ty)),
               min(w, int(center[0]+tx)), min(h, int(center[1]+ty)))
        view = self._nametag(frame, gray, [(box, False)], 0, time.perf_counter(), facing, ts, w, h)
        if not view.found or math.dist(view.nametag_center, center) > float(self.cfg.get('cluster_px', 6)):
            self._last_center = None
            return None
        return view

    def _identity(self, center, ts):
        """名牌候选与小地图运动是否一致：True 一致 / False 矛盾 / None 无法判断（不否决）。

        屏幕位移 = 世界位移 − 镜头位移。镜头在短时间内移动有限（数据集 932 对 <0.2s 相邻帧：
        p99 横 8 / 纵 9px，最大 17px），所以只在短窗口内核验“屏幕位移 − 世界位移”的残差；
        换成别的玩家时残差等于两人屏幕间距，远超余量。窗口过期就放弃核验，不靠旧参照推断。"""
        cfg = self.cfg.get("identity", {})
        if not cfg.get("enabled", True) or not self._world_trusted:
            return None
        ref = self._verified
        if ref is not None and (not 0 <= ts - ref[1] <= float(cfg.get("max_age_s", .3)) or ref[2] is None):
            self._verified = ref = None
        if ref is None:
            # 重新建立参照：小地图可信且名牌在画面中心附近（设计02 §3.4 居中先验）。
            h, w = self._frame_shape
            return None if self.joint_identity else (True if self._near_center(center, w, h) else None)
        then_center, then_ts, then_world = ref
        age = ts - then_ts
        scale = float(self.cfg.get("screen_to_world", 1.0) or 1.0)
        speed = cfg.get("camera_px_s", [120, 250])
        for axis in (0, 1):
            residual = (center[axis] - then_center[axis]) - (self._world[axis] - then_world[axis]) / scale
            if abs(residual) > float(cfg.get("slack_px", 12)) + float(speed[axis]) * age:
                return False
        return True

    def _accept(self, ts):
        """给名牌投票共识用的过滤器：与他人区域冲突或与小地图运动矛盾的簇不参与选择。"""
        def accept(center):
            if not self._others_allow(center):
                return False
            ok = self._identity(center, ts)
            if ok is False:
                self.last_identity = 'rejected'
            return ok is not False
        return accept

    def _detect(self, frame, ts, facing):
        if not self.parts:
            return PlayerView(False, facing=facing, reason="missing templates: " + ", ".join(self.missing), ts=ts)
        if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] != 3 or frame.size == 0:
            return PlayerView(False, facing=facing, reason="invalid BGR frame", ts=ts)
        h, w = frame.shape[:2]
        self._frame_shape = (h, w)
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        if int(gray.max()) == int(gray.min()):
            return PlayerView(False, facing=facing, reason="no consistent player evidence", ts=ts)
        hx, hy = self.cfg.get("roi_half_size", [400, 300])
        roi = (max(0, int(w / 2 - hx)), max(0, int(h / 2 - hy)),
               min(w, int(w / 2 + hx)), min(h, int(h / 2 + hy)))
        boxes = [roi] if roi == (0, 0, w, h) else [roi, (0, 0, w, h)]
        if self._last_center is not None:
            # 仍对当前帧做真实投票；上次位置只缩小首选搜索区域，失败继续正常回退。
            px, py = self._last_center
            tx, ty = self.cfg.get("tracking_roi_half_size", [140, 90])
            local = (max(0, int(px-tx)), max(0, int(py-ty)), min(w, int(px+tx)), min(h, int(py+ty)))
            if local[0] < local[2] and local[1] < local[3]:
                boxes.insert(0, local)
        budget = float(self.cfg.get('search_budget_ms', 0))
        if budget > 0 and self._pending_search and self._search_shape == (h, w):
            # Every new frame checks nearby parts before resuming an older wide search.
            nearby = [(boxes[0], coarse) for coarse in (True, False)] if self._last_center is not None else []
            stages = nearby + [s for s in self._pending_search if s not in nearby]
        else:
            stages = [(box, coarse) for box in boxes for coarse in (True, False)]
        self._pending_search = []
        self._search_shape = (h, w)
        started = time.perf_counter()
        # 顺序：上次位置附近的名牌 → 附近整身外观 → 扩大范围的名牌搜索。
        # 名牌被遮挡时不必先扫完全屏才轮到整身（全屏回退约 100ms）。
        local = [stage for stage in stages if stage[0] == boxes[0]] if self._last_center is not None else []
        wide = [stage for stage in stages if stage not in local]
        view = None
        if local:
            view = self._nametag(frame, gray, local, 0, started, facing, ts, w, h)
            if (view.found and not self._near_center(view.nametag_center, w, h)
                    and self._identity(view.nametag_center, ts) is not True):
                # 小地图已证实是自己（例如地图边缘镜头不居中）就不必回中心找。
                # 镜头跟随自己：跟踪到的名牌离画面中心太远，可能是跟丢后锁到了别的玩家，
                # 先在中心区域重新找；中心找不到才沿用跟踪结果（地图边缘镜头不再居中时）。
                view = self._prefer_center(view, frame, gray, boxes[1], facing, ts, w, h)
            if not view.found:
                body = self._body(frame, gray, ts, facing)
                if body is not None:
                    if (self._near_center(body.nametag_center, w, h)
                            or self._identity(body.nametag_center, ts) is True):
                        return body
                    central = self._central(frame, gray, boxes[1], facing, ts, w, h)
                    return central if central is not None else body
        if view is None or not view.found:
            view = self._nametag(frame, gray, wide, budget, started, facing, ts, w, h) if wide else view
        if view.found:
            self._confirmed = (view.nametag_center, ts, "nametag", self._world)
            if self.body is not None and self._learn:
                self._learn_now(frame, view.nametag_center, ts, facing)
            return view
        if not local:
            body = self._body(frame, gray, ts, facing)
            if body is not None:
                return body
        return view

    def _near_center(self, center, w, h):
        """自身名牌通常在画面中心附近（design/02 §3：自身角色绝大多数时间处于镜头居中视野附近）。"""
        hx, hy = self.cfg.get("center_track_px", [160, 180])
        dy = float(self.cfg.get("center_track_dy", 60))
        return abs(center[0] - w / 2) <= hx and abs(center[1] - (h / 2 + dy)) <= hy

    def _central(self, frame, gray, roi, facing, ts, w, h):
        last = self._last_center
        view = self._nametag(frame, gray, [(roi, True), (roi, False)], 0, time.perf_counter(), facing, ts, w, h)
        if view.found:
            return view
        self._last_center = last
        return None

    def _prefer_center(self, tracked, frame, gray, roi, facing, ts, w, h):
        central = self._central(frame, gray, roi, facing, ts, w, h)
        if central is None:
            return tracked
        if math.dist(central.nametag_center, tracked.nametag_center) > float(self.cfg.get("cluster_px", 6)):
            self._confirmed = None      # 整身外观/位置先验来自被误锁的目标，不再沿用
        return central

    def _body(self, frame, gray, ts, facing):
        """名牌/勋章投票失败：在上次确认位置附近用整身外观重新定位。"""
        if self.body is None or not self.body.ready or self._confirmed is None:
            return None
        cfg = self.cfg.get("body", {})
        center, seen, _, world_then = self._confirmed
        age = ts - seen
        if not 0 <= age <= float(cfg.get("relock_s", 8.0)):
            return None
        self.body.forget(ts)
        gate = self._gate(center, world_then, age, cfg)
        if gate is None:
            return None
        search, accept = gate

        def accepted(candidate):
            # 身体兜底同样要过他人区域约束：命中后立即刷新 _confirmed，事后无法补救（审核 R7）
            score = accept(candidate)
            if score is None:
                return None
            return score if self._others_allow(candidate) else None

        match = self.body.detect(frame, gray, search, accepted,
                                 strict=age > float(cfg.get("strict_after_s", 2.0)))
        if match is None:
            return None
        self._confirmed = (match.center, ts, "body", self._world)
        self._last_center = match.center
        self._pending_search = []
        feet = self.feet_of(match.center)
        bw, bh = self.cfg.get("body_size", [45, 55])
        return PlayerView(True, match.center, feet, (feet[0] - bw / 2, feet[1] - bh, bw, bh),
                          match.score, match.votes, facing, "nametag occluded; body appearance", ts,
                          "body", match.facing)

    def _gate(self, center, world_then, age, cfg):
        """名牌中心可能出现的范围 + 候选打分。

        有小地图定位时（world_then 与本帧 self._world 都有效）：镜头跟随自己，自己在屏幕上的位移
        落在「0 ~ 世界位移」之间（镜头追上前屏幕位移小于世界位移），再加镜头滞后余量
        slack_px + slack_px_s·age。外观相近的其他玩家与自己的运动无关，基本不会恰好满足。
        无定位时退回按最大移速估计的对称范围（只能防远处的玩家）。"""
        px, py = center
        world = self._world
        if world_then is not None and world is not None:
            scale = float(self.cfg.get("screen_to_world", 1.0) or 1.0)
            moved = ((world[0] - world_then[0]) * scale, (world[1] - world_then[1]) * scale)
            slack = float(cfg.get("slack_px", 8)) + float(cfg.get("slack_px_s", 40)) * age
            (lx, hx), (ly, hy) = ((min(0.0, m) - slack, max(0.0, m) + slack) for m in moved)

            def accept(c):
                ox, oy = c[0] - px, c[1] - py
                if not (lx <= ox <= hx and ly <= oy <= hy):
                    return None
                # 镜头已追上时屏幕位移 = 世界位移；越接近越可信
                return math.hypot(ox - moved[0], oy - moved[1]) / max(slack + math.hypot(*moved), 1)
            return (px + lx, py + ly, px + hx, py + hy), accept
        if cfg.get("require_pose", False):
            return None
        base = float(cfg.get("gate_px", 8))
        limit = float(cfg.get("max_gate_px", 160))
        rx = min(limit, base + float(cfg.get("speed_x_px_s", 200)) * age)
        ry = min(limit, base + float(cfg.get("speed_y_px_s", 700)) * age)
        def accept(c):
            if abs(c[0] - px) > rx or abs(c[1] - py) > ry:
                return None
            return math.dist(c, center) / max(rx, ry, 1)
        return (px - rx, py - ry, px + rx, py + ry), accept

    def _nametag(self, frame, gray, stages, budget, started, facing, ts, w, h, parts=None):
        accept = self._accept(ts)
        for index, (box, coarse) in enumerate(stages):
            votes = self._votes(frame, gray, box, coarse=coarse, parts=parts)
            self.diag.setdefault('stages', []).append([list(box), bool(coarse), len(votes)])
            best = self._consensus(votes, (w / 2, h / 2), math.hypot(w, h), accept)
            if best is None:
                # 扩大搜索的粗检/原尺度回退保留，但不在一帧内叠加全部慢路径。
                # 只保存未搜索区域；下一帧重新投票，绝不复用旧图、旧分数或旧几何。
                if budget > 0 and (time.perf_counter()-started)*1000 >= budget and index+1 < len(stages):
                    self._pending_search = stages[index+1:]
                    return PlayerView(False, facing=facing, reason='player search deferred', ts=ts)
                continue
            center, score, count = best
            self._last_center = center
            dx, dy = self.cfg.get("feet_offset", [0, -9])
            feet = (center[0] + dx, center[1] + dy)
            bw, bh = self.cfg.get("body_size", [45, 55])
            body = (feet[0] - bw / 2, feet[1] - bh, bw, bh)
            return PlayerView(True, center, feet, body, score, count, facing, "", ts, "nametag")
        self._last_center = None
        return PlayerView(False, facing=facing, reason="no consistent player evidence", ts=ts)

    def _threshold(self, part):
        """整牌最严，三分区次之，上/下重叠小块与边缘小块最宽松：小块更容易被特效或绳梯遮住。"""
        if part.full:
            return float(self.cfg.get("min_score", 0.72))
        if ".third" in part.name or part.name.endswith(("edge_left", "edge_right")):
            return float(self.cfg.get("part_score", 0.75))
        return float(self.cfg.get("row_score", 0.65))

    def _votes(self, frame, gray, box, coarse=False, parts=None):
        x0, y0, x1, y1 = box
        search = gray[y0:y1, x0:x1]
        small = cv2.resize(search, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA) if coarse else None
        votes = []
        radius = max(1, int(math.ceil(float(self.cfg.get("cluster_px", 6)))))
        limit = max(1, int(self.cfg.get("max_candidates", 3)))
        for part in (self.parts if parts is None else parts):
            ph, pw = part.gray.shape
            if search.shape[0] < ph or search.shape[1] < pw:
                continue
            method = cv2.TM_CCOEFF_NORMED if np.std(part.gray) > 0 else cv2.TM_SQDIFF_NORMED
            template = part.coarse if coarse else part.gray
            source = small if coarse else search
            if source.shape[0] < template.shape[0] or source.shape[1] < template.shape[1]:
                continue
            response = cv2.matchTemplate(source, template, method)
            if method == cv2.TM_SQDIFF_NORMED:
                response = 1 - response
            response = np.nan_to_num(response, copy=False, nan=-1, posinf=-1, neginf=-1)
            threshold = self._threshold(part)
            locations = []
            for _ in range(limit):
                _, score, _, location = cv2.minMaxLoc(response)
                # 粗检只提候选，最终分数始终在原尺度计算。
                if score < (threshold * self.cfg.get("part_score", 0.75) if coarse else threshold):
                    break
                px, py = location
                suppression = max(1, radius // 2) if coarse else radius
                response[max(0, py - suppression):py + suppression + 1,
                         max(0, px - suppression):px + suppression + 1] = -1
                if coarse:
                    rx, ry = max(0, px * 2 - radius), max(0, py * 2 - radius)
                    crop = search[ry:min(search.shape[0], py * 2 + ph + radius + 1),
                                  rx:min(search.shape[1], px * 2 + pw + radius + 1)]
                    if crop.shape[0] < ph or crop.shape[1] < pw:
                        continue
                    fine = cv2.matchTemplate(crop, part.gray, method)
                    if method == cv2.TM_SQDIFF_NORMED:
                        fine = 1 - fine
                    _, score, _, fine_location = cv2.minMaxLoc(fine)
                    if not math.isfinite(score) or score < threshold:
                        continue
                    px, py = rx + fine_location[0], ry + fine_location[1]
                if any(math.dist((px, py), previous) <= radius for previous in locations):
                    continue
                locations.append((px, py))
                x, y = px + x0, py + y0
                patch = frame[y:y + ph, x:x + pw]
                color = self._color_match(part, patch)
                # 灰度形状相同的异色姓名牌不能仅靠中心先验胜出；称号是公开的，
                # 底色本来就有渐变/阴影，只用较低的颜色下限排除完全不同的候选。
                floor = (float(self.cfg.get("min_score", 0.72)) if part.name.startswith("nametag.")
                         else float(self.cfg.get("medal_color_floor", 0.45)))
                if color >= floor:
                    votes.append(_Vote(part, (x + part.offset[0], y + part.offset[1]), float(score), color))
        return votes

    def _color_match(self, part, patch):
        """整牌逐像素底色指纹（自适应容差）；文字笔画与阴影已在模板掩码中排除。

        设计02 §3.2 建议改为主导色区间。实测真实名牌底色有渐变/抗锯齿，
        主导色自匹配只有 0.47（逐像素 1.00），会把真实名牌判成异色，故保留逐像素比较。
        """
        if not np.any(part.background):
            return 1.0
        actual = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV).astype(np.float32)
        diff = np.abs(actual - part.hsv)
        hue = np.minimum(diff[:, :, 0], 180. - diff[:, :, 0])
        good = ((hue <= float(self.cfg.get("color_hue_tolerance", 18))) &
                (diff[:, :, 1] <= float(self.cfg.get("color_sat_tolerance", 75))) &
                (diff[:, :, 2] <= float(self.cfg.get("color_value_tolerance", 75))))
        return float(np.mean(good[part.background]))

    def _consensus(self, votes, screen_center, diagonal, accept=None):
        best, best_rank = None, -math.inf
        ranked = []
        radius = float(self.cfg.get("cluster_px", 6))
        minimum = max(1, int(self.cfg.get("min_votes", 2)))
        for seed in votes:
            cluster = [seed]
            names = {seed.part.name}
            # 限制整个簇的直径，防止不同玩家的投票经链式连接拼成假共识。
            for vote in sorted(votes, key=lambda v: v.score, reverse=True):
                if vote.part.name in names:
                    continue
                if all(math.dist(vote.center, member.center) <= radius for member in cluster):
                    cluster.append(vote)
                    names.add(vote.part.name)
            # 竖条已由上/下两块覆盖时，不把同一条纹再计为第三份独立证据。
            redundant = {f"nametag.third{i}" for i in range(3)
                         if f"nametag.row0_{i}" in names and f"nametag.row1_{i}" in names}
            cluster = [vote for vote in cluster if vote.part.name not in redundant]
            if len(cluster) < minimum:
                continue
            self.diag['clusters'] = self.diag.get('clusters', 0) + 1
            if self.joint_identity:
                name_votes = [v for v in cluster if v.part.name.startswith('nametag.')]
                # 整牌（姓名文字 + 底色）是身份硬证据：只有重叠小块时不足以建立身份。
                if not any(v.part.full for v in name_votes):
                    self.diag.setdefault('rejected', []).append('no_full_nameplate')
                    continue
            weights = np.array([v.score for v in cluster])
            center = tuple(float(c) for c in np.average([v.center for v in cluster], axis=0, weights=weights))
            score = float(np.mean(weights))
            color = float(np.mean([v.color for v in cluster]))
            evidence = 0.
            if self.joint_identity:
                # 帽子与称号只加成、不否决：法师自己的技能光效会整块盖住帽子和称号。
                medal = any(v.part.name.startswith('medal.') for v in cluster)
                hat = bool(self.feature.configured
                           and self._feature_at(self._feature_frame, center) is not None)
                evidence = .04*hat + .02*medal
                self.diag.setdefault('evidence', []).append(
                    'name+hat' if hat else 'name+medal' if medal else 'name_only')
            rank = (score + len(cluster) / len(self.parts) * float(self.cfg.get("part_score", 0.75))
                    - float(self.cfg.get("color_weight", 0.10)) * (1 - color)
                    - float(self.cfg.get("center_weight", 0.08)) * math.dist(center, screen_center) / diagonal
                    + evidence)
            if rank > best_rank and (accept is None or accept(center)):
                best, best_rank = (center, score, len(cluster)), rank
            if self.joint_identity and (accept is None or accept(center)):
                ranked.append((rank, center))
        if self.joint_identity and best is not None:
            if any(math.dist(center,best[0]) > 12 and best_rank-rank < .05 for rank,center in ranked):
                return None
        return best
