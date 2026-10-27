import pytest
from src.ui.patrol_store import PatrolStore, validate_route, signature


def topo(edges=None):
    value = {"platforms": [{"id": 1, "segments": [[0, 0, 100, 0]]}, {"id": 2, "segments": [[0, 100, 100, 100]]}], "ropes": []}
    if edges is not None:
        value["edges"] = edges
    return value


def route(t, mode="multi"):
    return {"version": 1, "map_id": "demo-map", "name": "演示路线", "patrol_mode": mode, "topology_signature": signature(t), "platforms": [{"platform_id": n, "pick": [50, (n-1)*100], "x_range": None} for n in ([1] if mode == "single" else [1,2])]}


def test_closed_directed_route_and_unknown_edges():
    t = topo([[1,2]])
    with pytest.raises(ValueError, match="不可达"):
        validate_route(route(t), t, "demo-map")
    t = topo([[1,2],[2,1]])
    assert validate_route(route(t), t, "demo-map")["verified"]
    t = topo()
    assert not validate_route(route(t), t, "demo-map")["verified"]


def test_store_and_invalid_selection(paths):
    t = topo()
    r = route(t,"single")
    store = PatrolStore(paths)
    store.save(r)
    assert store.load("demo-map", r["name"]) == r
    assert len(store.list("demo-map")) == 1
    for key, value in [("name", "../bad"), ("patrol_mode", "full"), ("platforms", [])]:
        with pytest.raises(ValueError):
            store.save(dict(r, **{key:value}))
    with pytest.raises(ValueError, match="签名"):
        validate_route(dict(r, topology_signature="old"), t, "demo-map")
    r["platforms"][0]["x_range"] = [-1, 101]
    with pytest.raises(ValueError):
        validate_route(r,t,"demo-map")


def test_editor_pick_mode_and_readonly(app, paths):
    from src.ui.demo import DemoBackend
    from src.ui.patrol_editor import PatrolEditor
    b = DemoBackend()
    b.patrol_store = PatrolStore(paths)
    p = PatrolEditor(b)
    p.set_snapshot(b.snapshot())
    p.mode.setCurrentIndex(1)
    p.pick(-600,600)
    assert p.selection.count() == 1
    p.name.setText("单平台")
    p.save()
    assert len(b.list_patrol_routes()) == 1
    p.set_editable(False)
    assert not p.save_btn.isEnabled()
    b.close()


def test_backend_route_rechecks_saved_signature(paths):
    from src.ui.demo import DemoBackend
    b=DemoBackend(); b.patrol_store=PatrolStore(paths)
    snap=b.snapshot()
    r={"version":1,"name":"one","map_id":"demo-map","patrol_mode":"single","topology_signature":signature(snap.topology),"platforms":[{"platform_id":1,"pick":[-600,600],"x_range":None}]}
    b.save_patrol_route(r); b.set_allowed(True); b.start_combat("sweep",1,"one")
    assert b.snapshot().combat["sweep"]["patrol_route"]["name"] == "one"
    b.stop_combat(); b.save_patrol_route(dict(r,topology_signature="changed"))
    with pytest.raises(ValueError): b.start_combat("sweep",2,"one")
    b.close()


def test_route_return_is_displayed_from_backend_state(app,paths):
    from src.ui.demo import DemoBackend
    from src.ui.map_panel import MapPanel
    b=DemoBackend(); b.patrol_store=PatrolStore(paths)
    t=b.snapshot().topology
    r={"version":1,"name":"one","map_id":"demo-map","patrol_mode":"single","topology_signature":signature(t),"platforms":[{"platform_id":1,"pick":[-600,600],"x_range":None}]}
    b.save_patrol_route(r); b.set_allowed(True); b.start_combat("sweep",1,"one")
    b.simulate_patrol_return(True)
    s=b.snapshot(); assert s.combat["sweep"]["patrol_route"]["returning"]
    p=MapPanel(); p.set_snapshot(s); assert "返回" in p.info.text()
    b.simulate_patrol_return(False)
    assert b.snapshot().combat["events"][-1]["type"] == "patrol_rejoined"
    b.close()


def test_default_demo_character_uses_selected_platform(paths):
    from src.ui.demo import DemoBackend
    b=DemoBackend(); b.patrol_store=PatrolStore(paths)
    t=b.snapshot().topology
    r={"version":1,"name":"upper","map_id":"demo-map","patrol_mode":"single","topology_signature":signature(t),"platforms":[{"platform_id":2,"pick":[100,365],"x_range":None}]}
    b.save_patrol_route(r); b.set_allowed(True); b.start_combat("sweep",1,"upper")
    assert b.snapshot().system["pose"]["platform"] == 2
    b.close()
