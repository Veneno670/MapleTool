from pathlib import Path
import time
import pytest

from src.topology.model import Edge, Foothold, Platform, TopologyGraph
from m7.render_routes import generate, surface_points, load_bundle, endpoint_path


def platform(pid, y=0):
    return Platform(pid, [Foothold(pid, 0, 0, 0, y, 100, y, 0, 0)])


def graph(edges=()):
    return TopologyGraph("test", {1: platform(1), 2: platform(2, 100), 3: platform(3, 200)}, [], [], list(edges))


def edge(eid, source, target, cost=1, land=20):
    return Edge(eid, source, target, "jump", "right", (80, 80), (land, land), cost)


def test_final_walk_is_priced_before_path_selection():
    g = graph([edge(1, 1, 2, 1, 0), edge(2, 1, 2, 2, 100)])
    plan = endpoint_path(g, 1, 80, 2, 100, 10)
    assert plan.steps[0].edge.id == 2
    assert plan.total_time == 2
    assert len(g.edges) == 2  # virtual terminal must not mutate source graph


def test_closure_is_a_real_directed_leg():
    g = graph([edge(1, 1, 2), edge(2, 2, 3)])
    plan = generate(g, [1, 2, 3], 100)
    assert not plan.closed and "末段闭环" in plan.error
    g.edges.append(edge(3, 3, 1))
    plan = generate(g, [1, 2, 3], 100)
    assert plan.closed
    assert plan.actions[-1].target == 1
    assert plan.actions[-1].points[-1] == (20, 0)
    assert any(a.closure and a.edge_id == 3 for a in plan.actions)
    assert [a.source for a in plan.actions if a.kind == "sweep"] == [1, 2, 3]


def test_single_sweep_and_slopes():
    p = Platform(1, [Foothold(1, 0, 0, 0, 0, 50, 20, 0, 2), Foothold(2, 0, 0, 50, 20, 100, 0, 1, 0)])
    g = TopologyGraph("single", {1:p}, [], [])
    plan = generate(g, [1], 100, "single")
    assert plan.closed and len(plan.actions) == 2
    assert plan.seconds == pytest.approx(1.2)
    assert plan.actions[0].points == ((20,8), (50,20), (80,8))
    assert surface_points(p, 80,20) == ((80,8),(50,20),(20,8))


def test_walk_off_preview_accounts_for_trigger_outside_surface():
    g = graph([Edge(1,1,2,"walk_off","right",(104,104),(20,20),.5), edge(2,2,1)])
    plan = generate(g,[1,2],100)
    fall = next(a for a in plan.actions if a.kind == "walk_off")
    assert plan.closed
    assert fall.points == ((100,0),(20,100))
    assert fall.seconds == pytest.approx(.54)
    assert plan.actions[1].points[-1] == (100,0)


@pytest.mark.parametrize("ids,mode,speed", [([1],"multi",100), ([1,2],"single",100), ([1,1],"multi",100), ([99],"single",100), ([1],"single",0)])
def test_reject_invalid_inputs(ids,mode,speed):
    with pytest.raises(ValueError):
        generate(graph(),ids,speed,mode)


@pytest.fixture(scope="module")
def bundle():
    return load_bundle(Path(__file__).resolve().parents[1]/"data/maps/103010000/map.json")


def test_real_map_p50_and_standard_three_platforms(bundle):
    p = bundle.graph.platforms[50]
    assert (p.x_min,p.x_max,p.x_max-p.x_min) == (-2870,1700,4570)
    before = tuple(bundle.graph.edges)
    plan = generate(bundle.graph,[50,39,27],bundle.walk_speed)
    assert plan.closed and not plan.error
    assert len(plan.actions) == 18
    assert plan.actions[-1].points[-1][0] == -2850
    assert len(plan.actions[0].points) > 20
    assert tuple(bundle.graph.edges) == before


