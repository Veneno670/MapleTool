"""拓扑缓存：data/maps/<id>/topology.json。签名 = map.json + 构图代码 + physics/topology 配置，任一变化即重建。"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict
from pathlib import Path

from src.topology.builder import BuildParams, Physics, build_graph, load_map
from src.topology.model import Edge, Foothold, LadderRope, Platform, TopologyGraph

CACHE_VERSION = 2


def signature(map_json: Path, phys: Physics, params: BuildParams) -> str:
    h = hashlib.sha256()
    h.update(Path(map_json).read_bytes())
    for module in ("builder.py", "model.py"):  # 构图代码变化也要重建
        h.update((Path(__file__).parent / module).read_bytes())
    h.update(json.dumps([CACHE_VERSION, asdict(phys), asdict(params)], sort_keys=True).encode())
    return h.hexdigest()


def to_dict(g: TopologyGraph) -> dict:
    return {
        "map_id": g.map_id,
        "platforms": [{"id": p.id, "layer": p.layer, "segments": [asdict(s) for s in p.segments]}
                      for p in g.platforms.values()],
        "ropes": [asdict(r) for r in g.ropes],
        "walls": [asdict(w) for w in g.walls],
        "edges": [asdict(e) for e in g.edges],
    }


def from_dict(d: dict) -> TopologyGraph:
    return TopologyGraph(
        map_id=d["map_id"],
        platforms={p["id"]: Platform(p["id"], [Foothold(**s) for s in p["segments"]], p["layer"])
                   for p in d["platforms"]},
        ropes=[LadderRope(**r) for r in d["ropes"]],
        walls=[Foothold(**w) for w in d["walls"]],
        edges=[Edge(**{**e, "takeoff": tuple(e["takeoff"]), "landing": tuple(e["landing"])})
               for e in d["edges"]],
    )


def load_or_build(map_dir: Path, phys: Physics, params: BuildParams) -> TopologyGraph:
    map_json = Path(map_dir) / "map.json"
    cache = Path(map_dir) / "topology.json"
    sig = signature(map_json, phys, params)
    if cache.is_file():
        try:
            payload = json.loads(cache.read_text(encoding="utf-8"))
            if payload.get("signature") == sig:
                return from_dict(payload["graph"])
        except (ValueError, KeyError, TypeError):
            pass
    graph = build_graph(load_map(map_json), phys, params)
    tmp = cache.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": CACHE_VERSION, "signature": sig, "graph": to_dict(graph)},
                              ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, cache)
    return graph
