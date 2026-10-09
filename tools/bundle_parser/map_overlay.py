"""Draw decoded WZ collision geometry without interpreting route connectivity.

This auxiliary renderer preserves raw foothold and ladderRope identities. Its
optional coordinate labels combine exact collinear intervals only for display;
it does not merge topology, exclude walls, snap coordinates, or create A* edges.
World coordinates have the same origin and downward Y axis as render_map.
"""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Any

from PIL import Image, ImageDraw, ImageFont

try:
    from .map_tables import _members
except ImportError:  # pragma: no cover - direct render_map script execution
    from map_tables import _members


YELLOW = (255, 255, 0, 255)


def _coordinate_font(size: int):
    """Use existing Windows fonts; never download or add a dependency."""
    for path in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/arial.ttf"):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # pragma: no cover - older Pillow fallback
        return ImageFont.load_default()


def _json_number(value: Fraction):
    return int(value) if value.denominator == 1 else float(value)


def _coordinate_text(points):
    def number(value):
        return str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)

    x1, y1, x2, y2 = map(number, points)
    if points[1] == points[3]:
        return f"X:{x1}→{x2} Y:{y1}"
    if points[0] == points[2]:
        return f"X:{x1} Y:{y1}→{y2}"
    return f"XY:({x1},{y1})→({x2},{y2})"


def _label_intervals(records):
    """Join exact overlapping/touching intervals without changing raw records.

    Fractions deliberately avoid slope tolerances: nearby surfaces must retain
    separate coordinates, and groups/layers never acquire implied connectivity.
    Ladder/rope identities remain separate even when their axes coincide.
    """
    groups = {}
    for index, record in enumerate(records):
        x1, y1, x2, y2 = map(Fraction, record["world_endpoints"])
        vertical = x1 == x2
        if vertical:
            start, end = sorted(((y1, (x1, y1)), (y2, (x2, y2))))
            line = ("vertical", x1)
        else:
            start, end = sorted(((x1, (x1, y1)), (x2, (x2, y2))))
            slope = (y2 - y1) / (x2 - x1)
            line = ("slope", slope, y1 - slope * x1)
        identity = ((record["layer"], record["group"]) if record["kind"] == "foothold"
                    else (record["source_path"],))
        groups.setdefault((record["kind"], identity, line), []).append(
            {"start": start, "end": end, "sources": [(index, record)]})

    intervals = []
    for segments in groups.values():
        merged = None
        for segment in sorted(segments, key=lambda item: (item["start"][0], item["end"][0])):
            if merged is None or segment["start"][0] > merged["end"][0]:
                if merged is not None:
                    intervals.append(merged)
                merged = dict(segment)
                merged["sources"] = list(segment["sources"])
            else:
                merged["sources"].extend(segment["sources"])
                if segment["end"][0] > merged["end"][0]:
                    merged["end"] = segment["end"]
        if merged is not None:
            intervals.append(merged)
    return sorted(intervals, key=lambda item: min(index for index, _ in item["sources"]))


def _intersects(first, second, padding=0):
    return not (first[2] + padding <= second[0] or second[2] + padding <= first[0]
                or first[3] + padding <= second[1] or second[3] + padding <= first[1])


def geometry_obstacles(records, size, line_width=2, scale=1):
    """Return clipped, half-open conservative boxes for visible raw strokes.

    ``records`` come from render_geometry_overlay and already contain scaled
    pixel endpoints. Only stroke width needs scaling. The extra pixel margin
    covers Pillow's endpoint/rasterization rounding for diagonal and thick
    lines. These display obstacles do not alter geometry or caller records.
    """
    if (len(size) != 2 or any(isinstance(v, bool) or not isinstance(v, int) or v < 1 for v in size)
            or isinstance(line_width, bool) or not isinstance(line_width, int) or not 1 <= line_width <= 16
            or isinstance(scale, bool) or not isinstance(scale, int) or not 1 <= scale <= 4):
        raise ValueError("Geometry obstacles require positive canvas size and valid stroke options")
    width, height = size
    padding = (line_width * scale) // 2 + 1
    boxes = []
    for record in records:
        if not record.get("drawn"):
            continue
        points = record.get("pixel_endpoints")
        if (not isinstance(points, (tuple, list)) or len(points) != 4
                or any(isinstance(v, bool) or not isinstance(v, int) for v in points)):
            raise ValueError("Drawn geometry records require four integer pixel endpoints")
        x1, y1, x2, y2 = points
        rect = (max(0, min(x1, x2) - padding), max(0, min(y1, y2) - padding),
                min(width, max(x1, x2) + padding + 1), min(height, max(y1, y2) + padding + 1))
        if rect[0] < rect[2] and rect[1] < rect[3]:
            boxes.append(rect)
    return boxes


