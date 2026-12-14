"""从 Bundle 导出 manifest 构建 RGBA 怪物模板，保留来源与帧锚点。"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from PIL import Image


def build_export(export: Path, output: Path) -> Path:
    export = Path(export).resolve()
    manifest_path = export / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    mob_id = str(manifest["mob_id"])
    if not mob_id.isdigit():
        raise ValueError("非法 Mob ID")
    target = Path(output) / mob_id
    target.mkdir(parents=True, exist_ok=True)
    frames = []
    for record in manifest["frames"]:
        action = record["action"]
        # 跳跃、攻击也要：P18 独角狮刷新后立刻起跳，攻击动作长达 1.8 秒，缺模板这两段都认不出
        if "error" in record or not action.startswith(("stand", "move", "hit", "die", "jump", "attack", "skill")):
            continue
        frame_id = str(record["frame"])
        if not action.isalnum() or not frame_id.isdigit():
            raise ValueError("非法动作/帧名")
        source = (export / "sprites" / (record["path"] + ".png")).resolve()
        if not source.is_relative_to(export):
            raise ValueError("Sprite 路径越界")
        filename = f"{action}_{frame_id}.png"
        with Image.open(source) as image:
            rgba = image.convert("RGBA")
            if list(rgba.size) != record["size"]:
                raise ValueError("导出图尺寸与 manifest 不符")
            rgba.save(target / filename)
        frames.append({"file": filename, "action": action, "frame": frame_id,
                       "origin": record["origin"], "size": record["size"],
                       "death": action.startswith("die"), "source_path": record["path"],
                       "png_sha256": hashlib.sha256((target / filename).read_bytes()).hexdigest()})
    if not frames:
        raise ValueError("没有有效怪物帧")
    report = manifest.get("sprite_report", {})
    meta = {"mob_id": mob_id, "frames": frames, "provenance": {
        "source": manifest["source"], "map_id_context": manifest.get("map_id_context"),
        "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        "bundles": report.get("bundles", []), "json_nodes": report.get("json_nodes", {}),
        "sprites": report.get("sprites", {})}}
    (target / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", type=Path, action="append", default=[])
    parser.add_argument("--source", type=Path)
    parser.add_argument("--mob-id", action="append", default=[])
    parser.add_argument("--map-id", default="103010000")
    parser.add_argument("--output", type=Path, default=Path("data/templates/mobs"))
    parser.add_argument("--extract-output", type=Path, default=Path("tools/output/mobs"))
    args = parser.parse_args(argv)
    exports = args.export
    if args.source:
        from src.bundle_parser.extract_mob import extract
        if not args.mob_id:
            parser.error("--source 需要 --mob-id")
        for mob_id in args.mob_id:
            exports.append(extract(args.source, args.extract_output / mob_id, mob_id, args.map_id))
    if not exports:
        parser.error("需要 --export 或 --source")
    for export in exports:
        print(build_export(export, args.output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
