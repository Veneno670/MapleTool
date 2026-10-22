"""从客户端 Mob/<id>.wzjson 提取出生/受击/死亡动画时长与移动速度，写成运行时可读的目录。

动画经 info.link 复用时取被引用怪物的帧；属性（speed、fs）取怪物自己的 info。
负 delay、缺帧、uol 链接异常的动作按未知处理（None），不做部分求和。
"""

from __future__ import annotations

import argparse
import json
import math
from datetime import datetime, timezone
from pathlib import Path

ACTIONS = {"regen_ms": "regen", "hit_ms": "hit1", "die_ms": "die1"}


def action_duration_ms(mob: dict, action: str):
    node = mob.get(action) if isinstance(mob, dict) else None
    if not isinstance(node, dict):
        return None
    total = 0
    for key in (k for k in node if str(k).isdigit()):
        frame = node[key]
        delay = frame.get("delay") if isinstance(frame, dict) else None
        if type(delay) not in (int, float) or not math.isfinite(delay) or delay < 0:
            return None
        total += delay
    return total if total > 0 else None


def mob_row(mob_id: str, load) -> dict:
    mob = load(mob_id)
    animation, visited = mob, {mob_id}
    while isinstance(animation.get("info"), dict) and animation["info"].get("link") is not None:
        link = str(animation["info"]["link"]).zfill(7)
        if link in visited or len(visited) >= 64:
            raise ValueError(f"怪物动画引用异常: {mob_id}")
        visited.add(link)
        animation = load(link)
    info = mob.get("info", {})
    animation_id = link if len(visited) > 1 else mob_id
    row = {"mob_id": mob_id, "animation_mob_id": animation_id,
           "speed": info.get("speed"), "fs": info.get("fs")}
    for key, action in ACTIONS.items():
        row[key] = action_duration_ms(animation, action)
        row[f"{key[:-3]}_source"] = f"Mob/{row['animation_mob_id']}/{action}" if row[key] is not None else None
    return row


def extract(source: Path, output: Path, mob_ids: list[str], map_id: str = "200060000") -> Path:
    from tools.bundle_parser.map_assets import MapAssets
    assets = MapAssets(Path(source))
    assets.load_map(map_id)
    rows = {m: mob_row(m, lambda i: assets.node_root(f"Mob/{i}")) for m in mob_ids}
    result = {"version": 1, "extracted_at": datetime.now(timezone.utc).isoformat(),
              "source": str(Path(source).resolve()), "mobs": rows}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return output


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("data/mobs/client-timing.json"))
    parser.add_argument("--templates", type=Path, default=Path("data/templates/mobs"))
    parser.add_argument("--mob-id", action="append", default=[])
    args = parser.parse_args(argv)
    ids = args.mob_id or sorted(p.name for p in args.templates.iterdir() if p.is_dir())
    print(extract(args.source, args.output, ids))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
