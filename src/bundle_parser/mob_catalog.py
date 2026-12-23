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
    from src.bundle_parser.map_assets import MapAssets
    assets = MapAssets(Path(source))
    try:
        assets.load_map(map_id)
        rows = {m: mob_row(m, lambda i: assets.node_root(f"Mob/{i}")) for m in mob_ids}
    finally:
        assets.close()
    result = {"version": 1, "extracted_at": datetime.now(timezone.utc).isoformat(),
              "source": str(Path(source).resolve()), "mobs": rows}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return output


def _all_bundle_mob_ids(source: Path) -> list[str]:
    from src.bundle_parser.stream_bundle import load_bundle
    ids: set[str] = set()
    for p in sorted(Path(source).glob("json_*.bundle"), key=lambda x: x.stat().st_size, reverse=True):
        env = load_bundle(p)
        try:
            for key in env.container.keys():
                if key.startswith("Assets/WzAssets/Json/Mob/") and key.endswith(".wzjson"):
                    mid = Path(key).stem
                    if len(mid) == 7 and mid.isascii() and mid.isdecimal():
                        ids.add(mid)
        finally:
            owner = getattr(env, "stream_owner", None)
            if owner:
                owner.close()
    return sorted(ids)


def extract_levels(source: Path | None, output: Path = Path("data/mobs/levels.json"),
                   mob_ids: list[str] | None = None, *, assets=None, merge: bool = False) -> Path:
    """从客户端 Mob/<id>.wzjson 提取怪物等级目录（mob_id -> level）。"""
    from src.bundle_parser.map_assets import MapAssets
    existing: dict[str, int] = {}
    if merge and output.is_file():
        try:
            raw = json.loads(output.read_text(encoding="utf-8"))
            raw_levels = raw.get("levels", raw) if isinstance(raw, dict) else {}
            if isinstance(raw_levels, dict):
                existing = {str(k): int(v) for k, v in raw_levels.items()
                            if isinstance(v, (int, float)) and not isinstance(v, bool)}
        except (OSError, ValueError, TypeError):
            existing = {}

    if mob_ids is not None:
        targets = sorted({str(m).zfill(7) for m in mob_ids if str(m).isascii() and str(m).isdecimal()})
        if merge:
            targets = [m for m in targets if m not in existing]
            if not targets:
                return output
    else:
        if source is None:
            raise ValueError("未提供 mob_ids 时必须指定 source 目录")
        targets = _all_bundle_mob_ids(Path(source))

    owns_assets = assets is None
    if owns_assets:
        if source is None:
            raise ValueError("缺少 source 目录")
        assets = MapAssets(Path(source))
    levels = dict(existing)
    try:
        for mid in targets:
            try:
                node = assets.node_root(f"Mob/{mid}")
            except (FileNotFoundError, KeyError, ValueError, TypeError):
                continue
            lvl = (node.get("info") or {}).get("level") if isinstance(node, dict) else None
            if isinstance(lvl, (int, float)) and not isinstance(lvl, bool) and math.isfinite(lvl):
                levels[mid] = int(lvl)
    finally:
        if owns_assets:
            assets.close()

    if merge and levels == existing and output.is_file():
        return output
    payload = {
        "version": 1,
        "extracted_at": datetime.now(timezone.utc).isoformat(),
        "levels": {k: levels[k] for k in sorted(levels)},
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return output


def _attack_range_px(info: dict) -> float:
    """从怪物 attack*/info 提取单次攻击最大横向射程（像素）；无 range 返回 0。"""
    if not isinstance(info, dict):
        return 0.0
    rng = info.get("range")
    if not isinstance(rng, dict):
        return 0.0
    best = 0.0
    r = rng.get("r")
    if isinstance(r, (int, float)) and not isinstance(r, bool) and math.isfinite(r) and r > 0:
        best = max(best, float(r))
    for key in ("lt", "rb"):
        pt = rng.get(key)
        if isinstance(pt, dict):
            x = pt.get("x")
            if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x):
                best = max(best, abs(float(x)))
    return best


