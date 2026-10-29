"""离线回放实验录制，逐帧输出定位结果（用于验证 M2，不需要游戏）。

python scripts/diagnostics/replay_localization.py .runtime/experiments/<dir> [--every 3]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.common.config import load_config  # noqa: E402
from src.topology.builder import BuildParams, Physics  # noqa: E402
from src.topology.cache import load_or_build  # noqa: E402
from src.world.localizer import Localizer  # noqa: E402


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("exp_dir")
    ap.add_argument("--every", type=int, default=1)
    args = ap.parse_args(argv)
    cfg = load_config()
    map_dir = ROOT / "data" / "maps" / cfg["bot"]["map_id"]
    graph = load_or_build(map_dir, Physics.from_cfg(cfg["physics"]),
                          BuildParams.from_cfg(cfg["topology"]))
    loc = Localizer(map_dir, graph, cfg)
    d = Path(args.exp_dir)
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    t0 = meta["t_start"]
    events = sorted(meta["key_events"], key=lambda e: e["t"])
    active: set[str] = set()
    ei, ok = 0, 0
    for i, f in enumerate(meta["frames"]):
        while ei < len(events) and events[ei]["t"] <= f["t"]:
            e = events[ei]
            (active.add if e["down"] else active.discard)(e["key"])
            loc.on_key(e["key"], e["down"], e["t"], active)
            ei += 1
        img = cv2.imdecode(np.fromfile(str(d / "frames" / f["file"]), np.uint8), cv2.IMREAD_COLOR)
        pose = loc.update(img, f["t"])
        ok += pose.ok
        if i % args.every == 0:
            b = pose.brief()
            mm = b["minimap"] or {}
            print(f"{(f['t'] - t0) * 1000:6.0f}ms keys={','.join(sorted(active)) or '-':10s} "
                  f"ok={b['ok']} raw={b['raw']} x={b['x']} feet={b['feet_y']} "
                  f"P={b['platform']} R={b['rope']} score={mm.get('score')} {b['reason']}")
    print(f"定位成功 {ok}/{len(meta['frames'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
