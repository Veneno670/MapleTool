"""从游戏 Bundle 导入一张地图的运行时数据（离线，只读 Bundle）。

python scripts/import_map.py 103010000（或 python -m src.mapimport.importer） [--source <Bundle目录>] [--no-render]

输出 data/maps/<id>/：
  map.json     info / miniMap 元数据 / foothold / ladderRope / portal / life（原始世界坐标）
  minimap.png  miniMap canvas 原图（真实解码尺寸）
  scene.png    无标注原生场景图（用于拓扑可视化底图，不含视差背景、底下为马赛克格），scene 的世界边界写入 map.json
另补齐 data/templates/mobs/<怪物ID>/：本图 life 里缺模板的怪物从 Bundle 提取（已有的不覆盖）。
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from src.bundle_parser.map_assets import MapAssets
from src.bundle_parser.maple_bundle import DEFAULT_SOURCE

ROOT = Path(__file__).resolve().parents[2]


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


def _flatten_traps(trap_node: dict) -> list[dict]:
    """提取地图陷阱（如 211042200 底部岩浆 area 与平台蒸汽喷口 steam）。"""
    if not isinstance(trap_node, dict):
        return []
    out = []
    for kind, items in sorted(trap_node.items()):
        if not isinstance(items, dict):
            continue
        for key, val in sorted(items.items(), key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else str(kv[0])):
            if isinstance(val, dict):
                entry = {"kind": str(kind), "id": int(key) if str(key).isdigit() else str(key)}
                for k, v in val.items():
                    entry[k] = _num(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v
                out.append(entry)
    return out


def import_map(map_id: str, source: Path, render: bool, maps_root: Path | None = None) -> Path:
    out = Path(maps_root or ROOT / "data" / "maps") / map_id
    assets = MapAssets(source)
    data = assets.load_map(map_id)
    mm = data["miniMap"]
    try:
        canvas = assets.frame(f"Map/Map/Map{map_id[0]}/{map_id}", "miniMap/canvas")
    except FileNotFoundError as exc:
        raise FileNotFoundError(
            f"地图 {map_id} 的结构数据存在，但本地 Bundle 缺少小地图图集或纹理，无法完成导入。"
            f"请检查游戏资源是否完整及 Bundle 目录是否正确：{source}。详情：{exc}"
        ) from exc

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
        "traps": _flatten_traps(data.get("trap", {})),
    }

    # Validate/decode source data before creating any output directory.
    out.mkdir(parents=True, exist_ok=True)
    canvas.image.save(out / "minimap.png")
    if maps_root is None:
        mob_ids = [str(life["id"]) for life in doc["life"] if life.get("type") == "m" and life.get("id") is not None]
        if mob_ids:
            try:
                from src.bundle_parser.mob_catalog import extract_attacks, extract_levels
                extract_levels(source, ROOT / "data" / "mobs" / "levels.json", mob_ids, assets=assets, merge=True)
                extract_attacks(source, ROOT / "data" / "mobs" / "attacks.json", mob_ids, assets=assets, merge=True)
            except Exception:
                pass
    # Release cyclic UnityPy environments before starting the renderer process.
    assets.close()
    del assets, canvas
    gc.collect()

    if render:
        scene = render_scene(map_id, source, out)
        if scene:
            doc["scene"] = scene

    (out / "map.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def render_scene(map_id: str, source: Path, out: Path) -> dict | None:
    """渲染无标注原生场景图到 out/scene.png，返回写入 map.json 的 scene 字段；失败返回 None。

    视差背景在静态图里摆不准（不同地图偏移各异），只画地砖和物件，底下铺马赛克格。
    """
    tmp = ROOT / ".runtime" / f"render_tmp_{map_id}"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    try:
        subprocess.run([sys.executable, "-m", "src.bundle_parser.render_map",
                        "--source", str(source), "--output", str(tmp), "--map-id", map_id,
                        "--no-backgrounds"],
                       cwd=ROOT, check=False)
        reports = list(tmp.rglob("render-report.json"))
        if not reports:
            return None
        report = json.loads(reports[0].read_text(encoding="utf-8"))
        shutil.copy2(reports[0], out / "render-report.json")
        if report.get("status") != "ok":
            return None
        clean = reports[0].parent / f"{map_id}.clean.png"
        if not clean.is_file():
            return None
        shutil.copy(clean, out / "scene.png")
        return {"file": "scene.png", "world_bounds": report["world_bounds"]}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def has_scene(doc: dict, out: Path) -> bool:
    scene = doc.get("scene")
    return (isinstance(scene, dict) and isinstance(scene.get("file"), str)
            and (out / scene["file"]).is_file())


def map_mob_ids(doc: dict) -> list[str]:
    return sorted({str(life["id"]).zfill(7) for life in doc.get("life", []) if life.get("type") == "m"})


def extract_mob_template(map_id: str, mob_id: str, source: Path, templates_root: Path) -> Path:
    from src.mapimport.mob_templates import build_export
    from src.bundle_parser.extract_mob import extract
    staging = ROOT / ".runtime" / f"mob_tmp_{mob_id}"
    if staging.exists():
        shutil.rmtree(staging)
    try:
        return build_export(extract(Path(source), staging, mob_id, map_id), templates_root)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        gc.collect()


def ensure_mob_templates(map_id: str, doc: dict, source: Path, templates_root: Path | None = None,
                         extract=extract_mob_template) -> dict:
    """本图怪物缺模板（无 meta.json）则从 Bundle 提取；返回 {'added': [...], 'failed': {id: 原因}}。"""
    root = Path(templates_root or ROOT / "data" / "templates" / "mobs")
    added, failed = [], {}
    missing = [m for m in map_mob_ids(doc) if not (root / m / "meta.json").is_file()]
    if missing and not Path(source).exists():
        return {"added": [], "failed": {m: f"找不到游戏 Bundle 目录：{source}" for m in missing}}
    for mob_id in missing:
        try:
            extract(map_id, mob_id, Path(source), root)
            added.append(mob_id)
        except Exception as exc:  # 单只怪物提取失败不影响地图导入
            failed[mob_id] = f"{type(exc).__name__}: {exc}"
    return {"added": added, "failed": failed}


def ensure_map(map_id: str, source: Path = Path(DEFAULT_SOURCE), maps_root: Path | None = None,
               render=render_scene, mobs=ensure_mob_templates) -> tuple[Path, str, dict]:
    """返回 (map.json 路径, 地图做了什么, 怪物模板补齐结果)。"""
    path, done = _ensure_map_data(map_id, source, maps_root, render)
    report = {"added": [], "failed": {}}
    if mobs is not None:
        doc = json.loads(path.read_text(encoding="utf-8"))
        report = mobs(path.parent.name, doc, Path(source))
    return path, done, report


def ensure_map_isolated(map_id: str, source: Path = Path(DEFAULT_SOURCE), maps_root: Path | None = None,
                        force: bool = False) -> tuple[Path, str, dict]:
    """UI entry point: bounded worker; no Unity environments in the UI process."""
    map_id = str(map_id).strip()
    if not map_id.isascii() or not map_id.isdigit() or len(map_id) > 9:
        raise ValueError("地图 ID 必须是最多 9 位数字")
    runtime = ROOT / ".runtime"
    runtime.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="map-import-", dir=runtime) as stage:
        result = Path(stage) / "result.json"
        log = runtime / f"map-import-{map_id.zfill(9)}.log"
        command = [sys.executable, "-m", "src.mapimport.worker", map_id,
                   "--source", str(source), "--maps-root", str(maps_root or ROOT / "data" / "maps"),
                   "--result", str(result)]
        if force:
            command.append("--force")
        with log.open("w", encoding="utf-8") as output:
            completed = subprocess.run(command, cwd=ROOT, stdout=output, stderr=subprocess.STDOUT,
                                       env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if not result.is_file():
            raise RuntimeError(f"地图导入进程退出（可能达到 2 GiB 内存上限），日志：{log}")
        report = json.loads(result.read_text(encoding="utf-8"))
        (runtime / f"map-import-{map_id.zfill(9)}-result.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        if "error" in report or completed.returncode:
            raise RuntimeError(report.get("error", f"地图导入失败，日志：{log}"))
        return Path(report["path"]), report["done"], report["mobs"]


def _ensure_map_data(map_id: str, source: Path, maps_root: Path | None, render) -> tuple[Path, str]:
    """保证 data/maps/<id>/ 有 map.json 和高清 scene.png；返回 (map.json 路径, 做了什么)。

    已有 map.json 只补 scene 字段，平台/绳梯等原数据逐项保留（拓扑不变）；
    写入 map.json 会改变拓扑签名，控制台需重启才会用新签名（旧签名路线按 pick 重新定位）。
    """
    map_id = str(map_id).strip()
    if not map_id.isdigit() or len(map_id) > 9:
        raise ValueError("地图 ID 必须是最多 9 位数字")
    map_id = map_id.zfill(9)
    out = Path(maps_root or ROOT / "data" / "maps") / map_id
    path = out / "map.json"
    if not path.is_file():
        if not Path(source).exists():
            raise ValueError(f"找不到游戏 Bundle 目录：{source}")
        import_map(map_id, Path(source), False, maps_root)
        doc = json.loads(path.read_text(encoding="utf-8"))
        scene = render(map_id, Path(source), out)
        if scene:
            doc["scene"] = scene
            path.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        return path, "imported" if scene else "imported_no_scene"
    doc = json.loads(path.read_text(encoding="utf-8"))
    if has_scene(doc, out):
        return path, "complete"
    if not Path(source).exists():
        raise ValueError(f"找不到游戏 Bundle 目录：{source}")
    scene = render(map_id, Path(source), out)
    if not scene:
        return path, "no_scene"
    doc["scene"] = scene
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return path, "scene_added"


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser()
    p.add_argument("map_id")
    p.add_argument("--source", default=DEFAULT_SOURCE)
    p.add_argument("--no-render", action="store_true")
    p.add_argument("--ensure", action="store_true", help="已有 map.json 时只补高清 scene，不重写原数据")
    args = p.parse_args(argv)
    if args.ensure or not args.no_render:
        path, done, mobs = ensure_map_isolated(args.map_id, Path(args.source), force=not args.ensure)
        print(f"{done}: {path}")
        print(f"怪物模板：新增 {mobs['added'] or '无'}；失败 {mobs['failed'] or '无'}")
        return 0
    out = import_map(args.map_id.zfill(9), Path(args.source), not args.no_render)
    print(f"导入完成: {out}")
    doc = json.loads((out / "map.json").read_text(encoding="utf-8"))
    mobs = ensure_mob_templates(out.name, doc, Path(args.source))
    print(f"怪物模板：新增 {mobs['added'] or '无'}；失败 {mobs['failed'] or '无'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
