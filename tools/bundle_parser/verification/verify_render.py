"""Verify a rendered map independently of its original game installation.

Usage: python tools/verify_render.py RUN_DIR [--source DIR] [--report FILE]
                                      [--check-source-pixels]
"""

from __future__ import annotations

import argparse
import contextlib
import io
import math
import sys
from pathlib import Path
from types import SimpleNamespace

from PIL import Image, ImageChops, ImageDraw

# Direct script execution needs only this tool's local package, never a path
# taken from a render report or an external source installation.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

try:
    from .verify_common import (
        check_bundles,
        check_hash,
        contained_file,
        execute,
        read_json,
        require,
        run_directory,
    )
except ImportError:
    from verify_common import (
        check_bundles,
        check_hash,
        contained_file,
        execute,
        read_json,
        require,
        run_directory,
    )


def dimensions(value, label):
    require(
        isinstance(value, (list, tuple))
        and len(value) == 2
        and all(type(v) is int and v > 0 for v in value),
        f"Invalid dimensions: {label}",
    )
    return tuple(value)


def check_source_pixels(run, report, bundle_paths) -> int:
    # UnityPy is intentionally optional until this original-source check is requested.
    import UnityPy

    candidate_paths = [path for path in bundle_paths if path.name.startswith("spritesheet_")]
    require(bool(candidate_paths), "No recorded spritesheet bundle for pixel comparison")
    environments, textures = {}, {}
    sheets = report["assets"]["sheets"]
    for sprite_path, entry in report["assets"]["sprites"].items():
        matching = [sheet for sheet in sheets if sprite_path.startswith(sheet + "/")]
        require(bool(matching), f"No recorded sprite sheet for {sprite_path}")
        sheet = max(matching, key=len)
        texture_path = f"Assets/WzAssets/SpriteSheet/CN/{sheet}_{entry['page']}.png"
        if texture_path not in textures:
            for bundle_path in candidate_paths:
                if bundle_path not in environments:
                    environments[bundle_path] = UnityPy.load(str(bundle_path))
                env = environments[bundle_path]
                if texture_path in env.container:
                    textures[texture_path] = (
                        env.container[texture_path].deref().read().image.convert("RGBA")
                    )
                    break
            require(texture_path in textures, f"Source texture not found: {texture_path}")
        texture = textures[texture_path]
        rect = entry["rect"]
        x, bottom, width, height = (rect[key] for key in ("x", "y", "width", "height"))
        require(
            all(type(v) is int for v in (x, bottom, width, height))
            and x >= 0
            and bottom >= 0
            and x + width <= texture.width
            and bottom + height <= texture.height,
            f"Sprite rectangle outside texture: {sprite_path}",
        )
        expected = texture.crop(
            (x, texture.height - bottom - height, x + width, texture.height - bottom)
        )
        with Image.open(contained_file(run, entry["exported_png"])) as image:
            require(
                image.size == expected.size
                and image.convert("RGBA").tobytes() == expected.tobytes(),
                f"Source sprite pixels differ: {sprite_path}",
            )
    return len(report["assets"]["sprites"])


def _minimap_presentation(run, report, native_size):
    """Load the recorded Canvas and derive its exact native inset reservation."""
    from tools.bundle_parser.render_map import display_font

    inset = report["presentation"].get("minimap_inset")
    if inset is None:
        return None, [], None
    require(isinstance(inset, dict), "Invalid minimap inset")
    entry = report.get("minimap")
    require(isinstance(entry, dict), "Missing minimap Canvas record")
    path = contained_file(run, entry.get("output"))
    check_hash(path, entry.get("output_sha256"))
    with Image.open(path) as image:
        image.load()
        size = dimensions(entry.get("canvas_size"), "minimap Canvas")
        require(image.format == "PNG" and image.mode == "RGBA" and image.size == size,
                "Minimap PNG format/mode/dimensions mismatch")
        canvas = image.copy()
    title = inset.get("title")
    require(isinstance(title, str), "Invalid minimap title")
    require(inset.get("canvas_size") == list(size) and inset.get("pixel") == [18, 40]
            and inset.get("display_scale") == 1,
            "Minimap inset disagrees with original Canvas")
    require(inset.get("visible_canvas_size") == [
        max(0, min(size[0], native_size[0]-18)), max(0, min(size[1], native_size[1]-40))]
        and inset.get("clipped") == (18+size[0] > native_size[0] or 40+size[1] > native_size[1]),
        "Minimap visible Canvas dimensions disagree with native bounds")
    font, _ = display_font()
    box = ImageDraw.Draw(Image.new("RGBA", (1, 1))).textbbox((0, 0), title, font=font)
    width, height = max(size[0], box[2]-box[0])+16, size[1]+38
    occupied = ([[10, 10, min(native_size[0], 11+width), min(native_size[1], 11+height)]]
                if native_size[0] > 10 and native_size[1] > 10 else [])
    return canvas, occupied, (title, font, width, height)