def mob_attack_profile(mob_id: str, load) -> dict:
    """提取怪物攻击方式与最大射程（区分长手远程怪 vs 纯近战/短手怪）。"""
    mob = load(mob_id)
    animation, visited = mob, {mob_id}
    while isinstance(animation.get("info"), dict) and animation["info"].get("link") is not None:
        link = str(animation["info"]["link"]).zfill(7)
        if link in visited or len(visited) >= 64:
            break
        visited.add(link)
        try:
            animation = load(link)
        except Exception:
            break
    info = mob.get("info") if isinstance(mob, dict) and isinstance(mob.get("info"), dict) else {}
    attacks = []
    max_range = 0.0
    ranged = False
    for source_node in (mob, animation):
        if not isinstance(source_node, dict):
            continue
        seen_keys = {a["name"] for a in attacks}
        for key in sorted(source_node.keys()):
            if not str(key).startswith("attack") or key in seen_keys:
                continue
            sub = source_node.get(key)
            ainfo = sub.get("info") if isinstance(sub, dict) else None
            if not isinstance(ainfo, dict):
                continue
            rng = _attack_range_px(ainfo)
            atype = ainfo.get("type")
            is_magic = bool(ainfo.get("magic"))
            has_ball = "ball" in ainfo or ainfo.get("bulletSpeed") is not None
            is_ranged = bool(has_ball or is_magic or atype in (1, 2) or rng > 120.0)
            attacks.append({
                "name": str(key),
                "type": int(atype) if isinstance(atype, (int, float)) and not isinstance(atype, bool) else None,
                "magic": is_magic,
                "projectile": has_ball,
                "range_px": round(rng, 1),
            })
            max_range = max(max_range, rng)
            ranged = ranged or is_ranged
    pushed = info.get("pushed")
    max_hp = info.get("maxHP")
    return {
        "ranged": ranged,
        "max_range_px": round(max_range, 1),
        "pushed": int(pushed) if isinstance(pushed, (int, float)) and not isinstance(pushed, bool) and math.isfinite(pushed) else None,
        "max_hp": int(max_hp) if isinstance(max_hp, (int, float)) and not isinstance(max_hp, bool) and math.isfinite(max_hp) else None,
        "attacks": attacks,
    }


def extract_attacks(source: Path | None, output: Path = Path("data/mobs/attacks.json"),
                    mob_ids: list[str] | None = None, *, assets=None, merge: bool = False) -> Path:
    """从客户端 Mob/<id>.wzjson 提取怪物攻击方式与射程表（data/mobs/attacks.json）。"""
    from src.bundle_parser.map_assets import MapAssets
    existing: dict[str, dict] = {}
    if merge and output.is_file():
        try:
            raw = json.loads(output.read_text(encoding="utf-8"))
            raw_mobs = raw.get("mobs", raw) if isinstance(raw, dict) else {}
            if isinstance(raw_mobs, dict):
                existing = {str(k): v for k, v in raw_mobs.items() if isinstance(v, dict)}
        except (OSError, ValueError, TypeError):
            existing = {}

    if mob_ids is not None:
        targets = sorted({str(m).zfill(7) for m in mob_ids if str(m).isascii() and str(m).isdecimal()})
        if merge:
            targets = [m for m in targets if m not in existing]
            if not targets:
                return output
    else:
        if source is None:
            raise ValueError("未提供 mob_ids 时必须指定 source 目录")
        targets = _all_bundle_mob_ids(Path(source))

    owns_assets = assets is None
    if owns_assets:
        if source is None:
            raise ValueError("缺少 source 目录")
        assets = MapAssets(Path(source))
    mobs = dict(existing)
    try:
        for mid in targets:
            try:
                mobs[mid] = mob_attack_profile(mid, lambda i: assets.node_root(f"Mob/{i}"))
            except (FileNotFoundError, KeyError, ValueError, TypeError):
                continue
    finally:
        if owns_assets:
            assets.close()

    if merge and mobs == existing and output.is_file():
        return output
    payload = {
        "version": 1,
        "extracted_at": datetime.now(timezone.utc).isoformat(),
        "mobs": {k: mobs[k] for k in sorted(mobs)},
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return output


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=Path("data/mobs/client-timing.json"))
    parser.add_argument("--templates", type=Path, default=Path("data/templates/mobs"))
    parser.add_argument("--mob-id", action="append", default=[])
    parser.add_argument("--levels-only", action="store_true", help="只提取全量怪物等级表到 --output")
    parser.add_argument("--attacks-only", action="store_true", help="只提取全量怪物攻击方式与射程表到 --output")
    args = parser.parse_args(argv)
    if args.levels_only:
        out = args.output if args.output != Path("data/mobs/client-timing.json") else Path("data/mobs/levels.json")
        print(extract_levels(args.source, out, args.mob_id or None))
        return 0
    if args.attacks_only:
        out = args.output if args.output != Path("data/mobs/client-timing.json") else Path("data/mobs/attacks.json")
        print(extract_attacks(args.source, out, args.mob_id or None))
        return 0
    ids = args.mob_id or sorted(p.name for p in args.templates.iterdir() if p.is_dir())
    print(extract(args.source, args.output, ids))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
