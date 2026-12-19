"""Read-only Unity bundle inventory and MapleStory WZJS/JSON extraction."""

from __future__ import annotations

import argparse
import csv
import gc
import hashlib
import json
import re
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_SOURCE = r"E:\冒险岛online\mxdclassic\Maplestory_Classic_Data\StreamingAssets\aa\w"
DEFAULT_OUTPUT = Path(__file__).resolve().parents[2] / "tools" / "output" / "bundle_parser" / "data"
PREFIX = "Assets/WzAssets/Json/"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_relative(asset_path: str) -> Path:
    """Encode Windows-incompatible names and prevent extraction outside output."""
    normalized = asset_path.replace("\\", "/")
    if normalized.lower().startswith(PREFIX.lower()):
        normalized = normalized[len(PREFIX) :]
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise ValueError(f"资源路径为绝对路径: {asset_path}")
    parts = normalized.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"资源路径含非法目录段: {asset_path}")
    result = []
    for part in parts:
        part = re.sub(r'[%<>:"|?*\x00-\x1f]', lambda m: f"%{ord(m[0]):02X}", part)
        while part.endswith((" ", ".")):
            part = part[:-1] + f"%{ord(part[-1]):02X}"
        if re.match(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", part, re.I):
            part = "%" + f"{ord(part[0]):02X}" + part[1:]
        result.append(part)
    return Path(*result)


def write_new(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(data)


def json_bytes(value, *, pretty=False) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2 if pretty else None) + "\n"
    ).encode("utf-8")


def load_unity():
    try:
        import UnityPy
    except ImportError as exc:
        raise RuntimeError(
            "缺少 UnityPy，请先运行 start.cmd，或 pip install -r requirements.txt"
        ) from exc
    return UnityPy


def bundle_header(path: Path) -> dict:
    from .shield_bundle import SHIELD_MAGIC

    with path.open("rb") as stream:
        head = stream.read(80)
    signature = head.split(b"\0", 1)[0].decode("ascii", "replace")
    if head.startswith(SHIELD_MAGIC):
        signature = "AddressableShield"
    return {
        "signature": signature,
        "header_hex": head[:48].hex(),
        "size": path.stat().st_size,
        "sha256": sha256_file(path),
    }


def allocate_relative(relative: Path, record: dict, seen: set[str]) -> Path:
    key = relative.as_posix().casefold()
    if key not in seen:
        seen.add(key)
        return relative
    suffix = hashlib.sha256(
        f"{record['bundle']}|{record['asset_path']}|{record['path_id']}".encode()
    ).hexdigest()[:12]
    relative = relative.with_name(relative.stem + "__" + suffix + relative.suffix)
    if relative.as_posix().casefold() in seen:
        raise ValueError("资源路径/对象 ID 重复，拒绝覆盖")
    seen.add(relative.as_posix().casefold())
    return relative


def export_object(obj, record: dict, run: Path, seen: set[str], pretty: bool) -> None:
    relative = safe_relative(record["asset_path"])
    # JSON and WZJSON with the same stem must not overwrite one another.
    relative = allocate_relative(relative.with_suffix(".json"), record, seen)
    raw = obj.get_raw_data()
    record["object_sha256"] = hashlib.sha256(raw).hexdigest()
    raw_path = Path("raw") / relative.with_suffix(
        ".wzjson" if obj.type.name == "MonoBehaviour" else ".text"
    )
    if obj.type.name == "TextAsset":
        from .text_json import parse_text_json

        asset = obj.read()
        script = asset.m_Script
        raw = (
            script.encode("utf-8", "surrogateescape") if isinstance(script, str) else bytes(script)
        )
        write_new(run / raw_path, raw)
        record["raw_path"] = raw_path.as_posix()
        record["raw_sha256"] = hashlib.sha256(raw).hexdigest()
        value, warnings = parse_text_json(raw)
        record["format"] = "TextAsset"
        if warnings:
            record["warnings"] = warnings
    elif obj.type.name == "MonoBehaviour":
        from .wzjs import decode_wzjs

        write_new(run / raw_path, raw)
        record["raw_path"] = raw_path.as_posix()
        record["raw_sha256"] = hashlib.sha256(raw).hexdigest()
        value = decode_wzjs(raw)
        record["format"] = "WZJS"
    else:
        record["status"] = "skipped"
        record["reason"] = "非 TextAsset/MonoBehaviour 数据对象"
        return
    encoded = json_bytes(value, pretty=pretty)
    dest = Path("json") / relative
    write_new(run / dest, encoded)
    record.update(
        status="ok",
        json_path=dest.as_posix(),
        json_bytes=len(encoded),
        json_sha256=hashlib.sha256(encoded).hexdigest(),
        root_type=type(value).__name__,
    )
    if isinstance(value, dict):
        record["root_keys"] = list(value)[:24]