def _check_v4_annotations(run, report, layout, bounds, native_size, derived, entities):
    """Rebuild labels from source-grounded entities and exported sprite pivots."""
    from tools.bundle_parser.map_annotations import draw_entity_labels
    from tools.bundle_parser.map_entities import _footholds, _grounded_item
    from tools.bundle_parser.map_overlay import (
        geometry_obstacles,
        render_geometry_overlay,
    )
    from tools.bundle_parser.render_map import paste_clipped, position_sprite

    presentation = report["presentation"]
    options = presentation.get("display_options") if report["renderer_version"] == 5 else None
    labels = presentation.get("labels")
    require(isinstance(labels, dict), "Missing v4 annotation presentation")
    require(labels.get("font_size") == 16 and type(labels.get("show_details")) is bool,
            "Invalid v4 label display settings")
    minimap, reserved, inset = _minimap_presentation(run, report, native_size)
    if options is not None:
        require((minimap is not None) == options["show_minimap"],
                "Minimap inset differs from display selection")
        require(labels["show_details"] == options["monster_details"],
                "Monster details differ from display selection")
    raw_geometry, raw_report = render_geometry_overlay(layout, tuple(bounds), line_width=2)
    reserved.extend(list(rect) for rect in geometry_obstacles(raw_report["records"], native_size,
                                                             line_width=2))
    require(labels.get("occupied") == reserved,
            "Annotation occupied bounds differ from minimap and raw source geometry")
    by_label = {f"life/{entity['life_index']}": entity for entity in entities}
    drawn = presentation["life_drawn"]
    hidden = presentation.get("hidden_life_omitted")
    outside = presentation.get("life_outside")
    clipped = presentation.get("life_clipped")
    unselected = presentation.get("life_unselected", []) if options is not None else []
    for name, values in (("hidden_life_omitted", hidden), ("life_outside", outside),
                         ("life_clipped", clipped), ("life_unselected", unselected)):
        require(isinstance(values, list) and all(isinstance(v, str) for v in values)
                and len(set(values)) == len(values) and set(values) <= set(by_label),
                f"Invalid {name} identities")
    groups = [set(values) for values in (drawn, hidden, outside, unselected)]
    require(sum(len(group) for group in groups) == len(set().union(*groups))
            and set().union(*groups) == set(by_label),
            "Life visibility records do not partition source entities")
    require(all(by_label[label].get("source_hidden") is True for label in hidden),
            "Visible source entity falsely omitted as hidden")
    if options is not None:
        expected_hidden = {label for label, entity in by_label.items()
                           if entity["source_hidden"] and not options["show_hidden_life"]}
        require(set(hidden) == expected_hidden
                and set(unselected) == (set(by_label)-expected_hidden if not options["show_life"] else set()),
                "Life visibility differs from display selection")
    footholds, duplicates = _footholds(layout.get("foothold", {}))
    expected_body = Image.new("RGBA", native_size)
    entries, body_rects, expected_clipped = [], [], []
    sprites = report["assets"]["sprites"]
    for label in drawn + outside:
        entity = by_label[label]
        require(type(entity.get("hide_name")) is bool and type(entity.get("source_hidden")) is bool,
                "Invalid entity name/visibility flags")
        path = entity.get("sprite_path")
        require(isinstance(path, str) and path in sprites, "Entity sprite path is not exported")
        asset = sprites[path]
        origin = entity.get("frame_origin")
        require(isinstance(origin, list) and len(origin) == 2
                and all(type(v) in (int, float) and math.isfinite(v) for v in origin)
                and origin == asset.get("origin")
                and entity.get("frame_size") == asset.get("size"),
                "Entity sprite pivot/size differs from exported sprite")
        with Image.open(contained_file(run, asset["exported_png"])) as image:
            frame = SimpleNamespace(image=image.copy(), origin=origin)
        item, _ = _grounded_item(entity["source_life"], footholds, duplicates)
        placed = position_sprite(frame, item, (), label)
        x, y = placed.x-bounds[0], placed.y-bounds[1]
        visible = paste_clipped(expected_body, placed.image, x, y) if label in drawn else (
            x < native_size[0] and y < native_size[1]
            and x+placed.image.width > 0 and y+placed.image.height > 0)
        require(visible == (label in drawn), "Life visibility differs from sprite native bounds")
        if label not in drawn:
            continue
        if x < 0 or y < 0 or x+placed.image.width > native_size[0] or y+placed.image.height > native_size[1]:
            expected_clipped.append(label)
        sprite_rect = [x, y, x+placed.image.width, y+placed.image.height]
        entries.append({**entity, "entity": label,
                        "pixel_anchor": [item["x"]-bounds[0], item["y"]-bounds[1]],
                        "sprite_rect": sprite_rect})
        body_rects.append([max(0, x), max(0, y), min(native_size[0], sprite_rect[2]),
                           min(native_size[1], sprite_rect[3])])
    require(clipped == expected_clipped, "Life clipped records differ from native sprite bounds")
    require(derived["life"].tobytes() == expected_body.tobytes(),
            "Life PNG pixels differ from exported source sprite placements")
    expected_image = Image.new("RGBA", native_size)
    expected = draw_entity_labels(expected_image,
                                  entries if options is None or options["show_names"] else [], font_size=16,
                                  show_details=labels["show_details"], occupied=reserved)
    expected_image.putalpha(ImageChops.subtract(expected_image.getchannel("A"),
                                               raw_geometry.getchannel("A")))
    expected["leaders_preserve_geometry"] = True
    require(labels == expected, "Annotation report differs from source entity labels")
    require(derived["annotations"].tobytes() == expected_image.tobytes(),
            "Annotation PNG pixels differ from source entity labels")
    occupied = reserved + body_rects + [label["rect"] for label in expected["records"]]
    return len(expected["records"]), occupied, minimap, inset


