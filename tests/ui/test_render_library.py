import copy
import json
from pathlib import Path

import pytest

from src.ui.patrol_store import PatrolStore
from src.ui.render.library import is_hd, remap_route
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


def test_revision_guards_delete_and_keeps_backup(paths,draft):
    store = PatrolStore(paths)
    store.save(draft)
    rev = store.revision(draft)
    changed = dict(draft,preview={"offline":True,"updated":True})
    store.save(changed)
    with pytest.raises(ValueError,match="修改"):
        store.delete(draft["map_id"],draft["name"],rev)
    backup = store.delete(draft["map_id"],draft["name"],store.revision(changed))
    assert json.loads(backup.read_text(encoding="utf-8")) == changed
    assert store.list(draft["map_id"]) == []


def test_catalog_reports_corruption_and_lock_preserves_source(paths,draft):
    store=PatrolStore(paths);store.save(draft)
    (store.root/"broken.json").write_text("{}",encoding="utf-8")
    routes,errors=store.catalog()
    assert len(routes)==1 and len(errors)==1
    with store.mutation():
        with pytest.raises(ValueError,match="其他 M7"):
            store.save(dict(draft,name="blocked"))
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


def test_remap_keeps_matching_signature_and_relocates_foreign_one(draft):
    bundle=load_bundle(Path(draft["editor_source"]["map_path"]))
    assert remap_route(draft,bundle)==(draft,False)
    # 只是签名不同（例如换行符不同的 checkout）：按点选重新定位，仍可使用。
    route,remapped=remap_route(dict(draft,topology_signature="old"),bundle)
    assert remapped and route["topology_signature"]==bundle.signature
    assert route["platforms"][0]["platform_id"]==50
    # 点选位置也定位不到：拒绝。
    with pytest.raises(ValueError,match="无法重新定位"):
        remap_route(stale(draft),bundle)


def test_is_hd_accepts_console_routes_without_preview(draft):
    assert is_hd(draft)
    assert is_hd({k:v for k,v in draft.items() if k!="preview"})
    assert not is_hd(dict(draft,preview={"offline":False}))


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
