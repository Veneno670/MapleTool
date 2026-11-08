"""List map tiles/objects drawn over the character (offline, read-only).

Rule used: a character standing on a foothold of layer L (or climbing a
ladder/rope with page L) is drawn after layer L's objects/tiles, so anything in
layers > L that overlaps the character's area can cover the body or name tag.

    py -3 scripts/experiments/analyze_occlusion.py 200010111
"""
import json
import sys
from collections import defaultdict
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from src.bundle_parser.map_assets import MapAssets  # noqa: E402
from src.bundle_parser.maple_bundle import DEFAULT_SOURCE  # noqa: E402
from src.bundle_parser.render_map import (  # noqa: E402
    display_font, map_bounds, mosaic, numeric_items, paste_clipped, position_sprite)

BODY_UP, TAG_DOWN, HALF_W = 75, 25, 25
COLORS = [(255, 80, 80), (80, 200, 255), (120, 255, 120), (255, 200, 60),
          (220, 120, 255), (255, 140, 200), (160, 160, 255), (255, 255, 255)]


KIND_COLORS = {"梯子": (0, 230, 255), "绳子": (255, 0, 255), "装饰": (255, 40, 40), "地砖": (255, 150, 0)}


def classify(asset, item, sprite, ropes):
    """Tile / decoration, or the ladder/rope whose collision line the sprite sits on."""
    if asset.startswith("Tile/"):
        return "地砖", None
    lowered = asset.lower()
    if "ladder" not in lowered and "rope" not in lowered:
        return "装饰", None
    top, bottom = sprite.y, sprite.y + sprite.image.height
    for rid, lr in ropes.items():
        y1, y2 = sorted((lr["y1"], lr["y2"]))
        if abs(float(item.get("x", 0)) - lr["x"]) <= 3 and top <= y2 + 40 and bottom >= y1 - 40:
            return ("梯子" if lr.get("l") else "绳子"), rid
    return ("绳子" if "rope" in lowered else "梯子"), None


def footholds(data):
    out = []
    for layer, groups in data.get("foothold", {}).items():
        for group in groups.values():
            for fid, f in group.items():
                if abs(f["x2"] - f["x1"]) >= 2:
                    out.append((int(layer), int(fid), f["x1"], f["y1"], f["x2"], f["y2"]))
    return out


