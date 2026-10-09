"""实验帧 → 每帧原始世界坐标（不经 Kalman），供物理标定分析。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.common.config import load_config  # noqa: E402
from src.minimap.tracker import MinimapParams, MinimapTracker  # noqa: E402
from src.world.localizer import MapGeometry  # noqa: E402


def track(exp_dir: Path, map_id: str | None = None):
    cfg = load_config()
    map_dir = ROOT / "data" / "maps" / (map_id or cfg["bot"]["map_id"])
    geo = MapGeometry.from_map_json(json.loads((map_dir / "map.json").read_text(encoding="utf-8")))
    tr = MinimapTracker(map_dir / "minimap.png", MinimapParams.from_cfg(cfg["minimap"]))
    meta = json.loads((exp_dir / "meta.json").read_text(encoding="utf-8"))
    t0 = meta["t_start"]
    out = []
    for f in meta["frames"]:
        img = cv2.imdecode(np.fromfile(str(exp_dir / "frames" / f["file"]), np.uint8), cv2.IMREAD_COLOR)
        r = tr.update(img, f["t"])
        if r.ok:
            x, y = geo.canvas_to_world(*r.dot_canvas)
            out.append((f["t"] - t0, x, y, r.dot_area))
        else:
            out.append((f["t"] - t0, None, None, 0))
    events = [((e["t"] - t0), e["key"], e["down"]) for e in meta["key_events"]]
    return out, events, geo


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    rows, events, _ = track(Path(sys.argv[1]))
    print("events", [(round(t * 1000), k, "D" if d else "U") for t, k, d in events])
    prev = None
    for t, x, y, a in rows:
        key = (None if x is None else round(x, 1), None if y is None else round(y, 1))
        if key != prev:
            print(f"{t * 1000:7.0f}ms x={key[0]} y={key[1]} area={a}")
            prev = key
