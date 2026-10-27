"""Both client sprite-sheet suffixes resolve to the owning bundle."""
from types import SimpleNamespace
import struct

import pytest

from tools.bundle_parser import map_assets


@pytest.mark.parametrize("suffix", [".wzspritesheet", ".asset"])
def test_sprite_sheet_suffix_and_texture_owner(tmp_path, monkeypatch, suffix):
    bundle = tmp_path / "spritesheet_test.bundle"
    bundle.write_bytes(b"bundle")
    sheet = "Map/Map/Map1/103000202"
    path = f"Assets/WzAssets/SpriteSheet/CN/{sheet}{suffix}"
    payload = b"original WZSS payload"
    pointer = SimpleNamespace(deref=lambda: SimpleNamespace(get_raw_data=lambda: payload))
    env = SimpleNamespace(container={path: pointer})
    monkeypatch.setattr(map_assets, "load_bundle", lambda path: env)
    decoded = {"sheet": sheet}

    def decode(raw):
        assert raw == payload
        return decoded

    monkeypatch.setattr(map_assets.wzss, "decode_wzss", decode)
    monkeypatch.setattr(map_assets.wzss, "decode_legacy_sheet", decode)
    assets = map_assets.MapAssets(tmp_path)
    assert assets.load_sheet(sheet) is decoded
    assert assets.sheet_envs[sheet] is env
    assert assets.load_sheet(sheet) is decoded


def legacy_payload(page=0, width=247.0, trailer=(0, 0)):
    def string(value):
        data = value.encode()
        return struct.pack("<i", len(data)) + data + b"\0" * (-len(data) % 4)

    return (b"\0" * 28 + string("103000202") + string("Map/Map/Map1/103000202\0\0")
            + struct.pack("<i", 1) + string("d5890c6f48fe804153ede10d506fc941")
            + string("") + string("") + struct.pack("<i", 1) + string("miniMap/canvas")
            + struct.pack("<i6f", page, 0, 0, width, 79, 123 / 247, 40 / 79)
            + struct.pack("<i", 1) + string("alias") + struct.pack("<i", 0)
            + struct.pack("<2i", *trailer))


def test_legacy_geometry_links_and_crop():
    from PIL import Image
    from tools.bundle_parser import wzss

    decoded = wzss.decode_legacy_sheet(legacy_payload())
    record = wzss.resolve_sprite(decoded, wzss.sprite_key(decoded["sheet"] + "/alias"))
    assert record["rect"] == {"x": 0, "y": 0, "width": 247, "height": 79}
    assert record["origin"] == {"x": 123, "y": 39}
    assert wzss.crop_sprite(Image.new("RGBA", (256, 128)), record).size == (247, 79)


def test_legacy_alias_keeps_its_own_pivot():
    from tools.bundle_parser import wzss
    name = b"shifted"
    raw = (legacy_payload()[:-8] + struct.pack("<ii", 1, len(name)) + name + b"\0"
           + struct.pack("<i2fi", 0, 0.0, 1.0, 0))
    sheet = wzss.decode_legacy_sheet(raw)
    sprite = wzss.resolve_sprite(sheet, wzss.sprite_key(sheet["sheet"] + "/shifted"))
    assert sprite["origin"] == {"x": 0, "y": 0}
    assert sprite["rect"]["width"] == 247


@pytest.mark.parametrize("raw", [legacy_payload()[:-1], legacy_payload(page=1),
                                  legacy_payload(width=float("nan")),
                                  legacy_payload(trailer=(1, 0))])
def test_legacy_rejects_invalid_or_unsupported_data(raw):
    with pytest.raises(map_assets.wzss.WzssError):
        map_assets.wzss.decode_legacy_sheet(raw)