def main(map_id):
    out_dir = ROOT / "tools" / "output" / "occlusion" / map_id
    out_dir.mkdir(parents=True, exist_ok=True)
    assets = MapAssets(Path(DEFAULT_SOURCE))
    data = assets.load_map(map_id)
    sprites = []
    for layer in range(8):
        ld = data.get(str(layer), {})
        for idx, item in numeric_items(ld.get("obj", {})):
            path = "/".join(str(item[k]) for k in ("l0", "l1", "l2"))
            frame = assets.frame(f"Map/Obj/{item['oS']}", path)
            order = (layer, 0, int(item.get("z", 0)), int(item.get("zM", 0)), int(idx))
            sprites.append((position_sprite(frame, item, order, f"layer/{layer}/obj/{idx}"),
                            f"Obj/{item['oS']}/{path}", item))
        for idx, item in numeric_items(ld.get("tile", {})):
            path = f"{item['u']}/{item['no']}"
            frame = assets.frame(f"Map/Tile/{ld['info']['tS']}", path)
            order = (layer, 1, int(frame.node.get("z", 0)), int(item.get("zM", 0)), int(idx))
            sprites.append((position_sprite(frame, item, order, f"layer/{layer}/tile/{idx}"),
                            f"Tile/{ld['info']['tS']}/{path}", item))
    bounds = map_bounds(data, [s for s, _, _ in sprites])
    size = (bounds[2] - bounds[0], bounds[3] - bounds[1])
    bx, by = bounds[0], bounds[1]
    ropes = dict(numeric_items(data.get("ladderRope", {})))

    zones = defaultdict(lambda: Image.new("L", size, 0))
    for layer, _, x1, y1, x2, y2 in footholds(data):
        ImageDraw.Draw(zones[layer]).polygon(
            [(x1 - bx - HALF_W, y1 - by - BODY_UP), (x2 - bx + HALF_W, y2 - by - BODY_UP),
             (x2 - bx + HALF_W, y2 - by + TAG_DOWN), (x1 - bx - HALF_W, y1 - by + TAG_DOWN)], fill=255)
    for lr in data.get("ladderRope", {}).values():
        ImageDraw.Draw(zones[int(lr["page"])]).rectangle(
            (lr["x"] - bx - HALF_W, min(lr["y1"], lr["y2"]) - by - BODY_UP,
             lr["x"] - bx + HALF_W, max(lr["y1"], lr["y2"]) - by + TAG_DOWN), fill=255)

    scene = mosaic(size)
    for s, _, _ in sorted(sprites, key=lambda t: t[0].order):
        paste_clipped(scene, s.image, s.x - bx, s.y - by)
    scene.save(out_dir / f"{map_id}.clean.png")

    hits = []
    for s, asset, item in sprites:
        box = (s.x - bx, s.y - by, s.x - bx + s.image.width, s.y - by + s.image.height)
        opaque = s.image.getchannel("A").point(lambda v: 255 if v > 32 else 0)
        covered = {}
        for char_layer, zone in zones.items():
            if s.order[0] > char_layer:
                both = Image.new("L", opaque.size, 0)
                both.paste(opaque, mask=zone.crop(box))
                px = both.histogram()[255]
                if px:
                    covered[char_layer] = px
        if covered:
            kind, rope_id = classify(asset, item, s, ropes)
            hits.append({"label": s.label, "asset": asset, "kind": kind, "ladder_rope": rope_id,
                         "layer": s.order[0], "z": item.get("z"),
                         "x": item.get("x"), "y": item.get("y"), "flip": item.get("f", 0),
                         "rect": [s.x, s.y, s.x + s.image.width, s.y + s.image.height],
                         "covers_char_layers_px": covered})

    tint = Image.new("RGBA", size, (0, 0, 0, 0))
    for char_layer, zone in zones.items():
        tint.paste((*COLORS[char_layer % len(COLORS)], 60), mask=zone)
    overlay = Image.alpha_composite(scene, tint)
    draw = ImageDraw.Draw(overlay)
    font, _ = display_font(16)
    for rid, lr in ropes.items():
        kind = "梯子" if lr.get("l") else "绳子"
        x, y1, y2 = lr["x"] - bx, min(lr["y1"], lr["y2"]) - by, max(lr["y1"], lr["y2"]) - by
        for y in range(y1, y2, 12):
            draw.line((x, y, x, min(y + 7, y2)), fill=(*KIND_COLORS[kind], 255), width=3)
        draw.text((x + 6, y1 - 20), f"LR{rid} {kind} 层{lr['page']}", font=font,
                  fill=(*KIND_COLORS[kind], 255), stroke_width=2, stroke_fill=(0, 0, 0, 255))
    for n, h in enumerate(hits, 1):
        h["no"] = n
        r = [h["rect"][0] - bx, h["rect"][1] - by, h["rect"][2] - bx, h["rect"][3] - by]
        color = (*KIND_COLORS[h["kind"]], 255)
        draw.rectangle(r, outline=color, width=2)
        draw.text((r[0] + 3, r[1] + 2), str(n), font=font, fill=color,
                  stroke_width=2, stroke_fill=(0, 0, 0, 255))
    legend = [(f"{k}（框）", c) for k, c in KIND_COLORS.items()] + [
        (f"人物区域 层{layer}", COLORS[layer % len(COLORS)]) for layer in sorted(zones)]
    draw.rectangle((8, 8, 200, 16 + 22 * len(legend)), fill=(0, 0, 0, 180))
    for i, (text, c) in enumerate(legend):
        draw.rectangle((16, 16 + 22 * i, 32, 32 + 22 * i), fill=(*c, 255))
        draw.text((40, 14 + 22 * i), text, font=font, fill=(255, 255, 255, 255))
    overlay.save(out_dir / f"{map_id}.occluders.png")

    by_asset = defaultdict(list)
    for h in hits:
        by_asset[h["asset"]].append(h["no"])
    report = {"map_id": map_id, "world_bounds": list(bounds),
              "foothold_layers": sorted({f[0] for f in footholds(data)}),
              "zone": {"body_up": BODY_UP, "tag_down": TAG_DOWN, "half_width": HALF_W},
              "front_backgrounds": [k for k, v in data.get("back", {}).items() if v.get("front")],
              "occluders": hits, "by_asset": by_asset}
    (out_dir / f"{map_id}.occluders.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), "utf-8")
    print(f"foothold layers: {report['foothold_layers']}; front backs: {report['front_backgrounds']}")
    for rid, lr in ropes.items():
        print(f"LR{rid}: {'梯子' if lr.get('l') else '绳子'} x={lr['x']} y={lr['y1']}~{lr['y2']} 攀爬层={lr['page']}")
    for h in hits:
        tag = h["kind"] + (f"(LR{h['ladder_rope']})" if h["ladder_rope"] else "")
        print(f"#{h['no']:>3} {tag:<10} {h['label']:<20} {h['asset']:<40} pos=({h['x']},{h['y']}) "
              f"covers {h['covers_char_layers_px']}")
    print("\nby asset:")
    for asset, nos in sorted(by_asset.items(), key=lambda kv: -len(kv[1])):
        print(f"  {asset:<40} x{len(nos)}  #{nos}")
    print(f"\noutput: {out_dir}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(sys.argv[1] if len(sys.argv) > 1 else "200010111")