def _check_v5_selection(report, source_life, entities):
    """Check explicit selections and account for unrequested, unavailable assets."""
    presentation = report["presentation"]
    require(presentation.get("selection_mode") == "explicit_optional_layers",
            "Invalid v5 selection mode")
    options = presentation.get("display_options")
    keys = {"show_life", "show_names", "show_coordinates", "show_minimap",
            "monster_details", "show_ids", "show_hidden_life"}
    require(isinstance(options, dict) and set(options) == keys
            and all(type(value) is bool for value in options.values()),
            "Invalid v5 display selection")
    require((not options["monster_details"] or options["show_names"])
            and (not (options["show_names"] or options["show_hidden_life"]) or options["show_life"]),
            "Invalid v5 implied display selection")
    geometry = presentation["geometry"]
    require(geometry.get("show_coordinates", False) is options["show_coordinates"]
            and geometry.get("show_ids") is options["show_ids"],
            "Geometry differs from display selection")
    collection = report.get("entity_collection")
    require(isinstance(collection, dict) and collection.get("mode") in ("all_source_life", "not_selected")
            and type(collection.get("time_ms")) is int and collection["time_ms"] >= 0
            and isinstance(collection.get("missing"), list), "Invalid v5 entity collection")
    optional = report.get("optional_missing")
    require(isinstance(optional, list) and all(isinstance(issue, dict)
            and issue.get("required", False) is False for issue in optional),
            "Invalid v5 optional missing assets")
    if collection["mode"] == "not_selected":
        require(options["show_life"] is False and entities == [] and collection["missing"] == [],
                "not_selected entity collection requires disabled, uncollected life")
        require(not any(str(issue.get("element", "")).startswith("life/") for issue in optional),
                "not_selected entity collection must not claim entity resource diagnostics")
        return set(source_life)
    require(all(type(entity.get("time_ms")) is int
                and entity["time_ms"] == collection["time_ms"] for entity in entities),
            "Entity sample times differ from collection")
    sprites = report["assets"]["sprites"]
    for entity in entities:
        require(type(entity.get("hide_name")) is bool and type(entity.get("source_hidden")) is bool,
                "Invalid entity name/visibility flags")
        path = entity.get("sprite_path")
        require(isinstance(path, str) and path in sprites, "Entity sprite path is not exported")
        asset = sprites[path]
        origin = entity.get("frame_origin")
        require(isinstance(origin, list) and len(origin) == 2
                and all(type(value) in (int, float) and math.isfinite(value) for value in origin)
                and origin == asset.get("origin") and entity.get("frame_size") == asset.get("size"),
                "Entity sprite pivot/size differs from exported sprite")
    by_label = {f"life/{entity['life_index']}": entity for entity in entities}
    unavailable = set()
    for issue in collection["missing"]:
        require(isinstance(issue, dict) and isinstance(issue.get("element"), str)
                and issue["element"].startswith("life/") and type(issue.get("required")) is bool,
                "Invalid v5 entity collection issue")
        index = issue["element"][5:]
        require(index in source_life and issue.get("source_life") == source_life[index],
                "Entity collection source life differs from layout")
        record = by_label.get(issue["element"])
        life = source_life[index]
        source_hidden = bool(life.get("hide", 0)) if isinstance(life, dict) else False
        selected = options["show_life"] and (
            options["show_hidden_life"] or not source_hidden)
        required = selected and (issue["required"] or (
            options["show_names"] and record is not None and not record.get("hide_name")))
        require(not required, "Selected entity assets are missing")
        require({**issue, "required": False} in optional,
                "Optional entity collection issue is missing from diagnostics")
        if issue["required"]:
            require(record is None and index not in unavailable,
                    "Duplicate or collected unavailable entity")
            unavailable.add(index)
        else:
            require(record is not None and issue.get("reason") == "entity_name_missing"
                    and record.get("name") is None,
                    "Entity name issue differs from collected metadata")
    return unavailable


