"""Verify an extraction, without requiring its original game installation.

Usage: python tools/verify_export.py RUN_DIR [--source DIR] [--report FILE]
                                      [--check-vectors]
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import struct
from collections import Counter

try:
    from .verify_common import (
        check_bundles,
        contained_file,
        execute,
        read_json,
        require,
        run_directory,
    )
except ImportError:
    from verify_common import (
        check_bundles,
        contained_file,
        execute,
        read_json,
        require,
        run_directory,
    )


def verify_vectors(raw: bytes, parsed) -> int:
    """Independently read type-14 values as IEEE-754 float32, without the decoder."""
    base = raw.find(b"WZJS", 144, min(len(raw), 4096))
    require(base >= 144, "WZJS signature/index header not found")
    header = struct.unpack_from("<36i", raw, base - 144)
    size = header[35]
    require(size >= 8 and base + size <= len(raw), "Invalid WZJS declared size")
    require(all(value >= 0 for value in header), "Negative WZJS header field")

    def span(offset, length):
        require(
            offset >= 0 and length >= 0 and offset + length <= size,
            f"WZJS range exceeds declared size: {offset}+{length}",
        )
        return memoryview(raw)[base + offset : base + offset + length]

    require(struct.unpack("<i", span(4, 4))[0] == 5, "Only WZJS v5 vectors are supported")
    path_count, path_data, path_indexes = header[29:32]
    offsets = struct.unpack(f"<{path_count + 1}i", span(path_indexes, (path_count + 1) * 4))
    require(
        offsets[0] == 0 and all(a <= b for a, b in zip(offsets, offsets[1:])),
        "Invalid WZJS path offsets",
    )
    require(path_data + offsets[-1] <= path_indexes, "WZJS paths overlap their index")
    paths = [
        bytes(span(path_data + a, b - a)).decode("utf-8") for a, b in zip(offsets, offsets[1:])
    ]
    vectors = span(header[17], header[16] * 8)
    count = 0
    for kind, _, value_index, _, _, _, path_index, _ in struct.iter_unpack(
        "<8i", span(header[1], header[0] * 32)
    ):
        if kind != 14:
            continue
        require(
            0 <= value_index < header[16] and 0 <= path_index < len(paths),
            "Invalid WZJS vector/path index",
        )
        expected = struct.unpack_from("<2f", vectors, value_index * 8)
        value = parsed
        for part in paths[path_index].split("/"):
            require(
                isinstance(value, dict) and part in value,
                f"Vector JSON path not found: {paths[path_index]}",
            )
            value = value[part]
        expected_json = {
            key: v if math.isfinite(v) else {"$type": "nonfinite_float", "value": str(v)}
            for key, v in zip(("x", "y"), expected)
        }
        require(value == expected_json, f"Vector value mismatch: {paths[path_index]}")
        require(
            all(
                not math.isfinite(v) or isinstance(value[key], float)
                for key, v in zip(("x", "y"), expected)
            ),
            f"Vector components must be float32-decoded floats: {paths[path_index]}",
        )
        count += 1
    return count


def verify(args) -> dict:
    run = run_directory(args.run_dir)
    summary = read_json(contained_file(run, "summary.json"))
    require(summary["status"] == "ok", "Extraction summary status is not ok")
    require(summary.get("command", "extract") == "extract", "Scan results are not an extraction")
    counts, statuses, sizes = Counter(), Counter(), Counter()
    vector_nodes = 0
    with contained_file(run, "manifest.jsonl").open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            record = json.loads(line)
            status = record["status"]
            require(status in ("ok", "skipped"), f"Manifest line {line_number} status is {status}")
            statuses[status] += 1
            if status == "skipped":
                continue
            exported = {}
            for kind in ("json", "raw"):
                path = contained_file(run, record[f"{kind}_path"])
                content = path.read_bytes()
                require(
                    hashlib.sha256(content).hexdigest() == record[f"{kind}_sha256"],
                    f"SHA256 mismatch at manifest line {line_number}: {path}",
                )
                if f"{kind}_bytes" in record:
                    require(len(content) == record[f"{kind}_bytes"], f"Byte count mismatch: {path}")
                sizes[kind] += len(content)
                exported[kind] = read_json(path) if kind == "json" else content
            if args.check_vectors and record["format"] == "WZJS":
                vector_nodes += verify_vectors(exported["raw"], exported["json"])
            counts[record["format"]] += 1
    require(statuses["ok"] > 0, "Manifest contains no successfully exported resources")
    if "counts" in summary:
        require(dict(statuses) == summary["counts"], "Manifest status counts differ from summary")
    tables = {}
    for name, count in summary.get("tables", {}).items():
        require(
            isinstance(name, str) and "/" not in name and "\\" not in name,
            f"Invalid table name: {name}",
        )
        path = contained_file(run, f"tables/{name}.csv")
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            require(bool(reader.fieldnames), f"CSV has no header: {path}")
            observed = sum(1 for _ in reader)
        require(observed == count, f"CSV row count mismatch: {name}: {observed} != {count}")
        tables[name] = observed
    source_count = len(check_bundles(args.source, summary["bundles"])) if args.source else None
    return {
        "status": "ok",
        "resource_count": statuses["ok"],
        "skipped_count": statuses["skipped"],
        "formats": dict(counts),
        "bytes": dict(sizes),
        "tables": tables,
        "source_bundles_verified": source_count,
        "vector_nodes_verified_against_raw_float32": vector_nodes if args.check_vectors else None,
        "checks": [
            "Raw and JSON SHA256 match manifest",
            "Exported JSON parses successfully",
            "Manifest status counts match summary when recorded",
            "CSV row counts match summary",
        ],
        "limitations": [
            "Checksums verify consistency with the manifest, not semantic accuracy "
            "of every decoded field.",
            "Original bundles are read only with --source; vector semantics only "
            "with --check-vectors.",
        ],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "run_dir", help="Extraction run directory containing summary.json and manifest.jsonl"
    )
    parser.add_argument(
        "--source",
        help="Optional original bundle directory; ignores old recorded absolute locations",
    )
    parser.add_argument(
        "--report", help="Create a new JSON report; existing files are never overwritten"
    )
    parser.add_argument(
        "--check-vectors",
        action="store_true",
        help="Compare WZJS vectors with independent raw float32 reads",
    )
    return execute(parser.parse_args(argv), verify)


if __name__ == "__main__":
    raise SystemExit(main())
