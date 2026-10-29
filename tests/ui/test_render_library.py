import copy
import json
import time
from pathlib import Path

import pytest

from src.ui.patrol_store import PatrolStore
from src.ui.render.library import RenderLibrary
from src.ui.render.routes import load_bundle


@pytest.fixture(scope="module")
def draft():
    bundle = load_bundle(Path(__file__).resolve().parents[2]/"data/maps/103010000/map.json")
    p = bundle.graph.platforms[50]
    x = (p.x_min+p.x_max)/2
    return {"version":1,"name":"平台路线","map_id":bundle.graph.map_id,"patrol_mode":"single",
            "topology_signature":bundle.signature,
            "platforms":[{"platform_id":50,"pick":[x,p.surface_y_at(x)],"x_range":None}],
            "editor_source":{"version":1,"map_path":str(bundle.path)},
            "preview":{"offline":True,"seconds":-999,"actions":[]}}


def stale(draft, **changes):
    """真正失效的草稿：拓扑变化且点选位置已不在任何平台上，无法按 pick 重新定位。"""
    broken = copy.deepcopy(dict(draft, topology_signature="old", **changes))
    broken["platforms"][0]["pick"] = [99999, 99999]
    return broken


def settle(app, w, predicate, timeout=8):
    until = time.monotonic()+timeout
    while time.monotonic()<until:
        app.processEvents()
        w._poll_render_library()
        if predicate():
            return
        time.sleep(.01)
    assert predicate()


def test_rename_collision_revision_and_recoverable_delete(paths,draft):
    store = PatrolStore(paths)
    store.save(draft)
    rev = store.revision(draft)
    renamed = store.rename(draft["map_id"],draft["name"],"新名称",rev)
    assert renamed["preview"] == draft["preview"]
    assert [r["name"] for r in store.list(draft["map_id"])] == ["新名称"]
    store.save(draft)
    with pytest.raises(ValueError,match="同名"):
        store.rename(draft["map_id"],draft["name"],"新名称",rev)
    changed = dict(draft,preview={"offline":True,"updated":True})
    store.save(changed)
    with pytest.raises(ValueError,match="修改"):
        store.delete(draft["map_id"],draft["name"],rev)
    backup = store.delete(draft["map_id"],"新名称",store.revision(renamed))
    assert json.loads(backup.read_text(encoding="utf-8")) == renamed
    assert store.load(draft["map_id"],draft["name"]) == changed


def test_catalog_reports_corruption_and_lock_preserves_source(paths,draft):
    store=PatrolStore(paths);store.save(draft)
    (store.root/"broken.json").write_text("{}",encoding="utf-8")
    routes,errors=store.catalog()
    assert len(routes)==1 and len(errors)==1
    with store.mutation():
        with pytest.raises(ValueError,match="其他 M7"):
            store.rename(draft["map_id"],draft["name"],"blocked")
    assert store.load(draft["map_id"],draft["name"])==draft


def test_editor_save_protects_conflict_and_deleted_route(paths,draft):
    store=PatrolStore(paths);store.save(draft,protect_existing=True)
    with pytest.raises(ValueError,match="同名"):
        store.save(draft,protect_existing=True)
    revision=store.revision(draft)
    store.save(draft,protect_existing=True,expected_revision=revision)
    store.delete(draft["map_id"],draft["name"],revision)
    with pytest.raises(ValueError,match="删除或重命名"):
        store.save(draft,protect_existing=True,expected_revision=revision)
    assert store.list(draft["map_id"])==[]


def test_failed_rename_archive_rolls_back_new_name(paths,draft,monkeypatch):
    store=PatrolStore(paths);store.save(draft)
    def fail(*args):raise OSError("disk failure")
    monkeypatch.setattr(store,"_archive",fail)
    with pytest.raises(OSError):store.rename(draft["map_id"],draft["name"],"new")
    assert store.load(draft["map_id"],draft["name"])==draft
    assert not store._path(draft["map_id"],"new").exists()


def test_prepare_recalculates_and_rejects_wrong_signature(app,paths,draft):
    library=RenderLibrary(paths);library.store.save(draft)
    route,bundle,plan,image,stamp,warning=library.prepare((draft["map_id"],draft["name"]))
    assert plan.closed and plan.seconds>0 and len(plan.actions)==2
    # 只是签名不同（例如换行符不同的 checkout）：按点选重新定位，仍可使用。
    library.store.save(dict(draft,topology_signature="old"))
    route,bundle,plan,image,stamp,warning=library.prepare((draft["map_id"],draft["name"]))
    assert plan.closed and route["topology_signature"]==bundle.signature and "重新定位" in warning
    # 点选位置也定位不到：拒绝。
    library.store.save(stale(draft))
    with pytest.raises(ValueError,match="无法重新定位"):
        library.prepare((draft["map_id"],draft["name"]))


def test_missing_source_and_map_mismatch(app,paths,draft,tmp_path):
    library=RenderLibrary(paths)
    missing=copy.deepcopy(draft);missing["editor_source"]["map_path"]=str(tmp_path/"missing.json")
    library.store.save(missing)
    with pytest.raises(OSError):library.prepare((draft["map_id"],draft["name"]))
    wrong=dict(draft,map_id="another-map")
    library.store.save(wrong)
    with pytest.raises(ValueError,match="地图 ID"):
        library.prepare((wrong["map_id"],wrong["name"]))


def test_map_changed_during_edit_cannot_be_saved(app,paths,draft,tmp_path):
    from src.ui.render.editor import RenderEditor
    from src.ui.render.routes import generate
    path=tmp_path/"map.json"
    path.write_bytes(Path(draft["editor_source"]["map_path"]).read_bytes())
    editor=RenderEditor(paths,path)
    try:
        editor.group.button(0).setChecked(True);editor.mode_changed();editor.pick(50)
        editor.accept_plan(generate(editor.bundle.graph,[50],editor.bundle.walk_speed,"single"))
        path.write_bytes(path.read_bytes()+b"\n")
        editor.save()
        assert "已变化" in editor.status.text()
        assert editor.store.list(draft["map_id"])==[]
    finally:editor.close()
