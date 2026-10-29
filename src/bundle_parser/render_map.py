"""Reconstruct a static, native-resolution map using its original sprite assets."""

from __future__ import annotations

import argparse
import math
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont

try:
    from .maple_bundle import DEFAULT_SOURCE, json_bytes, sha256_file, write_new
except ImportError:  # pragma: no cover - supports direct script execution
    from maple_bundle import DEFAULT_SOURCE, json_bytes, sha256_file, write_new


@dataclass
class PlacedSprite:
    image: Image.Image
    x: int
    y: int
    order: tuple
    label: str


def numeric_items(value: dict):
    return sorted(
        value.items(),
        key=lambda item: (0, int(item[0])) if str(item[0]).isdigit() else (1, str(item[0])),
    )


def position_sprite(frame, item: dict, order: tuple, label: str) -> PlacedSprite:
    image = frame.image
    ox, oy = frame.origin
    if item.get("f", 0):
        image = image.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        ox = image.width - ox
    x = float(item.get("x", 0)) - ox
    y = float(item.get("y", 0)) - oy
    if not all(math.isfinite(value) for value in (x, y)):
        raise ValueError(f"Non-finite placement in {label}")
    return PlacedSprite(image, round(x), round(y), order, label)


def paste_clipped(canvas: Image.Image, image: Image.Image, x: int, y: int) -> bool:
    left, top = max(0, x), max(0, y)
    right, bottom = min(canvas.width, x + image.width), min(canvas.height, y + image.height)
    if left >= right or top >= bottom:
        return False
    crop = image.crop((left - x, top - y, right - x, bottom - y))
    canvas.alpha_composite(crop, (left, top))
    return True


def map_bounds(data: dict, placed: list[PlacedSprite]) -> tuple[int, int, int, int]:
    minimap, info = data.get("miniMap", {}), data.get("info", {})
    bounds = []
    if all(key in info for key in ("VRLeft", "VRTop", "VRRight", "VRBottom")):
        bounds.append(tuple(float(info[key]) for key in ("VRLeft", "VRTop", "VRRight", "VRBottom")))
    if all(key in minimap for key in ("centerX", "centerY", "width", "height")):
        left, top = -float(minimap["centerX"]), -float(minimap["centerY"])
        bounds.append((left, top, left + float(minimap["width"]), top + float(minimap["height"])))
    bounds.extend((p.x, p.y, p.x + p.image.width, p.y + p.image.height) for p in placed)
    bounds = [rect for rect in bounds if rect[2] > rect[0] and rect[3] > rect[1]]
    if not bounds:
        raise ValueError("No usable map bounds or drawable scene sprites")
    return (
        math.floor(min(b[0] for b in bounds)),
        math.floor(min(b[1] for b in bounds)),
        math.ceil(max(b[2] for b in bounds)),
        math.ceil(max(b[3] for b in bounds)),
    )


def repetition_positions(anchor: int, extent: int, period: int, low: int, high: int, repeat: bool):
    if not repeat:
        return [anchor]
    if period <= 0:
        raise ValueError("Background repetition period must be positive")
    first = math.floor((low - anchor - extent) / period) + 1
    last = math.ceil((high - anchor) / period) - 1
    if last - first > 50000:
        raise ValueError("Background repetition count exceeds safety limit")
    return [anchor + k * period for k in range(first, last + 1)]


