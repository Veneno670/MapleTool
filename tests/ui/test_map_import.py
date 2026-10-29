"""编辑器按地图 ID 导入：缺高清图时只补 scene，不改原地图数据；ID 校验；完成后自动打开。"""
import json
from pathlib import Path
import shutil
import time

import pytest

from src.mapimport.importer import ensure_map, ensure_mob_templates


ROOT = Path(__file__).resolve().parents[2]
SOURCE_MAP = ROOT / "data" / "maps" / "103010000"


def fake_render(calls):
    def render(map_id, source, out):
        calls.append(map_id)
        shutil.copy(SOURCE_MAP / "scene.png", out / "scene.png")
        return {"file": "scene.png", "world_bounds": [-2920, -85, 1750, 2038]}
    return render


@pytest.fixture
def maps_root(tmp_path):
    out = tmp_path / "maps" / "103010000"
    out.mkdir(parents=True)
    doc = json.loads((SOURCE_MAP / "map.json").read_text(encoding="utf-8"))
    doc.pop("scene", None)
    (out / "map.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return tmp_path / "maps"


def test_existing_map_without_scene_only_gains_scene(maps_root, tmp_path):
    before = json.loads((maps_root / "103010000" / "map.json").read_text(encoding="utf-8"))
    calls = []
    path, done, _ = ensure_map("103010000", tmp_path, maps_root, render=fake_render(calls), mobs=None)
    after = json.loads(path.read_text(encoding="utf-8"))
    assert done == "scene_added" and calls == ["103010000"]
    assert after.pop("scene") == {"file": "scene.png", "world_bounds": [-2920, -85, 1750, 2038]}
    assert after == before
    assert (maps_root / "103010000" / "scene.png").is_file()


def test_complete_map_is_left_untouched(maps_root, tmp_path):
    ensure_map("103010000", tmp_path, maps_root, render=fake_render([]), mobs=None)
    stamp = (maps_root / "103010000" / "map.json").stat().st_mtime_ns
    calls = []
    assert ensure_map("103010000", tmp_path, maps_root, render=fake_render(calls), mobs=None)[1] == "complete"
    assert calls == [] and (maps_root / "103010000" / "map.json").stat().st_mtime_ns == stamp


def test_failed_render_keeps_map_unchanged(maps_root, tmp_path):
    raw = (maps_root / "103010000" / "map.json").read_bytes()
    assert ensure_map("103010000", tmp_path, maps_root, render=lambda *a: None, mobs=None)[1] == "no_scene"
    assert (maps_root / "103010000" / "map.json").read_bytes() == raw


@pytest.mark.parametrize("bad", ["", "abc", "1234567890", "10301 000", "../103"])
def test_rejects_non_numeric_ids(bad, tmp_path):
    with pytest.raises(ValueError, match="地图 ID"):
        ensure_map(bad, tmp_path, tmp_path)


def test_missing_bundle_source_is_reported(tmp_path):
    with pytest.raises(ValueError, match="Bundle"):
        ensure_map("999999999", tmp_path / "missing", tmp_path)


def test_missing_minimap_reports_map_and_leaves_no_directory(tmp_path, monkeypatch):
    import src.mapimport.importer as importer

    class MissingMinimapAssets:
        def __init__(self, source):
            pass

        def load_map(self, map_id):
            return {"miniMap": {}}

        def frame(self, sheet, path):
            raise FileNotFoundError("missing 103000202.wzspritesheet")

    monkeypatch.setattr(importer, "MapAssets", MissingMinimapAssets)
    with pytest.raises(FileNotFoundError, match="103000202.*小地图图集"):
        ensure_map("103000202", tmp_path, tmp_path / "maps", mobs=None)
    assert not (tmp_path / "maps" / "103000202").exists()


def test_short_id_is_zero_padded(maps_root, tmp_path):
    path, _, _ = ensure_map("0103010000"[1:], tmp_path, maps_root, render=fake_render([]), mobs=None)
    assert path.parent.name == "103010000"


def test_editor_imports_by_id_and_opens_map(app, paths, monkeypatch, maps_root):
    import src.mapimport.importer as importer
    from src.ui.render.editor import RenderEditor
    real = importer.ensure_map
    monkeypatch.setattr(importer, "ensure_map_isolated",
                        lambda map_id, maps_root=None: real(map_id, Path("."), maps_root_override, render=fake_render([]), mobs=None))
    maps_root_override = maps_root
    w = RenderEditor(paths)
    w.map_id_edit.setText("103010000")
    w.import_map_id()
    assert not w.import_btn.isEnabled()
    deadline = time.monotonic() + 30
    while w.import_future and time.monotonic() < deadline:
        app.processEvents(); time.sleep(.02)
        w.poll_import()
    assert w.import_btn.isEnabled()
    assert w.bundle is not None and w.bundle.graph.map_id == "103010000"
    assert w.canvas.image is not None
    assert "已补渲染高清图" in w.status.text()
    w.close()


def test_editor_rejects_bad_id_without_starting(app, paths):
    from src.ui.render.editor import RenderEditor
    w = RenderEditor(paths)
    w.map_id_edit.setText("abc")
    w.import_map_id()
    assert w.import_future is None and "地图 ID" in w.status.text()
    w.close()


def test_editor_recovers_from_worker_resource_failure(app, paths, monkeypatch):
    import src.mapimport.importer as importer
    from src.ui.render.editor import RenderEditor

    def fail(*args, **kwargs):
        raise RuntimeError("地图导入进程退出（可能达到 2 GiB 内存上限）")

    monkeypatch.setattr(importer, "ensure_map_isolated", fail)
    window = RenderEditor(paths)
    window.map_id_edit.setText("103000202")
    window.import_btn.click()
    deadline = time.monotonic() + 5
    while window.import_future is not None and time.monotonic() < deadline:
        app.processEvents()
        window.poll_import()
        time.sleep(.01)
    assert window.import_future is None
    assert window.import_btn.isEnabled() and window.map_id_edit.isEnabled()
    assert "导入失败" in window.status.text() and "内存上限" in window.status.text()
    window.close()


def mob_doc(*ids):
    return {"life": [{"type": "m", "id": i} for i in ids] + [{"type": "n", "id": 9000000}]}


def test_missing_mob_templates_are_extracted_once(tmp_path):
    templates = tmp_path / "mobs"
    (templates / "0100101").mkdir(parents=True)
    (templates / "0100101" / "meta.json").write_text("{}", encoding="utf-8")
    calls = []
    def extract(map_id, mob_id, source, root):
        calls.append((map_id, mob_id))
        (root / mob_id).mkdir(parents=True); (root / mob_id / "meta.json").write_text("{}", encoding="utf-8")
    report = ensure_mob_templates("107000400", mob_doc(2130103, "0100101", 5130103), tmp_path, templates, extract)
    assert report == {"added": ["2130103", "5130103"], "failed": {}}
    assert calls == [("107000400", "2130103"), ("107000400", "5130103")]
    assert ensure_mob_templates("107000400", mob_doc(2130103), tmp_path, templates, extract)["added"] == []
    assert len(calls) == 2


def test_one_failed_mob_does_not_block_the_others(tmp_path):
    def extract(map_id, mob_id, source, root):
        if mob_id == "2130103": raise KeyError("Mob/2130103")
    report = ensure_mob_templates("107000400", mob_doc(2130103, 5130103), tmp_path, tmp_path / "mobs", extract)
    assert report["added"] == ["5130103"] and "2130103" in report["failed"]


def test_mob_extraction_reports_missing_bundle(tmp_path):
    report = ensure_mob_templates("107000400", mob_doc(2130103), tmp_path / "missing", tmp_path / "mobs",
                                  lambda *a: pytest.fail("must not extract without a bundle"))
    assert report["added"] == [] and "Bundle" in report["failed"]["2130103"]


def test_ensure_map_also_ensures_mob_templates(maps_root, tmp_path):
    seen = []
    _, _, report = ensure_map("103010000", tmp_path, maps_root, render=fake_render([]),
                              mobs=lambda map_id, doc, source: seen.append(map_id) or {"added": ["x"], "failed": {}})
    assert seen == ["103010000"] and report["added"] == ["x"]