def _place_coordinate_label(anchor, size, canvas_size, occupied, scale):
    """Find a deterministic nearby rectangle; never cover reserved rectangles."""
    label_width, label_height = size
    width, height = canvas_size
    if label_width > width or label_height > height:
        return None, "label_exceeds_canvas"
    ax, ay = anchor
    gap = 8 * scale
    step = max(24 * scale, label_height + 6 * scale)
    # Preserve nearby placements before widening the search for crowded maps.
    # Both passes have a hard point-to-plate leader length bound.
    for radius, horizontal_limit, row_count in ((180, 168, 7), (240, 360, 10)):
        candidates = []
        offsets = (0, *[sign * amount * scale for amount in range(24, horizontal_limit + 1, 24)
                        for sign in (-1, 1)])
        for dx in offsets:
            for row in range(row_count):
                for above in (True, False):
                    dy = -label_height - gap - row * step if above else gap + row * step
                    left = max(0, min(width - label_width, round(ax - label_width / 2 + dx)))
                    top = max(0, min(height - label_height, round(ay + dy)))
                    rect = (left, top, left + label_width, top + label_height)
                    tip = (max(left, min(rect[2] - 1, ax)), max(top, min(rect[3] - 1, ay)))
                    distance_squared = (tip[0] - ax) ** 2 + (tip[1] - ay) ** 2
                    if distance_squared > (radius * scale) ** 2:
                        continue
                    if left <= ax < rect[2] and top <= ay < rect[3]:
                        continue
                    candidates.append((distance_squared, not above, row, abs(dx), dx, rect))
        for _, _, _, _, _, rect in sorted(candidates):
            if not any(_intersects(rect, other, 3 * scale) for other in occupied):
                return rect, None
    return None, "no_nearby_free_rect"


def _draw_coordinate_labels(image, records, bounds, clip_bounds, scale, occupied, line_width):
    draw = ImageDraw.Draw(image)
    font = _coordinate_font(16 * scale)
    # Plates must not cover any raw collision stroke. Keep this internal list
    # separate so the audit report preserves the caller's original exclusions.
    obstacles = list(occupied) + geometry_obstacles(records, image.size, line_width, scale)
    annotations = []
    plates = []
    counts = {"intervals": 0, "drawn": 0, "unplaced": 0, "outside": 0}
    left, top, _, _ = bounds
    for interval in _label_intervals(records):
        sources = [record for _, record in sorted(interval["sources"])]
        first = sources[0]
        points = [_json_number(value) for value in (*interval["start"][1], *interval["end"][1])]
        visible = _clip_segment(points, clip_bounds)
        label = {"kind": first["kind"], "source_paths": [r["source_path"] for r in sources],
                 "original_world_endpoints": [list(r["world_endpoints"]) for r in sources],
                 "world_endpoints": points, "visible_world_endpoints": list(visible) if visible else None,
                 "world_anchor": None, "pixel_anchor": None, "text": _coordinate_text(points),
                 "text_rect": None, "leader": None, "visible": False, "reason": None}
        for key in ("layer", "group", "ladder_id"):
            if key in first:
                label[key] = first[key]
        counts["intervals"] += 1
        if visible is None:
            label["reason"] = "outside_viewport"
            counts["outside"] += 1
        else:
            anchor = [(visible[0] + visible[2]) / 2, (visible[1] + visible[3]) / 2]
            pixel_anchor = [round((anchor[0] - left) * scale), round((anchor[1] - top) * scale)]
            label["world_anchor"], label["pixel_anchor"] = anchor, pixel_anchor
            bbox = draw.textbbox((0, 0), label["text"], font=font)
            size = (bbox[2] - bbox[0] + 8 * scale, bbox[3] - bbox[1] + 6 * scale)
            rect, reason = _place_coordinate_label(pixel_anchor, size, image.size, obstacles, scale)
            if rect is None:
                label["reason"] = reason
                counts["unplaced"] += 1
            else:
                tip = [max(rect[0], min(rect[2] - 1, pixel_anchor[0])),
                       max(rect[1], min(rect[3] - 1, pixel_anchor[1]))]
                label.update({"visible": True, "text_rect": list(rect), "leader": [pixel_anchor, tip]})
                plates.append((label, bbox))
                obstacles.append(rect)
                counts["drawn"] += 1
        annotations.append(label)
    # Complete placement first, then draw every leader below every plate. A
    # later leader can no longer slice previously rendered label text.
    for label, _ in plates:
        start, end = label["leader"]
        draw.line((*start, *end), fill=YELLOW, width=scale)
    for label, bbox in plates:
        rect = label["text_rect"]
        draw.rounded_rectangle((rect[0], rect[1], rect[2] - 1, rect[3] - 1),
                               radius=3 * scale, fill=(10, 16, 26, 230), outline=YELLOW, width=scale)
        draw.text((rect[0] + 4 * scale - bbox[0], rect[1] + 3 * scale - bbox[1]),
                  label["text"], font=font, fill=YELLOW)
    return {"font_size_native": 16, "occupied": [list(rect) for rect in occupied],
            "counts": counts, "records": annotations,
            "scope": "Display-only exact collinear intervals; original world coordinates; no topology or reachability proof"}


