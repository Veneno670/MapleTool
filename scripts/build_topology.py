"""构建（或读取缓存）地图拓扑并输出核对图与报告。

python scripts/build_topology.py 103010000 [--path 50:-1000:1]   # 可选：演示从 P50@x=-1000 到 P1 的路径
"""

from __future__ import annotations

import argparse
import collections
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.common.config import load_config  # noqa: E402
from src.topology.builder import BuildParams, Physics, load_map  # noqa: E402
from src.topology.cache import load_or_build  # noqa: E402
from src.topology.planner import find_path  # noqa: E402
from src.topology.render import render  # noqa: E402


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("map_id")
    ap.add_argument("--path", help="起点平台:起点x:终点平台")
    ap.add_argument("--scale", type=float, default=0.4)
    args = ap.parse_args(argv)

    cfg = load_config()
    phys = Physics.from_cfg(cfg["physics"])
    d = ROOT / "data" / "maps" / args.map_id.zfill(9)
    g = load_or_build(d, phys, BuildParams.from_cfg(cfg["topology"]))
    doc = load_map(d / "map.json")
    outs = collections.Counter(e.source for e in g.edges)
    ins = collections.Counter(e.target for e in g.edges)
    print(f"平台 {len(g.platforms)}，动作边 {len(g.edges)}："
          f"{dict(collections.Counter(e.action for e in g.edges))}")
    print("无出边（死角）平台:", [p for p in g.platforms if outs[p] == 0])
    print("无入边（到不了）平台:", [p for p in g.platforms if ins[p] == 0])
    used = {e.rope_id for e in g.edges if e.rope_id}
    print("未接入的梯绳:", [r.id for r in g.ropes if r.id not in used])

    if "scene" in doc:
        wb = doc["scene"]["world_bounds"]
        scene = d / doc["scene"]["file"]
        render(g, scene, wb, d / "topology_platforms.png", actions=set(), scale=args.scale)
        render(g, scene, wb, d / "topology_vertical.png",
               actions={"down_jump", "walk_off", "climb_up", "climb_down"}, scale=args.scale)
        render(g, scene, wb, d / "topology_jumps.png", actions={"jump"}, scale=args.scale)
    if args.path:
        s, x, t = args.path.split(":")
        plan = find_path(g, int(s), float(x), int(t), phys.walk_speed)
        if plan is None:
            print("无路径")
        else:
            print(f"路径 P{s}@{x} → P{t}：预计 {plan.total_time:.1f}s，绳梯 {plan.rope_count} 次")
            for st in plan.steps:
                e = st.edge
                print(f"  走到 x={st.walk_to_x:.0f} → {e.action}/{e.direction} "
                      f"P{e.source}→P{e.target}  {st.est_time:.2f}s {e.note}")
            if "scene" in doc:
                render(g, d / doc["scene"]["file"], doc["scene"]["world_bounds"],
                       d / "topology_path.png", scale=args.scale, highlight_path=plan.steps)
    return 0


if __name__ == "__main__":
    sys.exit(main())