def draw_background(canvas, frame, item: dict, bounds, label: str, time_ms: int) -> dict:
    kind = int(item.get("type", 0))
    if kind not in (0, 1, 2, 3, 4):
        raise ValueError(f"Background {label}: scrolling type {kind} not implemented")
    # One fixed reference camera at the map centre: a single panorama cannot
    # match every in-game parallax position. rx/ry are the client parallax
    # factors (0 follows the camera, -100 is fixed to the world).
    camera = ((bounds[0] + bounds[2]) / 2, (bounds[1] + bounds[3]) / 2)
    shifted = dict(item,
                   x=float(item.get("x", 0)) + camera[0] * (1 + float(item.get("rx", 0)) / 100),
                   y=float(item.get("y", 0)) + camera[1] * (1 + float(item.get("ry", 0)) / 100))
    placed = position_sprite(frame, shifted, (), label)
    image = placed.image
    alpha = max(0, min(255, int(item.get("a", 255))))
    if alpha != 255:
        image = image.copy()
        image.putalpha(image.getchannel("A").point(lambda value: round(value * alpha / 255)))
    px = int(item.get("cx", 0)) or image.width
    py = int(item.get("cy", 0)) or image.height
    # Type 4 is a horizontally scrolling layer. At the renderer's reference
    # time (0 ms), its static footprint is the same horizontal tiling as type 1.
    # A wide type-0 layer that nearly follows the camera (sky panorama) is
    # always on screen in game; tile it horizontally so the static map has no
    # bare fill colour at the sides. Small parallax props stay single copies.
    panorama = kind == 0 and float(item.get("rx", 0)) > -50 and image.width >= 600
    xs = repetition_positions(
        placed.x, image.width, px, bounds[0], bounds[2], kind in (1, 3, 4) or panorama
    )
    ys = repetition_positions(placed.y, image.height, py, bounds[1], bounds[3], kind in (2, 3))
    if len(xs) * len(ys) > 100000:
        raise ValueError("Background repetition count exceeds safety limit")
    copies = sum(paste_clipped(canvas, image, x - bounds[0], y - bounds[1]) for y in ys for x in xs)
    return {
        "id": label,
        "type": kind,
        "panorama_tiled": panorama,
        "copies": copies,
        "period": [px, py],
        "frame": frame.path,
        "reference_camera": [round(camera[0], 1), round(camera[1], 1)],
        "time_ms": time_ms,
    }


def mosaic(size, cell=32, colors=((29, 42, 51, 255), (36, 51, 61, 255))) -> Image.Image:
    """Neutral checkerboard used instead of parallax backgrounds.

    A static image cannot place parallax backgrounds the way the client does
    for every camera position, so --no-backgrounds draws only the map itself
    (tiles and objects) over this pattern.
    """
    tile = Image.new("RGBA", (cell * 2, cell * 2), colors[0])
    tile.paste(colors[1], (cell, 0, cell * 2, cell))
    tile.paste(colors[1], (0, cell, cell, cell * 2))
    image = Image.new("RGBA", size)
    for y in range(0, size[1], cell * 2):
        for x in range(0, size[0], cell * 2):
            image.paste(tile, (x, y))
    return image


def normalize_map_id(value: str) -> str:
    if not re.fullmatch(r"[0-9]{1,9}", value):
        raise ValueError("地图 ID 必须为 1–9 位数字")
    return value.zfill(9)


def display_font(size=12):
    """Use an existing system font; no font download or dependency is added."""
    font_root = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    for name in ("msyh.ttc", "arial.ttf"):
        path = font_root / name
        if path.is_file():
            return ImageFont.truetype(str(path), size), str(path)
    return ImageFont.load_default(size=size), "Pillow default"


def display_options(*, show_life=False, show_names=False, show_coordinates=False,
                    show_minimap=False, monster_details=False, show_ids=False,
                    show_hidden_life=False):
    """Resolve explicitly requested presentation options without changing source data."""
    options = {"show_life": show_life, "show_names": show_names,
               "show_coordinates": show_coordinates, "show_minimap": show_minimap,
               "monster_details": monster_details, "show_ids": show_ids,
               "show_hidden_life": show_hidden_life}
    if any(type(value) is not bool for value in options.values()):
        raise ValueError("Display options must be booleans")
    options["show_names"] = show_names or monster_details
    options["show_life"] = show_life or options["show_names"] or show_hidden_life
    return options


