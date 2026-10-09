"""Pure offline presentation of source-grounded monster and NPC labels."""

from __future__ import annotations

import math
import os
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def display_font(size=16):
    """Select an existing system font, without downloading any font asset."""
    font_root = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    for name in ("msyh.ttc", "arial.ttf"):
        path = font_root / name
        if path.is_file():
            return ImageFont.truetype(str(path), size), str(path)
    return ImageFont.load_default(size=size), "Pillow default"


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    if not math.isfinite(number):
        return None
    return int(number) if number.is_integer() else number


def _point(value):
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        return None
    point = [_number(item) for item in value]
    return point if all(item is not None for item in point) else None


def _rect(value):
    if not isinstance(value, (tuple, list)) or len(value) != 4:
        return None
    numbers = [_number(item) for item in value]
    if any(number is None for number in numbers):
        return None
    left, top, right, bottom = numbers
    if left >= right or top >= bottom:
        return None
    return [math.floor(left), math.floor(top), math.ceil(right), math.ceil(bottom)]


def _overlaps(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _identity(value):
    text = str(value)
    return text.zfill(7) if re.fullmatch(r"[0-9]{1,7}", text) else None


def _nearby_plate(left, top, width, height, canvas, reserved, blockers):
    """Escape long reserved geometry near the anchor before moving far down."""
    initial = [left, top, left+width, top+height]
    if not any(_overlaps(initial, rectangle) for rectangle in reserved):
        return None
    shifts = [0] + [direction*distance for distance in (*range(24, 180, 24), 180)
                    for direction in (-1, 1)]
    candidates = []
    for row in range(4):
        dy = row*(height+2)
        for dx in shifts:
            shifted_left = min(max(0, left+dx), canvas.width-width)
            actual_dx = shifted_left-left
            candidates.append((abs(actual_dx)+dy, dy, abs(actual_dx), actual_dx,
                               shifted_left, top+dy))
    for _, _, _, _, candidate_left, candidate_top in sorted(candidates):
        rectangle = [candidate_left, candidate_top, candidate_left+width, candidate_top+height]
        if candidate_top+height <= canvas.height and not any(
                _overlaps(rectangle, other) for other in blockers):
            return candidate_left, candidate_top
    return None


def draw_entity_labels(image, entries, *, font_size=16, show_details=False, occupied=()):
    """Draw non-overlapping source name plates and return their JSON placement report.

    ``image`` is the caller's RGBA annotation layer. Entries and reserved
    rectangles are never changed. Grounded world coordinates are read from
    ``ground_anchor`` (or ``world_anchor``); pixel coordinates are independent.
    Names, levels and IDs remain source metadata, with no inferred substitutes.
    Plate collisions move a plate down; reserved geometry can also use a
    nearby lateral position, retaining a line to the original feet anchor.
    Lines omit reserved pixels. Labels that cannot fit are reported rather
    than truncated or clipped.
    """
    if type(font_size) is not int or not 1 <= font_size <= 128:
        raise ValueError("font_size must be an integer from 1 to 128")
    if image.mode != "RGBA":
        raise ValueError("annotation image must be RGBA")
    font, font_source = display_font(font_size)
    draw = ImageDraw.Draw(image)
    sources = list(entries)
    reserved = []
    for value in occupied:
        rectangle = _rect(value)
        if rectangle is None:
            raise ValueError("occupied must contain finite nonempty rectangles")
        reserved.append(rectangle)
    blockers = list(reserved)
    blockers.extend(rectangle for source in sources
                    if (rectangle := _rect(source.get("sprite_rect"))) is not None)
    report = {
        "font_size": font_size, "font_source": font_source,
        "show_details": bool(show_details), "occupied": reserved,
        "total": len(sources), "drawn": 0, "hidden": [], "missing_name": [],
        "missing_level": [], "outside": [], "unplaced": [], "records": [],
        "foreground_rgba": [255, 255, 255, 255], "background_rgba": [12, 15, 20, 190],
        "leader_reserved_mask": True,
        "scope": "Source-grounded static names; not live monster state",
    }
    measured = []
    for source in sources:
        entity = source.get("entity", source.get("label"))
        if source.get("hide_name"):
            report["hidden"].append(entity)
            continue
        name = source.get("name")
        if not isinstance(name, str) or not name.strip():
            report["missing_name"].append(entity)
            continue
        anchor = _point(source.get("pixel_anchor"))
        if anchor is None:
            report["unplaced"].append({"entity": entity, "reason": "pixel_anchor_invalid"})
            continue
        if not (0 <= anchor[0] < image.width and 0 <= anchor[1] < image.height):
            report["outside"].append(entity)
            continue
        world = _point(source.get("ground_anchor", source.get("world_anchor")))
        kind = source.get("kind")
        level = _number(source.get("level")) if kind == "mob" else None
        first = name
        if kind == "mob":
            if level is None:
                report["missing_level"].append(entity)
            else:
                first = f"Lv.{level} {name}"
        lines = [first]
        entity_id = _identity(source.get("entity_id", source.get("id")))
        if show_details:
            details = []
            if entity_id is not None:
                details.append(f"ID:{entity_id}")
            if world is not None:
                details.extend((f"X:{world[0]}", f"Y:{world[1]}"))
            if details:
                lines.append(" ".join(details))
        boxes = [draw.textbbox((0, 0), line, font=font) for line in lines]
        row_height = max(font_size, max(box[3]-box[1] for box in boxes)) + 2
        width = max(box[2]-box[0] for box in boxes) + 10
        height = row_height * len(lines) + 6
        if width > image.width or height > image.height:
            report["unplaced"].append({"entity": entity, "reason": "plate_larger_than_canvas"})
            continue
        left = min(max(0, round(anchor[0]-width/2)), image.width-width)
        sprite = _rect(source.get("sprite_rect"))
        desired_top = round(max(anchor[1], sprite[3] if sprite else anchor[1])) + 2
        top = desired_top
        nearby = _nearby_plate(left, top, width, height, image, reserved, blockers)
        if nearby is not None:
            left, top = nearby
        while top + height <= image.height:
            rectangle = [left, top, left+width, top+height]
            collisions = [other for other in blockers if _overlaps(rectangle, other)]
            if not collisions:
                break
            top = max(other[3] for other in collisions) + 2
        else:
            report["unplaced"].append({"entity": entity, "reason": "no_clear_space_below_anchor"})
            continue
        rectangle = [left, top, left+width, top+height]
        centered = left + width/2
        leader = None
        if top != desired_top or abs(centered-anchor[0]) > 1:
            leader = [[round(anchor[0]), round(anchor[1])], [round(centered), top]]
        record = {
            "entity": entity, "kind": kind, "entity_id": entity_id,
            "name": name, "level": level, "text": lines, "rect": rectangle,
            "leader": leader, "world_anchor": world, "pixel_anchor": anchor,
            "source_info": source.get("source_info"), "name_source": source.get("name_source"),
            "ground_source": source.get("ground_source"),
            "placement": "shifted_down" if top != desired_top else (
                "shifted_sideways" if abs(centered-anchor[0]) > 1 else "below_feet"),
        }
        report["records"].append(record)
        measured.append((record, boxes, row_height))
        blockers.append(rectangle)
    # Draw all lines first so a displaced label's line cannot cover earlier text.
    leaders = Image.new("RGBA", image.size)
    leader_draw = ImageDraw.Draw(leaders)
    for record, _, _ in measured:
        if record["leader"] is not None:
            leader_draw.line([tuple(point) for point in record["leader"]],
                             fill=(235, 235, 235, 200), width=1)
    for left, top, right, bottom in reserved:
        leader_draw.rectangle((left, top, right-1, bottom-1), fill=(0, 0, 0, 0))
    image.alpha_composite(leaders)
    for record, boxes, row_height in measured:
        left, top, right, bottom = record["rect"]
        draw.rounded_rectangle((left, top, right-1, bottom-1), radius=2,
                               fill=(12, 15, 20, 190), outline=(180, 180, 180, 160), width=1)
        for row, (line, box) in enumerate(zip(record["text"], boxes, strict=True)):
            text_width = box[2]-box[0]
            draw.text((left+(right-left-text_width)/2-box[0], top+3+row*row_height-box[1]),
                      line, font=font, fill=(255, 255, 255, 255))
    report["drawn"] = len(report["records"])
    report["status"] = "partial" if report["unplaced"] or report["missing_name"] else "ok"
    return report
