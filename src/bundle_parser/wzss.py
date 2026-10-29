"""Decode the observed Unity MonoBehaviour WZSS v5 sprite-sheet format.

Rectangles use Unity's bottom-left coordinates. The decoder has no UnityPy
dependency; ``crop_sprite`` accepts an already decoded Pillow image.
"""

from __future__ import annotations

import hashlib
import math
import struct
import uuid
from typing import Any


class WzssError(ValueError):
    """Malformed or unsupported WZSS data."""


def sprite_key(path: str) -> str:
    """Compute the client's C# ``new Guid(MD5(UTF8(path))).ToString("N")``.

    Use the case-sensitive full logical path, e.g.
    ``Map/Tile/grassySoil/bsc/0``. It contains neither ``.img`` nor a leading
    slash. .NET Guid changes the byte order of the first 4, 2, 2 byte groups;
    ordinary MD5 hexdigest therefore does not match the stored sprite keys.
    """
    return uuid.UUID(bytes_le=hashlib.md5(path.encode("utf-8"), usedforsecurity=False).digest()).hex


class _Reader:
    def __init__(self, raw: bytes):
        self.raw = raw
        self.pos = 28  # GameObject PPtr, enabled/alignment, MonoScript PPtr.
        self.name = self.unity_string()
        self.header = self.read("19i")
        if any(value < 0 for value in self.header):
            raise WzssError("Negative WZSS pool count/offset")
        self.sheet = self.unity_string().rstrip("\0")
        count = self.read("i")[0]
        if not 0 <= count <= (len(raw) - self.pos) // 12:
            raise WzssError("Invalid WZSS texture-reference count")
        self.textures = []
        for page in range(count):
            self.textures.append(
                {
                    "page": page,
                    "guid": self.unity_string(),
                    "subobject_name": self.unity_string(),
                    "subobject_type": self.unity_string(),
                }
            )
        self.size = self.read("i")[0]
        self.base = self.pos
        if self.size < 8 or self.base + self.size > len(raw):
            raise WzssError("WZSS byte-array length exceeds the supplied object")
        if self.raw[self.base : self.base + 4] != b"WZSS":
            raise WzssError("WZSS signature not found at the serialized byte array")
        self.version = self.unpack("i", 4)[0]
        if self.version != 5:
            raise WzssError(f"Unsupported WZSS version {self.version}; expected 5")
        if any(raw[self.base + self.size :]) or len(raw) - self.base - self.size > 3:
            raise WzssError("Unexpected data following WZSS byte array")

    def read(self, fmt: str) -> tuple:
        layout = struct.Struct("<" + fmt)
        if self.pos < 0 or self.pos + layout.size > len(self.raw):
            raise WzssError("Truncated WZSS serialized header")
        result = layout.unpack_from(self.raw, self.pos)
        self.pos += layout.size
        return result

    def unity_string(self) -> str:
        length = self.read("i")[0]
        if length < 0 or self.pos + length > len(self.raw):
            raise WzssError("Invalid WZSS serialized string length")
        try:
            result = self.raw[self.pos : self.pos + length].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise WzssError("Invalid WZSS serialized UTF-8 string") from exc
        self.pos = (self.pos + length + 3) & ~3
        return result

    def span(self, offset: int, size: int) -> memoryview:
        if offset < 0 or size < 0 or offset + size > self.size:
            raise WzssError(f"WZSS range {offset}+{size} exceeds payload {self.size}")
        return memoryview(self.raw)[self.base + offset : self.base + offset + size]

    def unpack(self, fmt: str, offset: int) -> tuple:
        layout = struct.Struct("<" + fmt)
        return layout.unpack(self.span(offset, layout.size))

    def rows(self, count: int, offset: int, fmt: str) -> list[tuple]:
        layout = struct.Struct("<" + fmt)
        return list(layout.iter_unpack(self.span(offset, count * layout.size)))

    def strings(self, count: int, data_at: int, offsets_at: int) -> list[str]:
        offsets = self.unpack(f"{count + 1}i", offsets_at)
        if offsets[0] != 0 or any(a > b for a, b in zip(offsets, offsets[1:])):
            raise WzssError("Invalid WZSS string-pool offsets")
        data = self.span(data_at, offsets[-1])
        try:
            return [bytes(data[a:b]).decode("utf-8") for a, b in zip(offsets, offsets[1:])]
        except UnicodeDecodeError as exc:
            raise WzssError("Invalid WZSS string-pool UTF-8") from exc