def _check_v4_main(run, report, native_size, derived, minimap=None, inset=None):
    from tools.bundle_parser.render_map import paste_clipped

    expected = derived["clean"]
    if report["maprender"]:
        for kind in ("life", "geometry", "annotations"):
            expected = Image.alpha_composite(expected, derived[kind])
        if minimap is not None:
            title, font, width, height = inset
            draw = ImageDraw.Draw(expected)
            draw.rounded_rectangle((10, 10, 10+width, 10+height), radius=5,
                                   fill=(25, 50, 85, 255), outline=(235, 240, 245, 255), width=1)
            draw.text((18, 15), title, font=font, fill=(255, 255, 255, 255))
            paste_clipped(expected, minimap, 18, 40)
    scale = report.get("scale", 1)
    if scale != 1:
        expected = expected.resize(tuple(value*scale for value in native_size), Image.Resampling.NEAREST)
    with Image.open(contained_file(run, report["output"])) as image:
        require(image.tobytes() == expected.tobytes(),
                "Main PNG composition pixels differ from verified native layers")


def check_v3_artifacts(run, report, native_size, source):
    """Check presentation against saved raw data, rather than hashes alone."""
    try:
        from ..map_entities import _entity_id, _footholds, _grounded_item
        from ..map_overlay import render_geometry_overlay
    except ImportError:  # pragma: no cover - direct command from the project root
        from tools.bundle_parser.map_entities import (
            _entity_id,
            _footholds,
            _grounded_item,
        )
        from tools.bundle_parser.map_overlay import render_geometry_overlay

    version = report["renderer_version"]
    bounds = report.get("world_bounds")
    require(isinstance(bounds, list) and len(bounds) == 4
            and all(type(v) is int for v in bounds), "Invalid native world bounds")
    require((bounds[2] - bounds[0], bounds[3] - bounds[1]) == native_size,
            "Native world bounds differ from native_size")
    layout_entry = report.get("layout")
    require(isinstance(layout_entry, dict), "Missing v3 layout record")
    layout_path = contained_file(run, layout_entry.get("output"))
    check_hash(layout_path, layout_entry.get("output_sha256"))
    layout = read_json(layout_path)
    require(isinstance(layout, dict), "Layout must be an object")

    entries = report.get("derived_outputs")
    require(isinstance(entries, list), "Missing v3 derived output records")
    derived = {}
    for entry in entries:
        require(isinstance(entry, dict), "Invalid derived output record")
        kind = entry.get("kind")
        require(kind in (("clean", "life", "geometry", "annotations") if version >= 4
                         else ("clean", "life", "geometry")) and kind not in derived,
                "Invalid/duplicate derived output kind")
        require(dimensions(entry.get("size"), kind) == native_size,
                f"Derived output size differs from native size: {kind}")
        path = contained_file(run, entry.get("output"))
        check_hash(path, entry.get("output_sha256"))
        with Image.open(path) as image:
            image.load()
            require(image.format == "PNG" and image.mode == "RGBA" and image.size == native_size,
                    f"Derived PNG format/mode/dimensions mismatch: {kind}")
            derived[kind] = image.copy()
    maprender = report.get("maprender")
    require(type(maprender) is bool, "Missing/invalid v3 maprender flag")
    expected_kinds = {"clean", "life", "geometry"} if maprender else {"clean"}
    if maprender and version >= 4:
        expected_kinds.add("annotations")
    require(set(derived) == expected_kinds,
            "Derived output kinds differ from render mode")
    clean_entry = report.get("clean_scene")
    require(isinstance(clean_entry, dict), "Missing v3 clean_scene record")
    clean_record = next(entry for entry in entries if entry["kind"] == "clean")
    require(clean_entry.get("output") == clean_record["output"]
            and clean_entry.get("output_sha256") == clean_record["output_sha256"]
            and dimensions(clean_entry.get("native_size"), "clean_scene") == native_size,
            "Clean scene record disagrees with derived output")

    geometry_count, entities_count, annotation_count = 0, 0, 0
    minimap, inset = None, None
    entities = report.get("entities")
    require(isinstance(entities, list), "Missing/invalid v3 entity records")
    if maprender:
        presentation = report.get("presentation")
        require(isinstance(presentation, dict), "Missing v3 presentation")
        geometry = presentation.get("geometry")
        require(isinstance(geometry, dict) and geometry.get("status") == "ok",
                "Invalid geometry presentation")
        require(geometry.get("world_bounds") == bounds and geometry.get("scale") == 1,
                "Geometry presentation must use native world bounds")
        source_life = layout.get("life", {})
        require(isinstance(source_life, dict), "Layout life must be an object")
        footholds, duplicates = _footholds(layout.get("foothold", {}))
        seen = set()
        for entity in entities:
            require(isinstance(entity, dict), "Invalid entity metadata")
            index = entity.get("life_index")
            require(isinstance(index, str) and index in source_life and index not in seen,
                    "Entity life identity missing or duplicated")
            seen.add(index)
            life = source_life[index]
            require(entity.get("source_life") == life,
                    f"Entity source life differs from layout: {index}")
            require(entity.get("entity_id") == _entity_id(life.get("id"))
                    and entity.get("kind") == {"m": "mob", "n": "npc"}.get(life.get("type")),
                    f"Entity type/ID differs from source life: {index}")
            if version >= 4:
                kind = "Mob" if entity["kind"] == "mob" else "Npc"
                identity = entity["entity_id"]
                require(entity.get("source_hidden") is bool(life.get("hide", 0))
                        and entity.get("source_info") == f"{kind}/{identity}/info"
                        and entity.get("name_source") == f"String/CN/{kind}/{int(identity)}/name",
                        f"Entity source information identity differs from source life: {index}")
            _, expected_ground = _grounded_item(life, footholds, duplicates)
            require(all(entity.get(key) == value for key, value in expected_ground.items()),
                    f"Entity ground anchor differs from validated source cy/fh: {index}")
        unavailable = _check_v5_selection(report, source_life, entities) if version == 5 else set()
        require(seen | unavailable == set(source_life), "Entity records do not cover the saved source life")
        drawn = presentation.get("life_drawn")
        require(isinstance(drawn, list) and all(isinstance(v, str) for v in drawn)
                and len(set(drawn)) == len(drawn)
                and set(drawn) <= {f"life/{index}" for index in seen},
                "Invalid life_drawn identities")
        require(report["counts"].get("life_records") == (len(source_life) if version == 5 else len(entities))
                and report["counts"].get("life_drawn") == len(drawn),
                "Life counts differ from presentation records")
        if version == 5:
            require(report["counts"].get("life_collected") == len(entities),
                    "Collected life count differs from entity metadata")
        entities_count = len(entities)
        geometry_kwargs = {}
        if version >= 4:
            annotation_count, occupied, minimap, inset = _check_v4_annotations(
                run, report, layout, bounds, native_size, derived, entities)
            coordinates = geometry.get("show_coordinates", False)
            require(type(coordinates) is bool, "Invalid geometry coordinate display flag")
            geometry_kwargs = {"show_coordinates": coordinates, "occupied": occupied}
        expected_image, expected_geometry = render_geometry_overlay(
            layout, tuple(bounds), scale=1,
            line_width=geometry.get("line_width_native"), show_ids=geometry.get("show_ids"),
            **geometry_kwargs,
        )
        require(geometry == expected_geometry,
                "Geometry report differs from regenerated raw layout geometry")
        require(derived["geometry"].tobytes() == expected_image.tobytes(),
                "Geometry PNG pixels differ from regenerated raw layout geometry")
        geometry_count = len(expected_geometry["records"])
    else:
        require(entities == [] and report.get("presentation") is None,
                "Scene-only render must not record a life presentation")

    if version >= 4:
        _check_v4_main(run, report, native_size, derived, minimap, inset)
    source_layout_verified, information_source_verified = None, None
    if source:
        try:
            from ..map_assets import MapAssets
        except ImportError:  # pragma: no cover - direct command from project root
            from tools.bundle_parser.map_assets import MapAssets
        # MapAssets prints resource progress; keep this verifier's JSON output portable.
        with contextlib.redirect_stdout(io.StringIO()):
            original_assets = MapAssets(run_directory(source))
            fresh = original_assets.load_map(report["map_id"])
            require(fresh == layout, "Saved layout differs from original Bundle map data")
            if version >= 4 and maprender and not (
                    version == 5 and report["entity_collection"]["mode"] == "not_selected"):
                from tools.bundle_parser.map_entities import collect_static_entities

                times = {entity.get("time_ms") for entity in entities}
                require(all(type(time) is int and time >= 0 for time in times)
                        and len(times) <= 1, "Invalid or mixed entity sample times")
                source_entities, missing = collect_static_entities(
                    original_assets, fresh, (report["entity_collection"]["time_ms"]
                                             if version == 5 else next(iter(times), 0)))
                require(missing == (report["entity_collection"]["missing"] if version == 5 else []),
                        "Original entity information re-extraction has different missing assets")
                original = {entity.metadata["life_index"]: entity.metadata for entity in source_entities}
                require(original == {entity["life_index"]: entity for entity in entities},
                        "Entity information differs from original Bundle monster/NPC data")
                information_source_verified = True
        source_layout_verified = True
    return {
        "derived_outputs_verified": len(derived),
        "layout_verified": True,
        "source_layout_verified": source_layout_verified,
        "geometry_records_verified": geometry_count,
        "entity_ground_anchors_verified": entities_count,
        **({"annotation_records_verified": annotation_count,
            "main_composition_pixels_verified": True,
            "entity_information_source_verified": information_source_verified} if version >= 4 else {}),
    }


