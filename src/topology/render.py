"""把拓扑叠加到地图原生场景图上，供人工核对。"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from src.topology.model import TopologyGraph

EDGE_COLORS = {  # BGR
    "walk_off": (0, 200, 255),
    "down_jump": (255, 120, 0),
    "jump": (60, 220, 60),
    "climb_up": (255, 0, 255),
    "climb_down": (180, 0, 180),
}
PLATFORM_COLOR = (0, 255, 255)
ROPE_COLOR = (255, 255, 255)


def _load(path: Path) -> np.ndarray:
    return cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_COLOR)


def render(graph: TopologyGraph, scene_path: Path, world_bounds, out: Path,
           actions: set[str] | None = None, scale: float = 0.5,
           highlight_path: list | None = None) -> Path:
    left, top = world_bounds[0], world_bounds[1]
    img = _load(scene_path)
    img = cv2.addWeighted(img, 0.55, np.zeros_like(img), 0.45, 0)  # 压暗底图

    def pt(x, y):
        return (int(round((x - left) * scale)), int(round((y - top) * scale)))

    img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    for w in graph.walls:
        cv2.line(img, pt(w.x1, w.y1), pt(w.x2, w.y2), (90, 90, 220), 1, cv2.LINE_AA)
    for r in graph.ropes:
        cv2.line(img, pt(r.x, r.y1), pt(r.x, r.y2), ROPE_COLOR, 2, cv2.LINE_AA)
        cv2.putText(img, f"R{r.id}", pt(r.x + 6, r.y1 + 30), cv2.FONT_HERSHEY_SIMPLEX, 0.4,
                    ROPE_COLOR, 1, cv2.LINE_AA)

    edges = [e for e in graph.edges if actions is None or e.action in actions]
    if highlight_path is not None:
        edges = [s.edge for s in highlight_path]
    for e in edges:
        color = EDGE_COLORS[e.action]
        src_pl, dst_pl = graph.platforms[e.source], graph.platforms[e.target]
        tx = sum(e.takeoff) / 2
        lx = sum(e.landing) / 2
        sy = src_pl.surface_y_at(min(max(tx, src_pl.x_min), src_pl.x_max)) or src_pl.y
        dy = dst_pl.surface_y_at(min(max(lx, dst_pl.x_min), dst_pl.x_max)) or dst_pl.y
        thick = 2 if highlight_path is not None else 1
        if e.takeoff[1] > e.takeoff[0]:  # 起跳区间
            cv2.line(img, pt(e.takeoff[0], sy - 4), pt(e.takeoff[1], sy - 4), color, 2)
        cv2.arrowedLine(img, pt(tx, sy), pt(lx, dy), color, thick, cv2.LINE_AA, tipLength=0.08)

    for p in graph.platforms.values():
        for s in p.segments:
            cv2.line(img, pt(s.x1, s.y1), pt(s.x2, s.y2), PLATFORM_COLOR, 2, cv2.LINE_AA)
        mx = (p.x_min + p.x_max) / 2
        label_pt = pt(mx, (p.surface_y_at(mx) or p.y) + 18)
        cv2.putText(img, f"P{p.id}", label_pt, cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 0), 3,
                    cv2.LINE_AA)
        cv2.putText(img, f"P{p.id}", label_pt, cv2.FONT_HERSHEY_SIMPLEX, 0.45, PLATFORM_COLOR, 1,
                    cv2.LINE_AA)

    y = 18
    for name, color in EDGE_COLORS.items():
        if actions is None or name in actions:
            cv2.putText(img, name, (10, y), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA)
            y += 18
    out.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".png", img)
    buf.tofile(str(out))
    return out