def _at(pool: list, index: int, field: str):
    if not 0 <= index < len(pool):
        raise WzssError(f"Invalid {field} index {index}; pool size {len(pool)}")
    return pool[index]


def _pixel(value: float) -> int | float:
    """Remove only float32 roundoff near an integer pixel coordinate."""
    rounded = round(value)
    return rounded if abs(value - rounded) <= 0.001 else value


def decode_wzss(raw: bytes) -> dict[str, Any]:
    """Return ``{sheet, textures, sprites, links, version}``.

    ``sprites`` and ``links`` are keyed by the original 32-character sprite key.
    Sprite records expose ``page``, ``rect`` as ``{x,y,width,height}``, ``pivot``
    and top-left pixel ``origin`` as ``{x,y}``, plus the stored content hash.
    No inferred trim or rotation fields are fabricated. Links preserve the two
    optional strings and point to ``target_key`` when locally resolvable.
    """
    r = _Reader(raw)
    h = r.header
    integers = [row[0] for row in r.rows(h[0], h[1], "i")]
    link_strings = r.strings(h[2], h[3], h[4])
    pivots = r.rows(h[5], h[6], "ff")
    rects = r.rows(h[7], h[8], "4i")
    records = r.rows(h[9], h[10], "5i")
    link_records = r.rows(h[11], h[12], "4i")
    keys = r.strings(h[13], h[14], h[15])
    hashes = r.strings(h[16], h[17], h[18])
    if any(not math.isfinite(v) for pivot in pivots for v in pivot):
        raise WzssError("Nonfinite WZSS sprite pivot")
    if any(x < 0 or y < 0 or w <= 0 or height <= 0 for x, y, w, height in rects):
        raise WzssError("Invalid WZSS sprite rectangle")
    sprites, links, sprite_keys = {}, {}, []
    for key_at, hash_at, texture_at, rect_at, pivot_at in records:
        key = _at(keys, key_at, "sprite key")
        if key in sprites:
            raise WzssError(f"Duplicate WZSS sprite key {key}")
        page = _at(integers, texture_at, "texture integer")
        _at(r.textures, page, "texture page")
        x, y, width, height = _at(rects, rect_at, "rectangle")
        px, py = _at(pivots, pivot_at, "pivot")
        sprites[key] = {
            "key": key,
            "page": page,
            "rect": {"x": x, "y": y, "width": width, "height": height},
            "pivot": {"x": px, "y": py},
            "origin": {"x": _pixel(px * width), "y": _pixel((1 - py) * height)},
            "content_hash": _at(hashes, hash_at, "content hash"),
        }
        sprite_keys.append(key)
    for key_at, string1_at, string2_at, target_at in link_records:
        key = _at(keys, key_at, "link key")
        if key in sprites or key in links:
            raise WzssError(f"Duplicate WZSS link key {key}")
        if target_at < -1:
            raise WzssError(f"Invalid WZSS link target {target_at}")
        links[key] = {
            "key": key,
            "link_string1": None
            if string1_at == -1
            else _at(link_strings, string1_at, "link string 1"),
            "link_string2": None
            if string2_at == -1
            else _at(link_strings, string2_at, "link string 2"),
            "target_key": None if target_at == -1 else _at(sprite_keys, target_at, "link target"),
        }
    return {
        "version": r.version,
        "name": r.name,
        "sheet": r.sheet,
        "textures": r.textures,
        "sprites": sprites,
        "links": links,
        "rect_origin": "bottom-left",
        "payload_bytes": r.size,
    }


class _LegacyReader(_Reader):
    def __init__(self, raw: bytes):
        self.raw, self.pos = raw, 28

    def count(self):
        count = self.read("i")[0]
        if not 0 <= count <= (len(self.raw) - self.pos) // 4:
            raise WzssError("Invalid legacy sprite-sheet count")
        return count