def verify(args) -> dict:
    require(
        not args.check_source_pixels or bool(args.source),
        "--check-source-pixels requires --source DIR",
    )
    run = run_directory(args.run_dir)
    report = read_json(contained_file(run, "render-report.json"))
    require(report["status"] == "ok", "Render report status is not ok")
    require(report["missing"] == [], "Render report records missing assets")
    native_size = dimensions(report["native_size"], "native_size")
    scale = report.get("scale", 1)
    require(type(scale) is int and scale >= 1, "Render scale must be a positive integer")
    output = contained_file(run, report["output"])
    check_hash(output, report["output_sha256"])
    with Image.open(output) as image:
        image.load()
        require(image.format == "PNG" and image.mode == "RGBA", "Main output must be an RGBA PNG")
        require(
            image.size == tuple(v * scale for v in native_size),
            "Main PNG dimensions differ from native_size * scale",
        )
        output_size, alpha_range = image.size, image.getchannel("A").getextrema()
    sprites = report["assets"]["sprites"]
    require(isinstance(sprites, dict), "Invalid sprite records")
    if "unique_sprites" in report["assets"]:
        require(len(sprites) == report["assets"]["unique_sprites"], "Unique sprite count mismatch")
    for sprite_path, entry in sprites.items():
        png = contained_file(run, entry["exported_png"])
        check_hash(png, entry["png_sha256"])
        expected_size = dimensions(entry["size"], sprite_path)
        require(
            expected_size
            == dimensions([entry["rect"]["width"], entry["rect"]["height"]], sprite_path),
            f"Sprite size/rectangle mismatch: {sprite_path}",
        )
        with Image.open(png) as image:
            image.load()
            require(
                image.format == "PNG" and image.mode == "RGBA" and image.size == expected_size,
                f"Exported sprite PNG format/mode/dimensions mismatch: {sprite_path}",
            )
    source_paths = check_bundles(args.source, report["assets"]["bundles"]) if args.source else None
    pixel_count = (
        check_source_pixels(run, report, source_paths) if args.check_source_pixels else None
    )
    version = report.get("renderer_version", 2)
    require(type(version) is int and version in (2, 3, 4, 5), "Unsupported renderer version")
    v3_checks = check_v3_artifacts(run, report, native_size, args.source) if version >= 3 else {}
    return {
        "status": "ok",
        "map_id": report["map_id"],
        "native_size": list(native_size),
        "output_size": list(output_size),
        "counts": report["counts"],
        "missing_assets": 0,
        "exported_sprites_verified": len(sprites),
        "sprite_pixel_comparisons": pixel_count,
        "source_bundles_verified": len(source_paths) if source_paths is not None else None,
        "output_alpha_range": list(alpha_range),
        **v3_checks,
        "checks": [
            "Render reports ok with no missing assets",
            "Main PNG dimensions and SHA256 match report",
            "Every exported sprite PNG SHA256 and dimensions match report",
        ] + (["Saved layout and derived PNG hashes/modes/native bounds match",
              "Raw geometry pixels and records regenerated from saved layout",
              "Entity source life and cy/fh ground anchors verified"] if version >= 3 else [])
        + (["Monster label pixels and records regenerated from source-grounded entities",
            "Native main PNG composition pixels verified including annotation layers",
            "World X/Y annotation intervals regenerated from all raw source geometry"]
           if version >= 4 else []),
        "limitations": report.get("assumptions", [])
        + [
            ("Source bundle hashes require --source; original sprite pixel "
             "comparisons require --check-source-pixels."),
            "This check does not establish full-map pixel equivalence with the running client.",
        ],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", help="Render run directory containing render-report.json")
    parser.add_argument(
        "--source", help="Optional original bundle directory; ignores recorded source location"
    )
    parser.add_argument(
        "--report", help="Create a new JSON report; existing files are never overwritten"
    )
    parser.add_argument(
        "--check-source-pixels",
        action="store_true",
        help="Compare exported sprites with original textures (requires --source)",
    )
    return execute(parser.parse_args(argv), verify)


if __name__ == "__main__":
    raise SystemExit(main())
