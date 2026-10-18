"""帧 → 世界位姿：小地图 canvas 坐标 → 世界坐标 → 水平 Kalman → 平台 / 梯绳吸附。"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from src.minimap.tracker import MinimapParams, MinimapResult, MinimapTracker
from src.topology.model import TopologyGraph
from src.world.filter import InputAwareHorizontalKalman, KalmanParams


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

    def canvas_to_world(self, cx: float, cy: float) -> tuple[float, float]:
        """cx/cy 是像素下标的均值；像素 i 覆盖 [i, i+1)，中心在 i+0.5（F21：否则 x 系统性偏小 ≈8）。"""
        sx, sy = self.step
        return ((cx + 0.5) * sx - self.center_x, (cy + 0.5) * sy - self.center_y)


@dataclass(frozen=True)
class WorldActor:
    """小地图红/橙点位解算后的世界坐标（脚底语义，不进入自身 Kalman 或平台粘滞）。"""

    kind: str                       # other=其他玩家；party=队友
    world: tuple[float, float]      # 点位中心世界坐标 + dot_feet_offset（脚底）
    canvas: tuple[float, float]     # 完整 canvas 坐标
    confidence: float = 0.0
    ambiguous: bool = False
    error_world: tuple[float, float] = (0.0, 0.0)   # 量化/脚底语义误差半宽（世界像素）

    def brief(self) -> dict:
        return {'kind': self.kind,
                'world': [round(self.world[0], 2), round(self.world[1], 2)],
                'canvas': [round(self.canvas[0], 2), round(self.canvas[1], 2)],
                'confidence': round(float(self.confidence), 3), 'ambiguous': bool(self.ambiguous),
                'error_world': [round(float(self.error_world[0]), 2),
                                round(float(self.error_world[1]), 2)]}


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
    actors: tuple = ()               # 同帧其他玩家/队友点位（WorldActor）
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
            "actors": [actor.brief() for actor in self.actors],
            "minimap": None if m is None else {
                "inner_box": m.inner_box, "offset": m.offset, "score": round(m.match_score, 3),
                "held": m.offset_from_hold, "dot": m.dot_local, "area": m.dot_area,
                "other_yellow": len(m.candidates), "shape": round(m.dot_shape, 3),
                "confidence": m.confidence, "ambiguous": m.ambiguous,
                "actors": len(getattr(m, 'actors', ()))},
        }


class Localizer:
    def __init__(self, map_dir: Path, graph: TopologyGraph, cfg: dict):
        doc = json.loads((Path(map_dir) / "map.json").read_text(encoding="utf-8"))
        self.geo = MapGeometry.from_map_json(doc)
        self.graph = graph
        lcfg = cfg["localization"]
        self.tracker = MinimapTracker(Path(map_dir) / "minimap.png",
                                      MinimapParams.from_cfg(cfg["minimap"]))
        self.dot_feet_offset = float(lcfg["dot_feet_offset"])
        self.platform_tolerance = float(lcfg["platform_tolerance"])
        self.rope_tolerance = float(lcfg["rope_tolerance"])
        self.sticky_tolerance = float(lcfg["sticky_tolerance"])
        self.end_slack = float(lcfg["end_slack"])
        self._last_platform = None
        self.kalman = InputAwareHorizontalKalman(
            KalmanParams.from_cfg(cfg["kalman"], float(cfg["physics"]["walk_speed"])),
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
            if p.x_min - self.end_slack <= x < p.x_min:
                sy = p.surface_y_at(p.x_min)
            elif p.x_max < x <= p.x_max + self.end_slack:
                sy = p.surface_y_at(p.x_max)
            else:
                continue
            if sy is not None and abs(sy - feet) <= best_d:
                best, best_d = p, abs(sy - feet)
        return best

    def update(self, frame: np.ndarray, t: float) -> Pose:
        mres = self.tracker.update(frame, t)
        if not mres.ok:
            pose = Pose(False, mres.reason, t, minimap=mres)
        else:
            raw_x, raw_y = self.geo.canvas_to_world(*mres.dot_canvas)
            with self._lock:
                x = self.kalman.correct(raw_x, t)
            feet = raw_y + self.dot_feet_offset
            platform = self.graph.locate(x, feet, self.platform_tolerance)
            if platform is None:
                platform = self._locate_near_end(x, feet)
            last = self._last_platform
            if platform is None and last is not None:
                # 粘滞：上一帧所在平台在容差内则保持（斜坡上纵向量化抖动，F13）
                sy = last.surface_y_at(x)
                if sy is not None and abs(sy - feet) <= self.sticky_tolerance:
                    platform = last
            self._last_platform = platform
            rope = None
            if platform is not None:
                feet = platform.surface_y_at(min(max(x, platform.x_min), platform.x_max))
            else:
                # 横向容差必须大于小地图量化步长（≈16 世界 px），否则抓不住绳（F10）
                near = [r for r in self.graph.ropes
                        if abs(r.x - raw_x) <= self.rope_tolerance
                        and r.y1 - 20 <= feet <= r.y2 + 20]
                if near:
                    rope = min(near, key=lambda r: abs(r.x - raw_x))
                    x = float(rope.x)
                    with self._lock:
                        self.kalman.x, self.kalman.v = x, 0.0
            pose = Pose(True, "", t, raw_x, raw_y, x, feet,
                        platform.id if platform else None, rope.id if rope else None, mres,
                        self._world_actors(mres), self.geo.step)
        self.latest = pose
        return pose

    def _world_actors(self, mres) -> tuple:
        """红/橙点位 → 世界坐标（点位到脚底沿用 dot_feet_offset）；不进入 Kalman 或平台粘滞。"""
        actors = []
        step = self.geo.step
        for actor in getattr(mres, 'actors', ()) or ():
            try:
                wx, wy = self.geo.canvas_to_world(*actor.canvas)
            except (TypeError, ValueError):
                continue
            actors.append(WorldActor(actor.kind, (wx, wy + self.dot_feet_offset), actor.canvas,
                                     actor.confidence, actor.ambiguous, (step[0]/2., step[1]/2.)))
        return tuple(actors)