def decode_legacy_sheet(raw: bytes) -> dict[str, Any]:
    """Decode the observed .asset layout: strings, texture refs, inline sprites.

    Unlike WZSS v5, records store relative paths and float Rect/Vector2 values.
    Local aliases can either inherit the target pivot or store their own pivot.
    The final external-link section remains unsupported when nonempty.
    """
    r = _LegacyReader(raw)
    name, sheet = r.unity_string(), r.unity_string().rstrip("\0")
    textures = [{"page": page, "guid": r.unity_string(),
                 "subobject_name": r.unity_string(), "subobject_type": r.unity_string()}
                for page in range(r.count())]
    sprites, links, keys = {}, {}, []
    for _ in range(r.count()):
        path = r.unity_string()
        page, x, y, width, height, px, py = r.read("i6f")
        if not all(math.isfinite(v) for v in (x, y, width, height, px, py)):
            raise WzssError("Nonfinite legacy sprite geometry")
        rect = dict(zip(("x", "y", "width", "height"), map(_pixel, (x, y, width, height))))
        if (not all(isinstance(v, int) for v in rect.values())
                or x < 0 or y < 0 or width <= 0 or height <= 0):
            raise WzssError("Invalid legacy sprite rectangle")
        _at(textures, page, "legacy texture page")
        key = sprite_key(f"{sheet}/{path}")
        if key in sprites:
            raise WzssError("Duplicate legacy sprite path")
        sprites[key] = {"key": key, "page": page, "rect": rect,
                        "pivot": {"x": px, "y": py},
                        "origin": {"x": _pixel(px * width), "y": _pixel((1 - py) * height)},
                        "content_hash": None}
        keys.append(key)
    for _ in range(r.count()):
        key = sprite_key(f"{sheet}/{r.unity_string()}")
        target = _at(keys, r.read("i")[0], "legacy link target")
        if key in sprites or key in links:
            raise WzssError("Duplicate legacy sprite link")
        links[key] = {"key": key, "target_key": target,
                      "link_string1": None, "link_string2": None}
    for _ in range(r.count()):
        key = sprite_key(f"{sheet}/{r.unity_string()}")
        target_index, px, py = r.read("i2f")
        target = _at(keys, target_index, "legacy pivot link target")
        if key in sprites or key in links or not all(math.isfinite(v) for v in (px, py)):
            raise WzssError("Invalid legacy pivot link")
        rect = sprites[target]["rect"]
        links[key] = {"key": key, "target_key": target, "link_string1": None, "link_string2": None,
                      "pivot": {"x": px, "y": py},
                      "origin": {"x": _pixel(px * rect["width"]), "y": _pixel((1 - py) * rect["height"])}}
    if r.read("i")[0] != 0 or r.pos != len(raw):
        raise WzssError("Unsupported legacy sprite-sheet trailing sections")
    return {"version": "legacy", "name": name, "sheet": sheet, "textures": textures,
            "sprites": sprites, "links": links, "rect_origin": "bottom-left",
            "payload_bytes": len(raw)}


def resolve_sprite(sheet: dict, key: str) -> dict:
    """Resolve a stored sprite key, including WZSS local deduplication links.

    Unresolved external links raise WzssError with their preserved strings;
    callers may resolve those using WZJS canvas/UOL metadata. For a linked
    record, ``origin`` belongs to the shared target sprite. Its WZJS caller
    may have a different origin: renderers must prefer the caller's WZJS
    origin when available rather than reusing the target's pivot blindly.
    """
    if key in sheet["sprites"]:
        return sheet["sprites"][key]
    link = sheet["links"].get(key)
    if link is None:
        raise KeyError(f"Sprite key {key} not found in {sheet['sheet']}")
    target = link["target_key"]
    if target is None:
        raise WzssError(f"External sprite link in {sheet['sheet']}: {link}")
    result = dict(sheet["sprites"][target])
    result.update(key=key, linked_from=target)
    if "pivot" in link:
        result.update(pivot=link["pivot"], origin=link["origin"])
    return result


def crop_sprite(texture, record: dict):
    """Crop a UnityPy/Pillow texture into an upright, original-pixel RGBA image."""
    rect = record["rect"]
    x, y, width, height = (rect[k] for k in ("x", "y", "width", "height"))
    if any(not isinstance(v, int) for v in (x, y, width, height)):
        raise WzssError("Sprite rectangle must contain integer pixels")
    if (
        x < 0
        or y < 0
        or width <= 0
        or height <= 0
        or x + width > texture.width
        or y + height > texture.height
    ):
        raise WzssError(f"Sprite rectangle {rect} is outside texture {texture.size}")
    top = texture.height - y - height
    return texture.crop((x, top, x + width, top + height)).convert("RGBA")
