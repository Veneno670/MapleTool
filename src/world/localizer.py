"""帧 → 世界位姿：小地图 canvas 坐标 → 世界坐标 → 水平 Kalman → 平台 / 梯绳吸附。"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from src.minimap.tracker import MinimapParams, MinimapResult
from src.player.standalone.minimap import StandaloneMinimap
from src.player.standalone.others import StandaloneOthers
from src.topology.model import TopologyGraph
from src.world.filter import InputAwareHorizontalKalman, KalmanParams

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class MapGeometry:
    center_x: float
    center_y: float
    width: float
    height: float
    canvas_w: int
    canvas_h: int

    @classmethod
    def from_map_json(cls, doc: dict) -> MapGeometry:
        mm = doc["miniMap"]
        cw, ch = mm["canvas_size"]
        return cls(mm["centerX"], mm["centerY"], mm["width"], mm["height"], cw, ch)

    @property
    def step(self) -> tuple[float, float]:
        return (self.width / self.canvas_w, self.height / self.canvas_h)

    def dot_feet_offset(self, icon_height_px: int) -> float:
        """客户端 UIMiniMap.prefab 的 Pool/Icon/IconImage pivot=(0.5, 0)：图标底边对准角色脚底。
        图标占像素行 [b-h, b)，下标均值经 canvas_to_world 的半像素修正后为 b-h/2，故脚底比黄点低 h/2 格。"""
        return icon_height_px / 2 * self.step[1]

    def canvas_to_world(self, cx: float, cy: float) -> tuple[float, float]:
        """cx/cy 是像素下标的均值；像素 i 覆盖 [i, i+1)，中心在 i+0.5（F21：否则 x 系统性偏小 ≈8）。"""
        sx, sy = self.step
        return ((cx + 0.5) * sx - self.center_x, (cy + 0.5) * sy - self.center_y)


@dataclass(frozen=True)
class Pose:
    ok: bool
    reason: str
    t: float
    raw_x: float | None = None       # 黄点中心的原始世界坐标
    raw_y: float | None = None
    x: float | None = None           # Kalman 后的连续 X
    feet_y: float | None = None      # 脚底（站立在平台上时为平台表面）
    platform_id: int | None = None
    rope_id: int | None = None
    minimap: MinimapResult | None = None
    others: tuple = ()               # 同帧其他玩家/队友点位（src.player.OtherDot）
    step: tuple[float, float] | None = None   # 小地图单像素对应的世界尺寸（量化步长）

    def brief(self) -> dict:
        m = self.minimap
        return {
            "ok": self.ok, "reason": self.reason,
            "raw": None if self.raw_x is None else [round(self.raw_x, 1), round(self.raw_y, 1)],
            "x": None if self.x is None else round(self.x, 1),
            "feet_y": None if self.feet_y is None else round(self.feet_y, 1),
            "platform": self.platform_id, "rope": self.rope_id,
            "step": None if self.step is None else [round(self.step[0], 3), round(self.step[1], 3)],
            "others": [dot.brief() for dot in self.others],
            "minimap": None if m is None else {
                "inner_box": m.inner_box, "offset": m.offset, "score": round(m.match_score, 3),
                "held": m.offset_from_hold, "dot": m.dot_local, "area": m.dot_area,
                "other_yellow": len(m.candidates), "shape": round(m.dot_shape, 3),
                "confidence": m.confidence, "ambiguous": m.ambiguous},
        }


class Localizer:
    def __init__(self, map_dir: Path, graph: TopologyGraph, cfg: dict):
        doc = json.loads((Path(map_dir) / "map.json").read_text(encoding="utf-8"))
        self.geo = MapGeometry.from_map_json(doc)
        self.graph = graph
        lcfg = cfg["localization"]
        self.tracker = StandaloneMinimap(Path(map_dir) / "minimap.png",
                                         MinimapParams.from_cfg(cfg["minimap"]))
        # 0 = 客户端规则；非 0 为显式覆盖
        self.dot_feet_offset = (float(lcfg.get("dot_feet_offset") or 0.)
                                or self.geo.dot_feet_offset(6))
        self.platform_tolerance = float(lcfg["platform_tolerance"])
        self.rope_tolerance = float(lcfg["rope_tolerance"])
        self.sticky_tolerance = float(lcfg["sticky_tolerance"])
        self.end_slack = float(lcfg["end_slack"])
        # 端点外侧被向上的墙挡住时，人物在该高度不可能越过端点，读到端点外只能是量化/滤波误差：
        # 10-31 贴着 P20 左端的墙站立，x 读成 200（端点 220），被判为空中，导航反复「无法确定当前平台」。
        wall_slack = float(lcfg.get("wall_end_slack", self.end_slack))
        self._slack = {}
        for p in graph.platforms.values():
            for side, end in (('min', p.x_min), ('max', p.x_max)):
                sy = p.surface_y_at(end)
                blocked = sy is not None and any(
                    abs(w.x1 - end) <= 2 and abs(w.x2 - end) <= 2
                    and min(w.y1, w.y2) <= sy - 20 and max(w.y1, w.y2) >= sy - 2
                    for w in getattr(graph, 'walls', ()))
                self._slack[(p.id, side)] = max(self.end_slack, wall_slack) if blocked else self.end_slack
        # 红/橙点位检测运行在这里：只读像素，不影响黄点、Kalman 与平台吸附。
        self.others = StandaloneOthers(self.tracker, self.geo, self.dot_feet_offset,
                                       cfg['minimap'].get('others', {}),
                                       float(cfg['minimap']['overlay_diff']))
        self._last_platform = None
        self.kalman = InputAwareHorizontalKalman(
            KalmanParams.from_cfg(cfg["kalman"], cfg["physics"], doc),
            self.geo.step[0])
        self._lock = threading.Lock()
        self.latest: Pose | None = None

    def on_key(self, key: str, down: bool, t: float, active: set[str] | None = None) -> None:
        """InputDriver 监听回调：左右键决定 Kalman 控制方向。"""
        if key not in ("left", "right"):
            return
        held = set(active or ())
        direction = (1 if "right" in held else 0) - (1 if "left" in held else 0)
        with self._lock:
            self.kalman.set_direction(direction, t)

    def _locate_near_end(self, x: float, feet: float):
        """F37：站在平台端点（尤其端点接墙、下方是低一级平台）时，横向量化误差（±8）会把 x 读到端点外，
        正下方又没有容差内的平台 → 判为空中，导航「无法确定当前平台」。允许 x 越过端点 end_slack。"""
        best, best_d = None, self.platform_tolerance
        for p in self.graph.platforms.values():
            sy = self._end_surface(p, x)
            if sy is not None and abs(sy - feet) <= best_d:
                best, best_d = p, abs(sy - feet)
        return best

    def _end_surface(self, p, x: float):
        """x 越过端点但在该端点的容差内（接墙端点更宽）时，返回端点处平台表面高度。"""
        if p.x_min - self._slack.get((p.id, 'min'), self.end_slack) <= x < p.x_min:
            return p.surface_y_at(p.x_min)
        if p.x_max < x <= p.x_max + self._slack.get((p.id, 'max'), self.end_slack):
            return p.surface_y_at(p.x_max)
        return None

    def _near_rope(self, raw_x: float, feet: float):
        near = [r for r in self.graph.ropes
                if abs(r.x - raw_x) <= self.rope_tolerance and r.y1 - 20 <= feet <= r.y2 + 20]
        return min(near, key=lambda r: abs(r.x - raw_x)) if near else None

    def _sticky(self, last, x: float, raw_x: float, feet: float):
        """粘滞：上一帧所在平台在容差内则保持（斜坡上纵向量化抖动，F13）。

        脚底比表面高出超过 platform_tolerance、又正对一条绳时不保持：10-31 基线两次挂在梯子 3 底部
        （脚底比 P21 高约 30px，在粘滞容差 32 以内）被当成站在 P21，导航按方向键走路卡死。"""
        sy = last.surface_y_at(x)
        if sy is None:
            sy = self._end_surface(last, x)   # 贴墙端点外的读数也能保持在原平台
        if sy is None or abs(sy - feet) > self.sticky_tolerance:
            return None
        if sy - feet > self.platform_tolerance and self._near_rope(raw_x, feet) is not None:
            return None
        return last

    def update(self, frame: np.ndarray, t: float) -> Pose:
        mres = self.tracker.update(frame, t)
        if not mres.ok:
            self.others.reset()
            pose = Pose(False, mres.reason, t, minimap=mres)
        else:
            raw_x, raw_y = self.geo.canvas_to_world(*mres.dot_canvas)
            with self._lock:
                x = self.kalman.correct(raw_x, t)
            feet = raw_y + self.dot_feet_offset
            platform = self.graph.locate(x, feet, self.platform_tolerance)
            if platform is None:
                platform = self._locate_near_end(x, feet)
            if platform is None and self._last_platform is not None:
                platform = self._sticky(self._last_platform, x, raw_x, feet)
            self._last_platform = platform
            rope = None
            if platform is not None:
                feet = platform.surface_y_at(min(max(x, platform.x_min), platform.x_max))
            else:
                # 横向容差必须大于小地图量化步长（≈16 世界 px），否则抓不住绳（F10）
                rope = self._near_rope(raw_x, feet)
                if rope is not None:
                    x = float(rope.x)
                    with self._lock:
                        self.kalman.x, self.kalman.v = x, 0.0
            pose = Pose(True, "", t, raw_x, raw_y, x, feet,
                        platform.id if platform else None, rope.id if rope else None, mres,
                        self._others(frame, mres, t), self.geo.step)
        self.latest = pose
        return pose

    def _others(self, frame: np.ndarray, mres: MinimapResult, t: float) -> tuple:
        """本帧其他玩家/队友点位；黄点失败时没有可用排他证据，返回空元组。"""
        if not mres.ok:
            self.others.reset()
            return ()
        try:
            return self.others.update(frame, mres, t)
        except (ValueError, cv2.error):
            log.exception('小地图点位检测失败，本帧没有排他证据')
            return ()
