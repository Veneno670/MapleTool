import json
from types import SimpleNamespace

import pytest
from PIL import Image

from tools.bundle_parser import extract_mob
from scripts.build_mob_templates import build_export


def fake_assets(monkeypatch, nodes):
    class Assets:
        def __init__(self, source):
            self.used = {}

        def load_map(self, map_id):
            pass

        def node_root(self, sheet):
            return nodes[sheet]

        def frame(self, sheet, path):
            assert sheet == "Mob/4130102"
            full = f"{sheet}/{path}"
            image = Image.new("RGBA", (12, 16), (100, 120, 140, 255))
            self.used[full] = image
            return SimpleNamespace(path=full, image=image, origin=(6, 16))

        def save_used_sprites(self, run):
            for path, image in self.used.items():
                dest = run / "sprites" / (path + ".png")
                dest.parent.mkdir(parents=True, exist_ok=True)
                image.save(dest)

        def report(self):
            return {}

    monkeypatch.setattr(extract_mob, "MapAssets", Assets)


def test_linked_mob_exports_referenced_frames_under_original_id(tmp_path, monkeypatch):
    fake_assets(monkeypatch, {
        "Mob/4130104": {"info": {"link": "4130102"}},
        "Mob/4130102": {"stand": {"0": {}}},
    })
    exported = extract_mob.extract(tmp_path, tmp_path / "export", "4130104", "200060000")
    output = build_export(exported, tmp_path / "templates")
    meta = json.loads((output / "meta.json").read_text(encoding="utf-8"))
    assert meta["mob_id"] == "4130104"
    assert meta["frames"][0]["source_path"] == "Mob/4130102/stand/0"
    assert (output / "stand_0.png").is_file()


def test_mob_link_cycle_is_reported(tmp_path, monkeypatch):
    fake_assets(monkeypatch, {
        "Mob/4130104": {"info": {"link": "4130102"}},
        "Mob/4130102": {"info": {"link": "4130104"}},
    })
    with pytest.raises(ValueError, match="循环"):
        extract_mob.extract(tmp_path, tmp_path / "export", "4130104", "200060000")
