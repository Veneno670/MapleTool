"""Extract one Mob WZJS asset and its referenced SpriteSheet frames."""

from __future__ import annotations

import argparse
import time
from pathlib import Path

try:
    from .map_assets import MapAssets
    from .maple_bundle import json_bytes, sha256_file, write_new
except ImportError:  # pragma: no cover
    from map_assets import MapAssets
    from maple_bundle import json_bytes, sha256_file, write_new


def extract(source: Path, output: Path, mob_id: str, map_id: str) -> Path:
    assets = MapAssets(source)
    assets.load_map(map_id)
    mob = assets.node_root(f"Mob/{mob_id}")
    run = output / f"extract-{time.strftime('%Y%m%d-%H%M%S')}"
    run.mkdir(parents=True, exist_ok=False)
    write_new(run / f"{mob_id}.json", json_bytes(mob, pretty=True))

    # 有些怪物仅有属性，动画通过 info.link 复用另一只怪物的资源。
    # 导出的身份仍是原 mob_id，帧路径与资源来源保留被引用的 ID。
    animation_id = mob_id
    visited = {animation_id}
    while mob.get("info", {}).get("link") is not None:
        link = str(mob["info"]["link"])
        if not link.isascii() or not link.isdigit() or len(link) > 7:
            raise ValueError(f"非法怪物动画引用: {link}")
        animation_id = link.zfill(7)
        if animation_id in visited:
            raise ValueError(f"循环怪物动画引用: {animation_id}")
        if len(visited) >= 64:
            raise ValueError("怪物动画引用层级过深")
        visited.add(animation_id)
        mob = assets.node_root(f"Mob/{animation_id}")

    frames = []
    for action, action_node in mob.items():
        if not isinstance(action_node, dict) or action.startswith("$"):
            continue
        for frame_id in sorted((key for key in action_node if key.isdigit()), key=int):
            try:
                frame = assets.frame(f"Mob/{animation_id}", f"{action}/{frame_id}")
                frames.append(
                    {
                        "action": action,
                        "frame": frame_id,
                        "path": frame.path,
                        "origin": list(frame.origin),
                        "size": list(frame.image.size),
                    }
                )
            except (KeyError, ValueError) as exc:
                frames.append(
                    {
                        "action": action,
                        "frame": frame_id,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
    assets.save_used_sprites(run)
    manifest = {
        "mob_id": mob_id,
        "animation_mob_id": animation_id,
        "map_id_context": map_id,
        "source": str(source),
        "frames": frames,
        "sprite_report": assets.report(),
    }
    write_new(run / "manifest.json", json_bytes(manifest, pretty=True))
    write_new(
        run / "checksums.json",
        json_bytes(
            {
                "mob_json_sha256": sha256_file(run / f"{mob_id}.json"),
                "manifest_sha256": sha256_file(run / "manifest.json"),
            },
            pretty=True,
        ),
    )
    print(f"完成: {len(frames)} 个动作帧；输出 {run}")
    return run


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="提取指定 Mob 的 WZ JSON 和 Sprite 帧")
    parser.add_argument("--source", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--mob-id", required=True)
    parser.add_argument("--map-id", default="103000102")
    args = parser.parse_args(argv)
    extract(Path(args.source), Path(args.output), args.mob_id, args.map_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