def entries(env):
    """Include addressable resources and otherwise unaddressed data objects."""
    seen = set()
    for asset_path, pointer in sorted(env.container.items(), key=lambda pair: pair[0]):
        try:
            obj = pointer.deref()
        except Exception as exc:
            yield asset_path, None, str(exc)
            continue
        seen.add((id(obj.assets_file), obj.path_id))
        yield asset_path, obj, None
    for obj in env.objects:
        if (
            obj.type.name in ("TextAsset", "MonoBehaviour")
            and (id(obj.assets_file), obj.path_id) not in seen
        ):
            yield f"_unmapped/{obj.assets_file.name}/{obj.path_id}", obj, None


def process(args) -> int:
    source = Path(args.source).expanduser().resolve()
    output = Path(args.output).expanduser().resolve()
    if not source.exists():
        raise ValueError(f"源路径不存在: {source}")
    source_dir = source if source.is_dir() else source.parent
    if output == source_dir or source_dir in output.parents:
        raise ValueError("输出目录不能位于源文件目录内，请选择独立目录")
    bundles = [source] if source.is_file() else sorted(source.glob(args.pattern))
    bundles = [path for path in bundles if path.is_file()]
    if not bundles:
        raise ValueError(f"没有找到文件: {source} / {args.pattern}")
    unity = load_unity()
    run = output / (args.command + "-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    run.mkdir(parents=True, exist_ok=False)
    print(f"输出目录: {run}", flush=True)
    started = time.monotonic()
    summary = {
        "source": str(source),
        "run_directory": str(run),
        "command": args.command,
        "pattern": args.pattern,
        "started_utc": datetime.now(UTC).isoformat(),
        "unitypy_version": getattr(unity, "__version__", "unknown"),
        "bundles": [],
        "status": "running",
    }
    counts, categories = Counter(), Counter()
    allocated = set()
    columns = [
        "bundle",
        "asset_path",
        "category",
        "unity_type",
        "path_id",
        "object_bytes",
        "status",
        "format",
        "json_path",
        "raw_path",
        "error",
    ]
    with (
        (run / "manifest.jsonl").open("x", encoding="utf-8") as manifest,
        (run / "catalog.csv").open("x", encoding="utf-8-sig", newline="") as catalog,
    ):
        writer = csv.DictWriter(catalog, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for index, bundle in enumerate(bundles, 1):
            print(f"[{index}/{len(bundles)}] {bundle.name}", flush=True)
            info = {"file": str(bundle), "status": "running"}
            env = None
            try:
                info.update(bundle_header(bundle))
                if info["signature"] not in ("UnityFS", "UnityRaw", "UnityWeb", "AddressableShield"):
                    raise ValueError("不是已识别的 Unity Bundle 文件头；请检查是否自定义封装/加密")
                if info["signature"] in ("UnityFS", "AddressableShield"):
                    from .stream_bundle import load_bundle

                    env = load_bundle(bundle)
                else:
                    env = unity.load(str(bundle))
                info["unity_versions"] = sorted({str(asset.unity_version) for asset in env.assets})
                info["object_types"] = dict(Counter(obj.type.name for obj in env.objects))
                info["assets"] = 0
                info["errors"] = 0
                for asset_path, obj, error in entries(env):
                    record = {"bundle": bundle.name, "asset_path": asset_path}
                    info["assets"] += 1
                    try:
                        if error:
                            raise ValueError(error)
                        record.update(
                            unity_type=obj.type.name,
                            path_id=obj.path_id,
                            object_bytes=obj.byte_size,
                        )
                        record["category"] = safe_relative(asset_path).parts[0]
                        if args.command == "extract":
                            export_object(obj, record, run, allocated, args.pretty)
                        else:
                            record["status"] = "listed"
                        categories[record["category"]] += 1
                    except Exception as exc:
                        record.update(status="error", error=f"{type(exc).__name__}: {exc}")
                        info["errors"] += 1
                        if info["errors"] <= 5:
                            print(f"  解析失败 {asset_path}: {record['error']}", flush=True)
                    counts[record["status"]] += 1
                    manifest.write(json.dumps(record, ensure_ascii=False) + "\n")
                    writer.writerow(record)
                    if info["assets"] % 500 == 0:
                        print(f"  已处理 {info['assets']} 个资源", flush=True)
                        manifest.flush()
                info["status"] = "ok" if not info["errors"] else "partial"
                print(f"  资源 {info['assets']}，失败 {info['errors']}", flush=True)
            except Exception as exc:
                info.update(status="error", error=f"{type(exc).__name__}: {exc}")
                counts["bundle_error"] += 1
                print(f"  Bundle 失败: {info['error']}", flush=True)
            finally:
                summary["bundles"].append(info)
                owner = getattr(env, "stream_owner", None)
                if owner is not None:
                    owner.close()
                env = None
                obj = None
                gc.collect()
                manifest.flush()
                catalog.flush()
    if args.command == "extract":
        try:
            from .map_tables import export_map_tables

            summary["tables"] = export_map_tables(run)
            print(f"地图表: {summary['tables']}", flush=True)
        except Exception as exc:
            counts["table_error"] += 1
            summary["table_error"] = f"{type(exc).__name__}: {exc}"
            print(f"地图表导出失败: {summary['table_error']}", flush=True)
    failed = counts["error"] + counts["bundle_error"] + counts["table_error"]
    summary.update(
        status="partial" if failed else "ok",
        counts=dict(counts),
        categories=dict(sorted(categories.items())),
        elapsed_seconds=round(time.monotonic() - started, 2),
    )
    write_new(run / "summary.json", json_bytes(summary, pretty=True))
    print(f"完成: {dict(counts)}；用时 {summary['elapsed_seconds']} 秒", flush=True)
    print(f"结果: {run}", flush=True)
    return 2 if failed else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="冒险岛 Unity Bundle 数据提取解析器（源文件只读）")
    sub = parser.add_subparsers(dest="command", required=True)
    for command, help_text in (
        ("inspect", "列出资源与来源信息"),
        ("extract", "导出原始数据并解析为 JSON"),
    ):
        child = sub.add_parser(command, help=help_text)
        child.add_argument("--source", default=DEFAULT_SOURCE, help="Bundle 文件或目录")
        child.add_argument(
            "--output", default=str(DEFAULT_OUTPUT), help="输出根目录，每次建立新子目录"
        )
        child.add_argument(
            "--pattern", default="json_*.bundle", help="源目录文件筛选，默认 json_*.bundle"
        )
        child.add_argument("--pretty", action="store_true", help="JSON 缩进排版（增加文件大小）")
    args = parser.parse_args(argv)
    try:
        return process(args)
    except KeyboardInterrupt:
        print("已中断。已完成的文件和 manifest 保留；下次运行使用新目录。", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"错误: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
        sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    raise SystemExit(main())
