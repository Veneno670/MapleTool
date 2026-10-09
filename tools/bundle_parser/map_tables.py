"""Export useful map geometry/entity CSVs from already decoded WZ JSON.

The decoded JSON remains authoritative. Links are recorded, never resolved.
Each node's complete value is retained in data_json alongside common columns.
"""

from __future__ import annotations

import csv
import json
import re
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from typing import Any

TABLE_FIELDS = {
    "map_info": [
        "map_id",
        "source_json",
        "bgm",
        "returnMap",
        "forcedReturn",
        "fieldLimit",
        "swim",
        "fly",
        "town",
        "hideMinimap",
        "mobRate",
        "VRLeft",
        "VRRight",
        "VRTop",
        "VRBottom",
        "link",
        "data_json",
    ],
    "map_footholds": [
        "map_id",
        "source_json",
        "layer",
        "group",
        "foothold_id",
        "x1",
        "y1",
        "x2",
        "y2",
        "prev",
        "next",
        "piece",
        "force",
        "cantThrough",
        "forbidFallDown",
        "data_json",
    ],
    "map_portals": [
        "map_id",
        "source_json",
        "portal_id",
        "pn",
        "pt",
        "x",
        "y",
        "tm",
        "tn",
        "script",
        "onlyOnce",
        "delay",
        "hRange",
        "vRange",
        "data_json",
    ],
    "map_ladders": [
        "map_id",
        "source_json",
        "ladder_id",
        "l",
        "uf",
        "x",
        "y1",
        "y2",
        "page",
        "data_json",
    ],
    "map_life": [
        "map_id",
        "source_json",
        "life_index",
        "id",
        "type",
        "x",
        "y",
        "cy",
        "fh",
        "rx0",
        "rx1",
        "f",
        "facing",
        "hide",
        "mobTime",
        "team",
        "limitedname",
        "data_json",
    ],
}


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _csv_value(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return _json(value)
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return value


def _members(value: Any, *, where: str) -> Iterator[tuple[str, Any]]:
    if value is None:
        return
    if isinstance(value, dict):
        # An unresolved collection link is one opaque node, not "$type" and
        # "value" child entries. Empty identifiers mark the unknown target IDs.
        if value.get("$type") == "uol" or (
            len(value) == 1 and next(iter(value)) in ("_inlink", "_outlink")
        ):
            yield "", value
        else:
            yield from value.items()
    elif isinstance(value, list):
        yield from ((str(i), member) for i, member in enumerate(value))
    else:
        raise ValueError(f"Expected object/array at {where}, got {type(value).__name__}")


def _row(fields: list[str], base: dict, value: Any, **ids: str) -> dict:
    result = dict(base, **ids)
    if isinstance(value, dict):
        result.update(
            {
                field: _csv_value(value[field])
                for field in fields
                if field not in result and field != "data_json" and field in value
            }
        )
    result["data_json"] = _json(value)
    return result


def export_map_tables(run_dir: Path) -> dict[str, int]:
    """Write UTF-8 BOM CSV tables, returning row counts by table basename.

    Accept Map/Map/Map0/*.json (the observed bundle hierarchy) and equivalent
    Map/Map0/*.json. Only numeric map filenames inside Map<number> are read.
    Existing tables are never overwritten. Syntax/structure errors propagate.
    map_id is the filename stem, preserving its leading zeroes in the CSV.
    """
    run_dir = Path(run_dir)
    map_root = run_dir / "json" / "Map"
    paths = sorted(
        path
        for path in map_root.rglob("*.json")
        if path.is_file()
        and re.fullmatch(r"Map[0-9]+", path.parent.name)
        and re.fullmatch(r"[0-9]+", path.stem)
    )
    counts = {name: 0 for name in TABLE_FIELDS}
    if not paths:
        return counts
    target = run_dir / "tables"
    output_paths = {name: target / f"{name}.csv" for name in TABLE_FIELDS}
    for path in output_paths.values():
        if path.exists():
            raise FileExistsError(f"Refusing to overwrite table: {path}")
    target.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        writers = {}
        for name, fields in TABLE_FIELDS.items():
            stream = stack.enter_context(
                output_paths[name].open("x", encoding="utf-8-sig", newline="")
            )
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writers[name] = writer

        def emit(table: str, base: dict, value: Any, **ids: str) -> None:
            writers[table].writerow(_row(TABLE_FIELDS[table], base, value, **ids))
            counts[table] += 1

        for path in paths:
            with path.open(encoding="utf-8-sig") as stream:
                root = json.load(stream)
            if not isinstance(root, dict):
                raise ValueError(f"Expected map root object: {path}")
            base = {"map_id": path.stem, "source_json": path.relative_to(run_dir).as_posix()}
            emit("map_info", base, root.get("info", {}))
            for section, table, id_field in (
                ("portal", "map_portals", "portal_id"),
                ("ladderRope", "map_ladders", "ladder_id"),
                ("life", "map_life", "life_index"),
            ):
                for key, node in _members(root.get(section), where=f"{path}:{section}"):
                    emit(table, base, node, **{id_field: str(key)})
            for layer, groups in _members(root.get("foothold"), where=f"{path}:foothold"):
                for group, footholds in _members(groups, where=f"{path}:foothold/{layer}"):
                    for key, node in _members(footholds, where=f"{path}:foothold/{layer}/{group}"):
                        emit(
                            "map_footholds",
                            base,
                            node,
                            layer=str(layer),
                            group=str(group),
                            foothold_id=str(key),
                        )
    return counts
