"""Original Mob/Npc standing sprites at explicitly grounded static map spawns.

This is Bundle visualization tooling. It does not estimate current life
positions, classify live standing, or alter formal perception/topology rules.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any


@dataclass
class StaticEntity:
    frame: Any
    item: dict
    order: tuple
    label: str
    metadata: dict


class EntityError(ValueError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def _entity_id(value):
    if not re.fullmatch(r"[0-9]{1,7}", str(value)):
        raise EntityError("entity_id_invalid")
    return str(value).zfill(7)


def _number(value, reason):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise EntityError(reason) from exc
    if not math.isfinite(number):
        raise EntityError(reason)
    return number


def _footholds(value):
    result, duplicates = {}, set()

    def visit(node, path):
        if not isinstance(node, dict):
            return
        if all(key in node for key in ("x1", "y1", "x2", "y2")):
            fid = str(int(path.rsplit("/", 1)[-1]))
            if fid in result:
                duplicates.add(fid)
            result[fid] = (node, path)
            return
        for key, child in node.items():
            visit(child, f"{path}/{key}")

    visit(value, "foothold")
    return result, duplicates


def _grounded_item(item, footholds, duplicates):
    x = _number(item.get("x"), "spawn_position_invalid")
    y = _number(item.get("y"), "spawn_position_invalid")
    cy = _number(item.get("cy"), "ground_anchor_invalid")
    fid = str(item.get("fh"))
    if not fid.isdigit():
        raise EntityError("registered_foothold_missing")
    fid = str(int(fid))
    if fid in duplicates:
        raise EntityError("registered_foothold_ambiguous")
    if fid not in footholds:
        raise EntityError("registered_foothold_missing")
    row, path = footholds[fid]
    x1, y1, x2, y2 = (
        _number(row[key], "registered_foothold_invalid")
        for key in ("x1", "y1", "x2", "y2")
    )
    if abs(x2 - x1) < 2:
        raise EntityError("registered_foothold_nonstandable")
    if not min(x1, x2) <= x <= max(x1, x2):
        raise EntityError("spawn_outside_registered_foothold")
    surface = y1 + (y2 - y1) * (x - x1) / (x2 - x1)
    if not math.isclose(cy, surface, rel_tol=0, abs_tol=1e-7):
        raise EntityError("ground_anchor_surface_mismatch")
    f = item.get("f", 0)
    if f not in (0, 1):
        raise EntityError("direction_invalid")
    return {"x": x, "y": cy, "f": int(f)}, {
        "spawn_position": [x, y],
        "ground_anchor": [x, cy],
        "fh": int(fid),
        "ground_source": "life.cy_validated_against_registered_fh",
        "foothold_source": path,
        "registered_surface_y": surface,
        "f": int(f),
    }


def _standing_frame(assets, sheet, time_ms):
    visited, chain = set(), []
    original_info = None
    for _ in range(64):
        if sheet in visited:
            raise EntityError("entity_link_cycle")
        visited.add(sheet)
        chain.append(sheet)
        root = assets.node_root(sheet)
        if not isinstance(root, dict):
            raise EntityError("entity_root_invalid")
        info = root.get("info", {})
        if not isinstance(info, dict):
            raise EntityError("entity_info_invalid")
        if original_info is None:
            original_info = info
        try:
            assets.resolve_node(sheet, "stand")
        except KeyError:
            link = info.get("link")
            if link is None:
                raise EntityError("standing_animation_missing") from None
            # Verified Mob/Npc info.link values are same-kind seven-digit IDs;
            # paths and cross-kind resources are deliberately not inferred.
            sheet = sheet.split("/", 1)[0] + "/" + _entity_id(link)
        else:
            return assets.frame(sheet, "stand", time_ms), original_info, chain
    raise EntityError("entity_link_depth_exceeded")


def collect_static_entities(assets, data, time_ms):
    """Return ``(StaticEntity records, explicit missing-resource records)``.

    Source spawn X/direction and original sprite pivot are preserved. The
    preview's grounded Y is the original life.cy only after strict validation
    against life.fh. Unspecified life.layer uses a declared separate entity
    pass after the eight scene layers. Hidden source instances remain marked.
    Names are optional metadata; unavailable labels are reported explicitly.
    """
    if type(time_ms) is not int or time_ms < 0:
        raise ValueError("time_ms must be a nonnegative integer")
    footholds, duplicates = _footholds(data.get("foothold", {}))
    life = data.get("life", {})
    if not isinstance(life, dict):
        raise TypeError("map life must be a dictionary")
    records, missing = [], []
    items = sorted(
        life.items(),
        key=lambda pair: (
            (0, int(pair[0])) if str(pair[0]).isdigit() else (1, str(pair[0]))
        ),
    )
    for sequence, (index, source) in enumerate(items):
        label, requested = f"life/{index}", None
        try:
            if not isinstance(source, dict):
                raise EntityError("life_instance_invalid")
            kind = {"m": "mob", "n": "npc"}.get(source.get("type"))
            if kind is None:
                raise EntityError("life_type_unsupported")
            entity_id = _entity_id(source.get("id"))
            sheet = ("Mob/" if kind == "mob" else "Npc/") + entity_id
            requested = f"{sheet}/stand"
            placement, geometry = _grounded_item(source, footholds, duplicates)
            frame, info, chain = _standing_frame(assets, sheet, time_ms)
            layer = source.get("layer", 8)
            if type(layer) is not int or not 0 <= layer <= 8:
                raise EntityError("life_layer_invalid")
            metadata = {
                "kind": kind,
                "entity_id": entity_id,
                "life_index": str(index),
                "source_life": dict(source),
                "source_info": f"{sheet}/info",
                "sprite_path": frame.path,
                "frame_origin": list(frame.origin),
                "frame_size": list(frame.image.size),
                "link_chain": chain,
                "animation": "stand",
                "time_ms": time_ms,
                "name": None,
                "level": info.get("level") if kind == "mob" else None,
                "hide_name": bool(info.get("hideName", 0)),
                "source_hidden": bool(source.get("hide", 0)),
                "order_assumption": "explicit_life_layer"
                if "layer" in source
                else "separate_entity_pass_after_scene_layers",
                "position_scope": "grounded_static_spawn_preview_not_live_position",
                **geometry,
            }
            string_sheet = "String/CN/" + ("Mob" if kind == "mob" else "Npc")
            name_path = f"{int(entity_id)}/name"
            metadata["name_source"] = f"{string_sheet}/{name_path}"
            try:
                _, _, name = assets.resolve_node(string_sheet, name_path)
                if not isinstance(name, str) or not name:
                    raise EntityError("entity_name_missing")
                metadata["name"] = name
            except (KeyError, ValueError, TypeError, FileNotFoundError) as exc:
                missing.append(
                    {
                        "element": label,
                        "reason": "entity_name_missing",
                        "required": False,
                        "requested_asset": metadata["name_source"],
                        "source_life": dict(source),
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
            order = (layer, int(frame.node.get("z", 0)), 0, 2, sequence)
            records.append(StaticEntity(frame, placement, order, label, metadata))
        except (
            KeyError,
            ValueError,
            TypeError,
            FileNotFoundError,
            OverflowError,
        ) as exc:
            missing.append(
                {
                    "element": label,
                    "reason": getattr(exc, "reason", "entity_asset_unavailable"),
                    "required": True,
                    "requested_asset": requested,
                    "source_life": dict(source) if isinstance(source, dict) else source,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
    return records, missing
