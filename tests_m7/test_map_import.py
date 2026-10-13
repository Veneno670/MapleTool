"""编辑器按地图 ID 导入：缺高清图时只补 scene，不改原地图数据；ID 校验；完成后自动打开。"""
import json
from pathlib import Path
import shutil
import time

import pytest

from scripts.import_map import ensure_map


ROOT = Path(__file__).resolve().parents[1]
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
    path, done = ensure_map("103010000", tmp_path, maps_root, render=fake_render(calls))
    after = json.loads(path.read_text(encoding="utf-8"))
    assert done == "scene_added" and calls == ["103010000"]
    assert after.pop("scene") == {"file": "scene.png", "world_bounds": [-2920, -85, 1750, 2038]}
    assert after == before
    assert (maps_root / "103010000" / "scene.png").is_file()


def test_complete_map_is_left_untouched(maps_root, tmp_path):
    ensure_map("103010000", tmp_path, maps_root, render=fake_render([]))
    stamp = (maps_root / "103010000" / "map.json").stat().st_mtime_ns
    calls = []
    assert ensure_map("103010000", tmp_path, maps_root, render=fake_render(calls))[1] == "complete"
    assert calls == [] and (maps_root / "103010000" / "map.json").stat().st_mtime_ns == stamp


def test_failed_render_keeps_map_unchanged(maps_root, tmp_path):
    raw = (maps_root / "103010000" / "map.json").read_bytes()
    assert ensure_map("103010000", tmp_path, maps_root, render=lambda *a: None)[1] == "no_scene"
    assert (maps_root / "103010000" / "map.json").read_bytes() == raw


@pytest.mark.parametrize("bad", ["", "abc", "1234567890", "10301 000", "../103"])
def test_rejects_non_numeric_ids(bad, tmp_path):
    with pytest.raises(ValueError, match="地图 ID"):
        ensure_map(bad, tmp_path, tmp_path)


def test_missing_bundle_source_is_reported(tmp_path):
    with pytest.raises(ValueError, match="Bundle"):
        ensure_map("999999999", tmp_path / "missing", tmp_path)


def test_short_id_is_zero_padded(maps_root, tmp_path):
    path, _ = ensure_map("0103010000"[1:], tmp_path, maps_root, render=fake_render([]))
    assert path.parent.name == "103010000"


def test_editor_imports_by_id_and_opens_map(app, paths, monkeypatch, maps_root):
    import scripts.import_map as importer
    from m7.render_editor import RenderEditor
    real = importer.ensure_map
    monkeypatch.setattr(importer, "ensure_map",
                        lambda map_id, maps_root=None: real(map_id, Path("."), maps_root_override, render=fake_render([])))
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
    from m7.render_editor import RenderEditor
    w = RenderEditor(paths)
    w.map_id_edit.setText("abc")
    w.import_map_id()
    assert w.import_future is None and "地图 ID" in w.status.text()
    w.close()