def _coordinate(value: Any, field: str) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{field} must be a finite number")
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite:
        raise ValueError(f"{field} must be a finite number")
    return value


def _clip_segment(points, bounds):
    """Liang–Barsky clipping, using exact ratios before bounded pixel conversion.

    Fraction avoids overflow or catastrophic cancellation when valid finite
    source endpoints are far outside the output. Pillow receives only bounded
    pixel coordinates, never the original potentially huge world coordinates.
    """
    x1, y1, x2, y2 = map(Fraction, points)
    left, top, right, bottom = map(Fraction, bounds)
    dx, dy = x2 - x1, y2 - y1
    low, high = Fraction(0), Fraction(1)
    for p, q in ((-dx, x1 - left), (dx, right - x1),
                 (-dy, y1 - top), (dy, bottom - y1)):
        if not p:
            if q < 0:
                return None
            continue
        ratio = q / p
        if p < 0:
            low = max(low, ratio)
        else:
            high = min(high, ratio)
        if low > high:
            return None
    return tuple(float(value) for value in (
        x1 + low * dx, y1 + low * dy, x1 + high * dx, y1 + high * dy
    ))


def render_geometry_overlay(
    data: dict,
    bounds: tuple[int, int, int, int],
    *,
    scale: int = 1,
    line_width: int = 2,
    show_ids: bool = False,
    show_coordinates: bool = False,
    occupied=(),
    max_pixels: int = 100_000_000,
) -> tuple[Image.Image, dict]:
    """Return a transparent RGBA raw-geometry layer and JSON-safe audit report.

    ``bounds`` are native world (left, top, right, bottom), with right/bottom
    exclusive as in render_map. ``scale`` scales both positions and strokes.
    Invalid geometry is recorded and skipped; malformed bounds/options fail
    before allocating an image. The decoded source object is never changed.
    """
    if not isinstance(data, dict):
        raise TypeError("Map root must be an object")
    if len(bounds) != 4 or any(isinstance(v, bool) or not isinstance(v, int) for v in bounds):
        raise ValueError("World bounds must contain four integers")
    left, top, right, bottom = bounds
    if right <= left or bottom <= top:
        raise ValueError("World bounds must have positive width and height")
    if isinstance(scale, bool) or not isinstance(scale, int) or not 1 <= scale <= 4:
        raise ValueError("scale must be an integer from 1 to 4")
    if isinstance(line_width, bool) or not isinstance(line_width, int) or not 1 <= line_width <= 16:
        raise ValueError("line_width must be an integer from 1 to 16")
    if isinstance(max_pixels, bool) or not isinstance(max_pixels, int) or max_pixels < 1:
        raise ValueError("max_pixels must be a positive integer")
    if not isinstance(show_ids, bool):
        raise TypeError("show_ids must be a boolean")
    if not isinstance(show_coordinates, bool):
        raise TypeError("show_coordinates must be a boolean")
    try:
        reserved = [tuple(rect) for rect in occupied]
    except TypeError as exc:
        raise TypeError("occupied must contain pixel rectangles") from exc
    for rect in reserved:
        if (len(rect) != 4 or any(isinstance(v, bool) or not isinstance(v, int) for v in rect)
                or rect[2] <= rect[0] or rect[3] <= rect[1]):
            raise ValueError("occupied must contain positive integer pixel rectangles")
    width, height = (right - left) * scale, (bottom - top) * scale
    if width * height > max_pixels or max(width, height) > 2_147_483_647:
        raise ValueError("Geometry overlay exceeds pixel safety limit")
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    records, errors = [], []
    counts = {"footholds": 0, "ladderRopes": 0, "drawn": 0,
              "clipped": 0, "outside": 0, "invalid": 0}
    # The exclusive map bounds describe pixel cells. Their final drawable
    # sample is at the last pixel's world coordinate, including at scale > 1.
    clip_bounds = (left, top, Fraction(right) - Fraction(1, scale),
                   Fraction(bottom) - Fraction(1, scale))

    def error(where: str, exc: Exception, identity: dict | None = None):
        counts["invalid"] += 1
        errors.append({"source_path": where, **(identity or {}), "error": str(exc)})

    def members(value, where):
        try:
            return list(_members(value, where=where))
        except ValueError as exc:
            error(where, exc)
            return []

    def emit(node, identity, kind, where):
        counts[kind] += 1
        try:
            if not isinstance(node, dict):
                raise TypeError("Geometry node must be an object")
            if kind == "footholds":
                points = tuple(_coordinate(node.get(key), key) for key in ("x1", "y1", "x2", "y2"))
            else:
                x, y1, y2 = (_coordinate(node.get(key), key) for key in ("x", "y1", "y2"))
                points = (x, y1, x, y2)
            clipped = _clip_segment(points, clip_bounds)
            record = {**identity, "kind": "foothold", "source_path": where, "world_endpoints": list(points),
                      "visible_world_endpoints": list(clipped) if clipped else None,
                      "drawn": clipped is not None}
            if kind == "ladderRopes":
                # Only explicit l=1 / l=0 classify the raw node. Unknown flags
                # are preserved without inventing a rope or ladder type.
                record["kind"] = "ladder" if node.get("l") == 1 else "rope" if node.get("l") == 0 else "ladderRope"
                record["l"] = node.get("l") if isinstance(node.get("l"), (int, bool)) else None
            if clipped is None:
                counts["outside"] += 1
            else:
                pixels = tuple(round((value - (left if i % 2 == 0 else top)) * scale)
                               for i, value in enumerate(clipped))
                pixels = tuple(max(0, min(width - 1 if i % 2 == 0 else height - 1, value))
                               for i, value in enumerate(pixels))
                record["pixel_endpoints"] = list(pixels)
                record["clipped"] = any(a != b for a, b in zip(points, clipped))
                counts["clipped"] += int(record["clipped"])
                draw.line(pixels, fill=YELLOW, width=line_width * scale)
                if show_ids:
                    label = (f"FH {identity['layer']}/{identity['group']}/{identity['foothold_id']}"
                             if kind == "footholds" else f"LR {identity['ladder_id']}")
                    draw.text((pixels[0] + 3 * scale, pixels[1] + 3 * scale), label,
                              fill=YELLOW, stroke_width=1, stroke_fill=(0, 0, 0, 255))
                counts["drawn"] += 1
            records.append(record)
        except (ValueError, OverflowError, TypeError) as exc:
            error(where, exc, identity)

    for layer, groups in members(data.get("foothold"), "foothold"):
        for group, footholds in members(groups, f"foothold/{layer}"):
            for fid, node in members(footholds, f"foothold/{layer}/{group}"):
                emit(node, {"layer": str(layer), "group": str(group), "foothold_id": str(fid)},
                     "footholds", f"foothold/{layer}/{group}/{fid}")
    for lid, node in members(data.get("ladderRope"), "ladderRope"):
        emit(node, {"ladder_id": str(lid)}, "ladderRopes", f"ladderRope/{lid}")
    report = {
        "status": "partial" if errors else "ok",
        "world_bounds": list(bounds), "size": list(image.size), "scale": scale,
        "line_width_native": line_width, "show_ids": show_ids, "color_rgba": list(YELLOW),
        "counts": counts, "records": records, "errors": errors,
        "scope": "Raw decoded foothold and ladderRope geometry; no reachability interpretation",
    }
    if show_coordinates:
        report["show_coordinates"] = True
        report["coordinate_annotations"] = _draw_coordinate_labels(
            image, records, bounds, clip_bounds, scale, reserved, line_width)
    return image, report