def test_loading_map_never_writes_cache(tmp_path):
    src = Path(__file__).resolve().parents[1]/"data/maps/103010000/map.json"
    target = tmp_path/"map.json"
    target.write_bytes(src.read_bytes())
    before = target.read_bytes()
    load_bundle(target)
    assert target.read_bytes() == before
    assert list(tmp_path.iterdir()) == [target]


def test_editor_invalidates_reorder_mode_name_and_saved_plan(app, paths, bundle):
    from m7.render_editor import RenderEditor
    w = RenderEditor(paths)
    w.bundle = bundle
    w.canvas.bundle = bundle
    for pid in (50,39,27):
        w.pick(pid)
    assert "4570" in w.selection.item(0).text()
    w.accept_plan(generate(bundle.graph,w.ids(),bundle.walk_speed))
    assert w.save_btn.isEnabled()
    w.save()
    saved = w.store.load(bundle.graph.map_id,w.name.text())
    assert saved["preview"]["closed"]
    assert saved["preview"]["offline"]
    assert len(saved["preview"]["actions"]) == 18
    item = w.selection.takeItem(2)
    w.selection.insertItem(0,item)
    w.invalidate()
    assert w.plan is None and not w.save_btn.isEnabled()
    assert w.ids() == [27,50,39]
    w.group.button(0).setChecked(True)
    w.mode_changed()
    assert w.ids() == [27]
    w.generate_route()
    w.name.setText("changed during generation")
    for _ in range(100):
        w.poll()
        if not w.future:
            break
        time.sleep(.005)
    assert w.plan is None  # stale worker result must be discarded
    w.close()


def test_editor_unreachable_closure_and_canvas_hit(app, paths):
    from PySide6.QtCore import QPointF
    from m7.render_editor import RenderEditor
    from m7.render_routes import MapBundle
    g = graph([edge(1,1,2)])
    w = RenderEditor(paths)
    b = MapBundle(Path("not-read"),g,100,"test-signature")
    w.bundle = w.canvas.bundle = b
    w.show()
    app.processEvents()
    w.pick(1)
    w.pick(2)
    w.canvas.fit()
    pixel = w.canvas.mapFromScene(QPointF(50,0))
    assert w.canvas.hit(pixel) == 1
    w.accept_plan(generate(g,[1,2],100))
    assert "末段闭环" in w.status.text()
    assert not w.save_btn.isEnabled()
    w.save()
    assert not w.store.list(g.map_id)
    w.close()


def test_single_auto_preview_replacement_rename_and_reload(app, paths):
    from m7.render_editor import RenderEditor
    from m7.render_routes import MapBundle

    def ready(w):
        deadline = time.monotonic()+2
        while time.monotonic() < deadline and w.plan is None:
            app.processEvents()
            time.sleep(.01)
        assert w.plan is not None

    w = RenderEditor(paths)
    g = graph()
    w.bundle = w.canvas.bundle = MapBundle(Path("not-read"),g,100,"single-test")
    w.show()
    w.group.button(0).setChecked(True)
    w.mode_changed()
    w.pick(1)
    ready(w)  # Single mode has no generation button; preview must become saveable itself.
    assert w.plan.platforms == (1,)
    assert w.plan.seconds == pytest.approx(1.2)
    assert w.save_btn.isEnabled() and w.generate_btn.isHidden()
    w.details_btn.setChecked(True)
    assert w.single_actions.count() == 2
    w.pick(2)
    w.name.setText("单平台预设")
    assert w.plan is None and not w.save_btn.isEnabled()
    ready(w)
    assert w.plan.platforms == (2,) and w.ids() == [2]
    w.save()
    assert w.store.load("test","单平台预设")["platforms"][0]["platform_id"] == 2
    w.group.button(1).setChecked(True)
    w.mode_changed()
    assert w.plan is None and not w.generate_btn.isHidden()
    assert not w.tabs.isHidden() and w.single_scroll.isHidden()
    w.load_saved()
    ready(w)
    assert w.mode() == "single" and w.plan.platforms == (2,)
    w.clear()
    app.processEvents()
    assert w.plan is None and not w.save_btn.isEnabled()
    assert not w.details_btn.isEnabled()
    w.close()
