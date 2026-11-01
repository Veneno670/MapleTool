"""当前地图识别：屏幕小地图画布与 data/maps/*/minimap.png 逐一对齐，取对齐分数最高者。

与定位用同一套画布框检测与 canvas 对齐（卷轴逆解）；只在需要时调用（约 1 次/秒），开销为
每张已导入地图一次 matchTemplate。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np

from src.mapimport.worker import import_in_progress
from src.minimap.tracker import MinimapParams, MinimapTracker, find_canvas_boxes


@dataclass(frozen=True)
class MapMatch:
    map_id: str | None
    score: float = 0.0
    runner_up: float = 0.0           # 第二名地图的分数，用于判断是否明确
    scores: dict | None = None


class MapIdentifier:
    def __init__(self, maps_root: Path, params: MinimapParams):
        self.root = Path(maps_root)
        self.p = params
        self._trackers: dict[str, MinimapTracker] = {}
        self._stamps: dict[str, tuple[int, int]] = {}

    def _refresh(self) -> None:
        """导入新地图或更新 minimap.png 后自动纳入候选。"""
        seen = set()
        for path in sorted(self.root.glob('*/minimap.png')):
            map_id = path.parent.name
            if not (path.parent / 'map.json').is_file() or import_in_progress(path.parent):
                continue
            seen.add(map_id)
            stat = path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
            if self._stamps.get(map_id) != stamp:
                try:
                    self._trackers[map_id] = MinimapTracker(path, self.p)
                    self._stamps[map_id] = stamp
                except (OSError, ValueError, AttributeError, IndexError):
                    self._trackers.pop(map_id, None)
                    self._stamps.pop(map_id, None)
        for map_id in set(self._trackers) - seen:
            self._trackers.pop(map_id)
            self._stamps.pop(map_id, None)

    @property
    def map_ids(self) -> list[str]:
        return sorted(self._trackers)

    def identify(self, frame: np.ndarray) -> MapMatch:
        self._refresh()
        boxes = find_canvas_boxes(frame, self.p)
        scores: dict[str, float] = {}
        for box in boxes:
            x, y, w, h = box
            crop = frame[y:y + h, x:x + w]
            if crop.shape[:2] != (h, w) or w < 8 or h < 8:
                continue
            for map_id, tracker in self._trackers.items():
                _, score, _ = tracker.align(crop)
                if score > scores.get(map_id, -1.0):
                    scores[map_id] = score
        if not scores:
            return MapMatch(None)
        ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
        best, score = ranked[0]
        runner_up = ranked[1][1] if len(ranked) > 1 else 0.0
        return MapMatch(best, score, runner_up, scores)