def compose_maprender(clean, data, entities, minimap, bounds, *, map_title, show_life=False,
                      show_names=False, show_coordinates=False, show_minimap=False,
                      monster_details=False, show_ids=False, show_hidden_life=False):
    """Native world composition; presentation never changes source collision data."""
    try:
        from .map_annotations import draw_entity_labels
        from .map_overlay import geometry_obstacles, render_geometry_overlay
    except ImportError:  # pragma: no cover - direct script execution
        from map_annotations import draw_entity_labels
        from map_overlay import geometry_obstacles, render_geometry_overlay
    if clean.size != (bounds[2]-bounds[0], bounds[3]-bounds[1]):
        raise ValueError("Scene and geometry must use the same native world bounds")
    options = display_options(show_life=show_life, show_names=show_names,
        show_coordinates=show_coordinates, show_minimap=show_minimap,
        monster_details=monster_details, show_ids=show_ids, show_hidden_life=show_hidden_life)
    minimap = minimap if options["show_minimap"] else None
    life = Image.new("RGBA", clean.size, (0, 0, 0, 0))
    annotations = Image.new("RGBA", clean.size, (0, 0, 0, 0))
    font, _ = display_font()
    occupied = []
    if minimap is not None:
        title_box = ImageDraw.Draw(annotations).textbbox((0, 0), map_title, font=font)
        inset_width = max(minimap.width, title_box[2]-title_box[0]) + 16
        inset_height = minimap.height + 38
        if clean.width > 10 and clean.height > 10:
            occupied.append([10, 10, min(clean.width, 11+inset_width), min(clean.height, 11+inset_height)])
    raw_geometry, raw_report = render_geometry_overlay(data, bounds, line_width=2)
    occupied.extend(geometry_obstacles(raw_report["records"], clean.size, line_width=2))
    label_entries, drawn, hidden, outside, clipped, unselected = [], [], [], [], [], []
    for record in sorted(entities, key=lambda r: r.order):
        if record.metadata.get("source_hidden") and not show_hidden_life:
            hidden.append(record.label)
            continue
        if not options["show_life"]:
            unselected.append(record.label)
            continue
        sprite = position_sprite(record.frame, record.item, record.order, record.label)
        x, y = sprite.x-bounds[0], sprite.y-bounds[1]
        if not paste_clipped(life, sprite.image, x, y):
            outside.append(record.label)
            continue
        if x < 0 or y < 0 or x+sprite.image.width > life.width or y+sprite.image.height > life.height:
            clipped.append(record.label)
        drawn.append(record.label)
        label_entries.append({**record.metadata, "entity": record.label,
            "ground_anchor": record.metadata.get("ground_anchor", [record.item["x"], record.item["y"]]),
            "pixel_anchor": [record.item["x"]-bounds[0], record.item["y"]-bounds[1]],
            "sprite_rect": [x, y, x+sprite.image.width, y+sprite.image.height]})
    labels = draw_entity_labels(annotations, label_entries if options["show_names"] else [], font_size=16,
                                show_details=monster_details, occupied=occupied)
    # Name plates avoid raw-line rectangles. Their thin leaders may cross a
    # line, so preserve the original yellow sample at that crossing.
    annotations.putalpha(ImageChops.subtract(annotations.getchannel("A"), raw_geometry.getchannel("A")))
    labels["leaders_preserve_geometry"] = True
    body_rects = [[max(0, entry["sprite_rect"][0]), max(0, entry["sprite_rect"][1]),
                   min(clean.width, entry["sprite_rect"][2]), min(clean.height, entry["sprite_rect"][3])]
                  for entry in label_entries]
    geometry, geometry_report = render_geometry_overlay(data, bounds, line_width=2, show_ids=show_ids,
        show_coordinates=show_coordinates,
        occupied=occupied+body_rects+[label["rect"] for label in labels["records"]])
    display = Image.alpha_composite(Image.alpha_composite(Image.alpha_composite(clean, life), geometry), annotations)
    inset = None
    if minimap is not None:
        # The inset uses the exact decoded Canvas pixels, not width/mag.
        draw = ImageDraw.Draw(display)
        title_box = draw.textbbox((0, 0), map_title, font=font)
        width = max(minimap.width, title_box[2]-title_box[0]) + 16
        height = minimap.height + 38
        draw.rounded_rectangle((10, 10, 10+width, 10+height), radius=5,
                               fill=(25, 50, 85, 255), outline=(235, 240, 245, 255), width=1)
        draw.text((18, 15), map_title, font=font, fill=(255, 255, 255, 255))
        paste_clipped(display, minimap.convert("RGBA"), 18, 40)
        inset = {"canvas_size": list(minimap.size), "pixel": [18,40],
                 "display_scale": 1, "title": map_title,
                 "visible_canvas_size": [max(0, min(minimap.width, display.width-18)),
                                         max(0, min(minimap.height, display.height-40))],
                 "clipped": 18+minimap.width > display.width or 40+minimap.height > display.height,
                 "scope": "Original Canvas inset; not a live minimap window"}
    return display, {"life": life, "geometry": geometry, "annotations": annotations}, {
        "selection_mode": "explicit_optional_layers", "display_options": options,
        "geometry": geometry_report, "life_drawn": drawn, "hidden_life_omitted": hidden,
        "life_outside": outside, "life_clipped": clipped, "life_unselected": unselected,
        "labels": labels,
        "minimap_inset": inset,
        "order_assumption": "Separate entity pass over the scene/front; layer orders only within entity pass",
        "scope": "Static map with source-grounded spawns and raw collision overlay; no navigation execution",
    }


