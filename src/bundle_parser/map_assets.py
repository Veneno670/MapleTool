"""Resolve map WZJS nodes to original WZSS sprites, with source provenance."""

from __future__ import annotations

import hashlib
import gc
import posixpath
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import UnityPy
from PIL import Image

try:
    from . import wzss
    from .maple_bundle import safe_relative, sha256_file
    from .text_json import parse_text_json
    from .wzjs import decode_wzjs
    from .stream_bundle import load_bundle, source_digest
except ImportError:  # pragma: no cover - supports direct script execution
    import wzss
    from maple_bundle import safe_relative, sha256_file
    from text_json import parse_text_json
    from wzjs import decode_wzjs
    from stream_bundle import load_bundle, source_digest


@dataclass
class Frame:
    image: Image.Image
    origin: tuple[float, float]
    node: dict
    path: str


class MapAssets:
    def __init__(self, source: Path):
        self.source = Path(source)
        if not self.source.is_dir():
            raise ValueError(f"Bundle目录不存在: {self.source}")
        self.json_env = None
        self.json_envs: dict[str, Any] = {}
        # A map can reference sheets split across multiple Unity bundles. Keep
        # the owning environment per logical sheet so later texture lookups do
        # not accidentally read only the first bundle discovered.
        self.sheet_envs: dict[str, Any] = {}
        self.map_asset = ""
        self.bundle_info = []
        self.nodes: dict[str, dict] = {}
        self.sheets: dict[str, dict] = {}
        self.textures: dict[tuple[str, int], Image.Image] = OrderedDict()
        self.frames: dict[tuple[str, str, int], Frame] = {}
        self.used: dict[str, dict] = {}
        # Logical sheets share the actual selected bundle owner. Retaining a
        # separate decompressed environment per Mob sheet exhausts memory.
        self.bundle_envs: dict[Path, Any] = {}
        self.bundle_digests: dict[Path, str] = {}
        self.node_sources: dict[str, dict] = {}
        self.bundle_inventory = {}
        self.bundle_stats = {}

    def close(self):
        for env in self.bundle_envs.values():
            owner = getattr(env, "stream_owner", None)
            if owner:
                owner.close()
        self.json_env = None
        self.json_envs.clear()
        self.sheet_envs.clear()
        self.bundle_envs.clear()
        self.textures.clear()
        self.frames.clear()

    def _find_env(self, pattern: str, resource: str | tuple[str, ...]):
        resources = (resource,) if isinstance(resource, str) else resource
        candidates = sorted(self.source.glob(pattern), key=lambda p: p.stat().st_size, reverse=True)
        for path in candidates:
            path = path.resolve()
            stat = path.stat()
            stamp = (stat.st_size, stat.st_mtime_ns)
            if path in self.bundle_stats and stamp != self.bundle_stats[path]:
                raise ValueError(f"Original source bundle changed during rendering: {path.name}")
            if path in self.bundle_inventory and not any(p in self.bundle_inventory[path] for p in resources):
                continue
            env = self.bundle_envs.get(path)
            if env is None:
                env = load_bundle(path)
                self.bundle_inventory[path] = set(env.container)
                self.bundle_stats[path] = stamp
            if any(candidate in env.container for candidate in resources):
                if path not in self.bundle_envs:
                    digest = source_digest(path)
                    after = path.stat()
                    if (after.st_size, after.st_mtime_ns) != stamp:
                        raise ValueError(f"Original source bundle changed during loading: {path.name}")
                    self.bundle_envs[path] = env
                    self.bundle_digests[path] = digest
                    self.bundle_info.append(
                        {"file": path.name, "size": path.stat().st_size, "sha256": digest}
                    )
                    print(f"资源包: {path.name}", flush=True)
                return env
            # UnityPy environments contain cycles. Reclaim a rejected bundle
            # before decompressing the next one, rather than accumulating GBs.
            if path not in self.bundle_envs:
                owner = getattr(env, "stream_owner", None)
                if owner:
                    owner.close()
                del env
                gc.collect()
        raise FileNotFoundError(f"在{pattern}中找不到资源: {resource}")

    def load_map(self, map_id: str) -> dict:
        self.map_asset = f"Assets/WzAssets/Json/Map/Map/Map{map_id[0]}/{map_id}.wzjson"
        self.json_env = self._find_env("json_*.bundle", self.map_asset)
        self.json_envs[self.map_asset] = self.json_env
        return self.node_root(f"Map/Map/Map{map_id[0]}/{map_id}")

    def node_root(self, sheet: str) -> dict:
        if sheet not in self.nodes:
            # The extracted catalog identifies String/CN/{Map,Mob,Npc}.json
            # as TextAssets; their JSON bytes are not binary WZJS objects.
            text_asset = sheet.startswith("String/")
            suffix = "json" if text_asset else "wzjson"
            path = f"Assets/WzAssets/Json/{sheet}.{suffix}"
            env = self.json_envs.get(path)
            if env is None:
                if self.json_env is not None and path in self.json_env.container:
                    env = self.json_env
                else:
                    env = self._find_env("json_*.bundle", path)
                self.json_envs[path] = env
            obj = env.container[path].deref()
            if text_asset:
                if obj.type.name != "TextAsset":
                    raise TypeError(f"Catalog resource is not a TextAsset: {path}")
                script = obj.read().m_Script
                raw = script.encode("utf-8", "surrogateescape") if isinstance(script, str) else bytes(script)
                self.nodes[sheet], notes = parse_text_json(raw)
            else:
                raw = obj.get_raw_data()
                self.nodes[sheet] = decode_wzjs(raw)
                notes = []
            self.node_sources[sheet] = {"asset_path": path, "format": "TextAsset" if text_asset else "WZJS",
                "raw_sha256": hashlib.sha256(raw).hexdigest(), "normalization_notes": notes}
        return self.nodes[sheet]

    def resolve_node(self, sheet: str, path: str) -> tuple[str, str, Any]:
        visited = set()
        for _ in range(64):
            if (sheet, path) in visited:
                raise ValueError(f"循环WZ链接: {sheet}/{path}")
            visited.add((sheet, path))
            node = self.node_root(sheet)
            parts = path.split("/") if path else []
            redirected = False
            for index in range(len(parts) + 1):
                if isinstance(node, dict) and node.get("$type") == "uol":
                    target = posixpath.normpath(
                        "/".join(parts[: max(0, index - 1)] + [str(node["value"])] + parts[index:])
                    )
                    if target.startswith(("../", "/")) or target == "..":
                        raise ValueError(f"越出WZ资源的链接: {sheet}/{path}")
                    path = target
                    redirected = True
                    break
                if index == len(parts):
                    return sheet, path, node
                if not isinstance(node, dict) or parts[index] not in node:
                    raise KeyError(f"WZ节点不存在: {sheet}/{path} (at {parts[index]})")
                node = node[parts[index]]
            if not redirected:
                break
        raise ValueError(f"WZ链接过深: {sheet}/{path}")

    def select_frame(self, sheet: str, path: str, time_ms: int):
        sheet, path, node = self.resolve_node(sheet, path)
        if isinstance(node, dict) and node.get("$type") in ("canvas", "canvas_link"):
            return sheet, path, node
        if not isinstance(node, dict):
            raise TypeError(f"不是画布或动画: {sheet}/{path}")
        frames = []
        for name in sorted((key for key in node if key.isdigit()), key=int):
            resolved = self.resolve_node(sheet, f"{path}/{name}")
            frame_node = resolved[2]
            if isinstance(frame_node, dict) and frame_node.get("$type") in (
                "canvas",
                "canvas_link",
            ):
                delay = max(1, int(frame_node.get("delay", 100)))
                frames.append((resolved, delay))
        if not frames:
            raise ValueError(f"没有可绘制动画帧: {sheet}/{path}")
        elapsed = time_ms % sum(delay for _, delay in frames)
        for resolved, delay in frames:
            if elapsed < delay:
                return resolved
            elapsed -= delay
        raise AssertionError("unreachable frame selection")

    def load_sheet(self, sheet: str) -> dict:
        if sheet not in self.sheets:
            # The client ships both WZSS v5 and legacy inline sprite sheets.
            paths = tuple(f"Assets/WzAssets/SpriteSheet/CN/{sheet}{suffix}"
                          for suffix in (".wzspritesheet", ".asset"))
            env = self.sheet_envs.get(sheet)
            if env is None:
                env = self._find_env("spritesheet_*.bundle", paths)
                self.sheet_envs[sheet] = env
            path = next((p for p in paths if p in env.container), None)
            if path is None:
                raise FileNotFoundError(f"图集索引不存在: {paths}")
            decode = wzss.decode_legacy_sheet if path.endswith(".asset") else wzss.decode_wzss
            self.sheets[sheet] = decode(env.container[path].deref().get_raw_data())
        return self.sheets[sheet]

    def load_texture(self, sheet: str, page: int) -> Image.Image:
        key = sheet, page
        if key not in self.textures:
            if sheet not in self.sheet_envs:
                # Establish the sheet-to-bundle association before resolving
                # the page. This also validates that the index is present.
                self.load_sheet(sheet)
            env = self.sheet_envs[sheet]
            path = f"Assets/WzAssets/SpriteSheet/CN/{sheet}_{page}.png"
            if path not in env.container:
                raise FileNotFoundError(f"纹理页不存在: {path}")
            texture = env.container[path].deref().read()
            if texture.m_Width * texture.m_Height > 16 * 1024 * 1024:
                raise ValueError("Texture exceeds low-memory decode limit (16M pixels)")
            self.textures[key] = texture.image.convert("RGBA")
            while len(self.textures) > 1 and sum(im.width * im.height * 4 for im in self.textures.values()) > 64 * 1024 * 1024:
                self.textures.popitem(last=False)
        self.textures.move_to_end(key)
        return self.textures[key]

    def frame(self, sheet: str, path: str, time_ms: int = 0) -> Frame:
        cache_key = sheet, path, time_ms
        if cache_key in self.frames:
            return self.frames[cache_key]
        resolved_sheet, resolved_path, node = self.select_frame(sheet, path, time_ms)
        index = self.load_sheet(resolved_sheet)
        key = wzss.sprite_key(f"{resolved_sheet}/{resolved_path}")
        record = wzss.resolve_sprite(index, key)
        image = wzss.crop_sprite(self.load_texture(resolved_sheet, record["page"]), record)
        origin_node = node.get("origin", record["origin"])
        origin = float(origin_node["x"]), float(origin_node["y"])
        record_origin = record["origin"]
        # Independent WZJS/WZSS agreement catches erroneous vector decoding
        # and an incorrect path-to-sprite association before any image is drawn.
        # A deduplicated sprite link shares pixels, but its WZJS origin may
        # intentionally differ from the target's pivot (verified in acc2/connect).
        if (
            "linked_from" not in record
            and max(abs(origin[0] - record_origin["x"]), abs(origin[1] - record_origin["y"])) > 0.1
        ):
            raise ValueError(
                "WZJS/WZSS锚点不一致: "
                f"{resolved_sheet}/{resolved_path}: {origin} vs {record_origin}"
            )
        full_path = f"{resolved_sheet}/{resolved_path}"
        frame = Frame(image, origin, node, full_path)
        self.frames[cache_key] = frame
        self.used[full_path] = {
            "key": key,
            "page": record["page"],
            "rect": record["rect"],
            "origin": list(origin),
            "size": list(image.size),
            "shared_pixels_from": record.get("linked_from"),
            "content_hash": record.get("content_hash"),
        }
        return frame

    def save_used_sprites(self, run: Path) -> None:
        saved = set()
        for frame in self.frames.values():
            if frame.path in saved:
                continue
            relative = Path("sprites") / safe_relative(frame.path + ".png")
            destination = run / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("xb") as stream:
                frame.image.save(stream, format="PNG")
            self.used[frame.path]["exported_png"] = relative.as_posix()
            self.used[frame.path]["png_sha256"] = sha256_file(destination)
            saved.add(frame.path)

    def report(self) -> dict:
        return {
            "bundles": self.bundle_info,
            "sheets": list(self.sheets),
            "decoded_texture_pages": len(self.textures),
            "unique_sprites": len(self.used),
            "sprites": self.used,
            "json_nodes": self.node_sources,
        }
