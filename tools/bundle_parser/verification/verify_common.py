"""Read-only validation helpers shared by the portable verification commands."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path, PureWindowsPath


class VerificationError(ValueError):
    """A recorded claim does not match its artifacts."""


def require(condition, message: str) -> None:
    if not condition:
        raise VerificationError(message)


def run_directory(value) -> Path:
    root = Path(value).resolve()
    require(root.is_dir(), f"Run/source directory does not exist: {root}")
    return root


def contained_file(root: Path, relative: str) -> Path:
    """Accept portable relative paths, rejecting traversal, drives and symlinks out."""
    require(isinstance(relative, str) and bool(relative), "Missing relative file path")
    portable = relative.replace("\\", "/")
    parts = portable.split("/")
    require(
        not portable.startswith("/")
        and not PureWindowsPath(relative).drive
        and all(part not in ("", ".", "..") and ":" not in part for part in parts),
        f"Unsafe relative file path: {relative}",
    )
    target = root.joinpath(*parts).resolve()
    require(target.is_relative_to(root), f"File path escapes run/source directory: {relative}")
    require(target.is_file(), f"Missing file: {target}")
    return target


def read_json(path: Path):
    def invalid_constant(value):
        raise VerificationError(f"Nonstandard JSON number {value} in {path}")

    return json.loads(path.read_bytes(), parse_constant=invalid_constant)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check_hash(path: Path, expected: str) -> None:
    require(
        isinstance(expected, str) and len(expected) == 64,
        f"Missing/invalid recorded SHA256 for {path}",
    )
    require(sha256_file(path) == expected.lower(), f"SHA256 mismatch: {path}")


def check_bundles(source, bundles: list) -> list[Path]:
    """Only an explicit source argument permits reads outside the run directory.

    Older export summaries record absolute source paths. When moved, those map
    to the original basename inside the supplied directory; they are never read.
    """
    root = run_directory(source)
    paths = []
    for bundle in bundles:
        recorded = bundle["file"]
        require(isinstance(recorded, str) and bool(recorded), "Invalid bundle filename")
        portable = recorded.replace("\\", "/")
        relative = (
            portable.rsplit("/", 1)[-1]
            if (portable.startswith("/") or PureWindowsPath(recorded).is_absolute())
            else portable
        )
        path = contained_file(root, relative)
        check_hash(path, bundle["sha256"])
        paths.append(path)
    return paths


def execute(args, verifier: Callable) -> int:
    """Print a result and optionally create a report without overwriting files."""
    try:
        result = verifier(args)
    except Exception as exc:
        result = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
    try:
        if args.report:
            with Path(args.report).open("x", encoding="utf-8") as stream:
                json.dump(result, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
    except Exception as exc:
        result = {"status": "error", "error": f"Cannot create report: {type(exc).__name__}: {exc}"}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "ok" else 1