def reconstruct(args) -> int:
    try:
        from .map_assets import MapAssets
    except ImportError:  # pragma: no cover - direct script execution
        from map_assets import MapAssets
    map_id = normalize_map_id(args.map_id)
    source, output = Path(args.source).resolve(), Path(args.output).resolve()
    if output == source or source in output.parents:
        raise ValueError("输出目录不能位于客户端 Bundle 目录内")
    if not 1 <= args.scale <= 4 or args.time_ms < 0:
        raise ValueError("scale 必须为 1–4，time-ms 必须非负")
    started = time.monotonic()
    run = output / ("render-" + datetime.now(UTC).astimezone().strftime("%Y%m%d-%H%M%S-%f"))
    run.mkdir(parents=True, exist_ok=False)
    print(f"地图: {map_id}；输出: {run}", flush=True)
    assets = MapAssets(source)
    data = assets.load_map(map_id)
    placed, missing, optional_missing = [], [], []
    counts = {"tiles": 0, "objects": 0, "backgrounds": 0}
    maprender = getattr(args, "maprender", False)
    options = display_options(**{key: getattr(args, key, False) for key in (
        "show_life", "show_names", "show_coordinates", "show_minimap", "monster_details",
        "show_ids", "show_hidden_life")})
    if getattr(args, "hide_coordinates", False):
        options["show_coordinates"] = False
    minimap_image = None
    minimap_record = None
    try:
        minimap_frame = assets.frame(
            f"Map/Map/Map{map_id[0]}/{map_id}", "miniMap/canvas"
        )
        minimap_path = run / f"{map_id}.minimap.png"
        minimap_frame.image.save(minimap_path)
        minimap_image = minimap_frame.image
        minimap_data = data.get("miniMap", {})
        minimap_record = {
            "output": minimap_path.name,
            "output_sha256": sha256_file(minimap_path),
            "canvas_size": list(minimap_frame.image.size),
            "frame": minimap_frame.path,
            "world_size": [minimap_data.get("width"), minimap_data.get("height")],
            "center": [minimap_data.get("centerX"), minimap_data.get("centerY")],
            "magnification": minimap_data.get("mag"),
        }
        print(f"小地图 Canvas: {minimap_frame.image.size}；{minimap_path}", flush=True)
    except Exception as exc:  # noqa: BLE001 - record each asset failure in the partial report
        (missing if maprender and options["show_minimap"] else optional_missing).append(
            {"element": "miniMap/canvas", "error": f"{type(exc).__name__}: {exc}"}
        )
    for layer in range(8):
        layer_data = data.get(str(layer), {})
        for index, item in numeric_items(layer_data.get("tile", {})):
            label = f"layer/{layer}/tile/{index}"
            try:
                tile_set = layer_data["info"]["tS"]
                path = f"{item['u']}/{item['no']}"
                frame = assets.frame(f"Map/Tile/{tile_set}", path, args.time_ms)
                order = (layer, 1, int(frame.node.get("z", 0)), int(item.get("zM", 0)), int(index))
                placed.append(position_sprite(frame, item, order, label))
                counts["tiles"] += 1
            except Exception as exc:  # noqa: BLE001 - keep missing sprite identity and diagnostic
                missing.append({"element": label, "error": f"{type(exc).__name__}: {exc}"})
        for index, item in numeric_items(layer_data.get("obj", {})):
            label = f"layer/{layer}/obj/{index}"
            try:
                path = "/".join(str(item[key]) for key in ("l0", "l1", "l2"))
                frame = assets.frame(f"Map/Obj/{item['oS']}", path, args.time_ms)
                order = (layer, 0, int(item.get("z", 0)), int(item.get("zM", 0)), int(index))
                placed.append(position_sprite(frame, item, order, label))
                counts["objects"] += 1
            except Exception as exc:  # noqa: BLE001 - keep missing sprite identity and diagnostic
                missing.append({"element": label, "error": f"{type(exc).__name__}: {exc}"})
        print(f"图层 {layer}: 累计地砖 {counts['tiles']}、物件 {counts['objects']}", flush=True)
    bounds = map_bounds(data, placed)
    size = (bounds[2] - bounds[0], bounds[3] - bounds[1])
    if size[0] * size[1] * args.scale**2 > 100_000_000:
        raise ValueError(f"渲染尺寸过大: {size} x {args.scale}，请先检查锚点/地图边界")
    no_backgrounds = getattr(args, "no_backgrounds", False)
    background = mosaic(size) if no_backgrounds else Image.new("RGBA", size, (0, 0, 0, 0))
    foreground = Image.new("RGBA", size, (0, 0, 0, 0))
    background_records = []
    for index, item in numeric_items(data.get("back", {})):
        if not item.get("bS") or no_backgrounds:
            continue
        label = f"back/{index}"
        try:
            section = "ani" if item.get("ani") else "back"
            frame = assets.frame(f"Map/Back/{item['bS']}", f"{section}/{item['no']}", args.time_ms)
            target = foreground if item.get("front", 0) else background
            background_records.append(
                draw_background(target, frame, item, bounds, label, args.time_ms)
            )
            counts["backgrounds"] += 1
        except Exception as exc:  # noqa: BLE001 - keep missing background identity and diagnostic
            missing.append({"element": label, "error": f"{type(exc).__name__}: {exc}"})
    scene = Image.new("RGBA", size, (0, 0, 0, 0))
    for sprite in sorted(placed, key=lambda item: item.order):
        paste_clipped(scene, sprite.image, sprite.x - bounds[0], sprite.y - bounds[1])
    combined = Image.alpha_composite(Image.alpha_composite(background, scene), foreground)
    clean_path = run / f"{map_id}.clean.png"
    combined.save(clean_path)
    derived_outputs = [{"kind": "clean", "output": clean_path.name,
                        "output_sha256": sha256_file(clean_path), "size": list(size)}]
    presentation = None
    entities = []
    entity_collection = None
    if maprender:
        entity_missing = []
        if options["show_life"]:
            try:
                from .map_entities import collect_static_entities
            except ImportError:  # pragma: no cover
                from map_entities import collect_static_entities
            entities, entity_missing = collect_static_entities(assets, data, args.time_ms)
        entity_collection = {"mode": "all_source_life" if options["show_life"] else "not_selected", "time_ms": args.time_ms,
                             "missing": entity_missing}
        by_label = {entity.label: entity for entity in entities}
        for issue in entity_missing:
            life_source = issue.get("source_life")
            source_hidden = bool(life_source.get("hide", 0)) if isinstance(life_source, dict) else False
            selected = options["show_life"] and (options["show_hidden_life"] or not source_hidden)
            record = by_label.get(issue["element"])
            required = selected and (issue.get("required", True) or (
                options["show_names"] and record is not None and not record.metadata.get("hide_name")))
            (missing if required else optional_missing).append({**issue, "required": bool(required)})
        map_title = map_id
        if options["show_minimap"]:
            try:
                names = assets.node_root("String/CN/Map")
                title_data = names.get(str(int(map_id)), names.get(map_id, {}))
                map_title = f"{map_id} {title_data['mapName']}"
            except (KeyError, FileNotFoundError, TypeError, ValueError) as exc:
                missing.append({"element": "String/CN/Map", "error": f"{type(exc).__name__}: {exc}"})
        combined, layers, presentation = compose_maprender(combined, data, entities, minimap_image, bounds,
            map_title=map_title, **options)
        if presentation["geometry"]["status"] != "ok":
            missing.append({"element": "geometry_overlay", "error": "Invalid geometry; see presentation.geometry.errors"})
        if presentation["labels"]["status"] != "ok":
            missing.append({"element": "entity_annotations",
                            "error": "Incomplete monster name plates; see presentation.labels"})
        coordinate_labels = presentation["geometry"].get("coordinate_annotations", {})
        if coordinate_labels.get("counts", {}).get("unplaced", 0):
            missing.append({"element": "coordinate_annotations",
                            "error": "Coordinate labels could not fit; see presentation.geometry.coordinate_annotations"})
        for name, layer in layers.items():
            layer_path = run / f"{map_id}.{name}.png"
            layer.save(layer_path)
            derived_outputs.append({"kind": name, "output": layer_path.name,
                                    "output_sha256": sha256_file(layer_path), "size": list(layer.size)})
        counts["life_records"] = len(data.get("life", {}))
        counts["life_collected"] = len(entities)
        counts["life_drawn"] = len(presentation["life_drawn"])
    status = "partial" if missing else "ok"
    suffix = ".partial" if missing else ""
    full_path = run / f"{map_id}{suffix}.png"
    if args.scale != 1:
        combined = combined.resize(
            (size[0] * args.scale, size[1] * args.scale), Image.Resampling.NEAREST
        )
    combined.save(full_path)
    scene.save(run / f"{map_id}.scene.png")
    background.save(run / f"{map_id}.background.png")
    preview = combined.copy()
    preview.thumbnail((1800, 1000), Image.Resampling.LANCZOS)
    preview.save(run / f"{map_id}.preview.png")
    assets.save_used_sprites(run)
    layout_path = run / f"{map_id}.layout.json"
    write_new(layout_path, json_bytes(data, pretty=True))
    report = {
        "status": status,
        "map_id": map_id,
        "source": str(source),
        "map_asset": assets.map_asset,
        "renderer_version": 5,
        "output": full_path.name,
        "output_sha256": sha256_file(full_path),
        "native_size": list(size),
        "scale": args.scale,
        "world_bounds": list(bounds),
        "counts": counts,
        "missing": missing,
        "optional_missing": optional_missing,
        "minimap": minimap_record,
        "clean_scene": {"output": clean_path.name, "output_sha256": sha256_file(clean_path),
                        "native_size": list(size)},
        "derived_outputs": derived_outputs,
        "layout": {"output": layout_path.name, "output_sha256": sha256_file(layout_path)},
        "maprender": maprender,
        "presentation": presentation,
        "entities": [entity.metadata for entity in entities],
        "entity_collection": entity_collection,
        "backgrounds": background_records,
        "assets": assets.report(),
        "assumptions": [
            ("Static life uses validated cy on its registered Foothold; original spawn y remains metadata; "
             "hidden life omitted unless explicitly selected; names and levels are from this client"
             if maprender and options["show_life"] else
             "Entity assets are not collected when life display is disabled; original life remains in saved layout"
             if maprender else "Static scene: NPCs and monsters are not drawn"),
            "Reactor instances and animated portal effects are not drawn",
            "Life is an offline preview pass over the static scene, not observed game positions",
            ("Backgrounds omitted; checkerboard mosaic behind the map" if no_backgrounds else
             "Backgrounds use one fixed reference camera at the map centre with rx/ry parallax"),
            ("Painter order: layer, objects before tiles, z, zM, numeric instance ID; "
             "not verified against live client pixels"),
        ],
        "elapsed_seconds": round(time.monotonic() - started, 2),
    }
    write_new(run / "render-report.json", json_bytes(report, pretty=True))
    if missing:
        for item in missing[:12]:
            print(f"缺失: {item['element']}: {item['error']}", flush=True)
    print(f"完成: {counts}，缺失 {len(missing)}；尺寸 {size}；{full_path}", flush=True)
    return 2 if missing else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="用原始地图图集重建静态高清地图")
    parser.add_argument("--source", default=DEFAULT_SOURCE)
    parser.add_argument("--output", default=str(Path(__file__).resolve().parents[2] / "tools" / "output" / "bundle_parser" / "maps"))
    parser.add_argument("--map-id", default="107000200")
    parser.add_argument("--time-ms", type=int, default=0, help="物件动画取样时间")
    parser.add_argument("--scale", type=int, default=1, help="1为原生像素，2–4为最近邻放大")
    parser.add_argument("--no-backgrounds", action="store_true",
                        help="不画视差背景（含前景背景层），地图底下铺马赛克格")
    parser.add_argument("--maprender", action="store_true",
                        help="原始场景+黄色原始平台线/梯绳；其余展示默认关闭，非实时游戏")
    parser.add_argument("--show-life", action="store_true", help="显示静态贴地怪物/NPC")
    parser.add_argument("--show-names", action="store_true", help="显示等级/名字牌，同时启用静态实体")
    parser.add_argument("--show-minimap", action="store_true", help="显示原始小地图Canvas插图")
    parser.add_argument("--show-ids", action="store_true", help="在maprender碰撞线标注原始ID")
    parser.add_argument("--show-hidden-life", action="store_true", help="显式显示源数据hide=1的静态实体")
    coordinates = parser.add_mutually_exclusive_group()
    coordinates.add_argument("--show-coordinates", action="store_true", help="显示平台/梯绳世界X/Y文字")
    coordinates.add_argument("--hide-coordinates", action="store_true", help="兼容旧命令：显式关闭世界X/Y文字")
    parser.add_argument("--monster-details", action="store_true", help="启用静态实体/名字牌，并增加原始ID及世界X/Y")
    try:
        return reconstruct(parser.parse_args(argv))
    except KeyboardInterrupt:
        print("已中断，客户端文件未修改。", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001 - CLI returns a visible failure without editing sources
        print(f"错误: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
        sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    raise SystemExit(main())
