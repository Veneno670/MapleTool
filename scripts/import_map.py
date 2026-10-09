"""从游戏 Bundle 导入一张地图的运行时数据（离线，只读 Bundle）。

python scripts/import_map.py 103010000 [--source <Bundle目录>] [--no-render]

输出 data/maps/<id>/：
  map.json     info / miniMap 元数据 / foothold / ladderRope / portal / life（原始世界坐标）
  minimap.png  miniMap canvas 原图（真实解码尺寸）
  scene.png    无标注原生场景图（用于拓扑可视化底图），scene 的世界边界写入 map.json
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.bundle_parser.map_assets import MapAssets  # noqa: E402
from tools.bundle_parser.maple_bundle import DEFAULT_SOURCE  # noqa: E402


def _num(v):
    return int(v) if float(v).is_integer() else float(v)


def flatten_footholds(fh: dict) -> list[dict]:
    out = []
    for layer, groups in fh.items():
        for group, segs in groups.items():
            for fid, s in segs.items():
                out.append({"id": int(fid), "layer": int(layer), "group": int(group),
                            "x1": _num(s["x1"]), "y1": _num(s["y1"]),
                            "x2": _num(s["x2"]), "y2": _num(s["y2"]),
                            "prev": int(s.get("prev", 0)), "next": int(s.get("next", 0)),
                            **({"forbidFallDown": int(s["forbidFallDown"])}
                               if "forbidFallDown" in s else {})})
    return sorted(out, key=lambda f: f["id"])


def import_map(map_id: str, source: Path, render: bool) -> Path:
    out = ROOT / "data" / "maps" / map_id
    out.mkdir(parents=True, exist_ok=True)
    assets = MapAssets(source)
    data = assets.load_map(map_id)
    mm = data["miniMap"]
    canvas = assets.frame(f"Map/Map/Map{map_id[0]}/{map_id}", "miniMap/canvas")
    canvas.image.save(out / "minimap.png")

    doc = {
        "map_id": map_id,
        "info": data.get("info", {}),
        "miniMap": {"centerX": mm["centerX"], "centerY": mm["centerY"],
                    "width": mm["width"], "height": mm["height"], "mag": mm.get("mag"),
                    "canvas_size": list(canvas.image.size)},
        "footholds": flatten_footholds(data["foothold"]),
        "ladderRopes": [{"id": int(k), **{kk: _num(vv) for kk, vv in v.items()}}
                        for k, v in sorted(data.get("ladderRope", {}).items(), key=lambda i: int(i[0]))],
        "portals": [{"id": int(k), **v} for k, v in
                    sorted(data.get("portal", {}).items(), key=lambda i: int(i[0]))],
        "life": [{"id_in_map": int(k), **v} for k, v in
                 sorted(data.get("life", {}).items(), key=lambda i: int(i[0]))],
    }

    if render:
        tmp = ROOT / ".runtime" / "render_tmp"
        if tmp.exists():
            shutil.rmtree(tmp)
        tmp.mkdir(parents=True)
        subprocess.run([sys.executable, "-m", "tools.bundle_parser.render_map",
                        "--source", str(source), "--output", str(tmp), "--map-id", map_id],
                       cwd=ROOT, check=False)
        reports = list(tmp.rglob("render-report.json"))
        if reports:
            report = json.loads(reports[0].read_text(encoding="utf-8"))
            clean = reports[0].parent / f"{map_id}.clean.png"
            if clean.is_file():
                shutil.copy(clean, out / "scene.png")
                doc["scene"] = {"file": "scene.png", "world_bounds": report["world_bounds"]}
        shutil.rmtree(tmp, ignore_errors=True)

    (out / "map.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser()
    p.add_argument("map_id")
    p.add_argument("--source", default=DEFAULT_SOURCE)
    p.add_argument("--no-render", action="store_true")
    args = p.parse_args(argv)
    out = import_map(args.map_id.zfill(9), Path(args.source), not args.no_render)
    print(f"导入完成: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
