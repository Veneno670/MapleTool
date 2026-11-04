from pathlib import Path
import time
import pytest

from src.topology.model import Edge, Foothold, Platform, TopologyGraph
from src.ui.render.routes import generate, surface_points, load_bundle


def platform(pid, y=0, width=1000):
    """宽平台：生产规划器把跨度≤point_span_px(160)的平台折叠为守点，这里默认用宽平台。"""
    return Platform(pid, [Foothold(pid, 0, 0, 0, y, width, y, 0, 0)])


def graph(edges=(), width=1000):
    return TopologyGraph("test", {i: platform(i, (i-1)*100, width) for i in (1, 2, 3)}, [], [], list(edges))


def edge(eid, source, target, cost=1, land=20):
    return Edge(eid, source, target, "jump", "right", (80, 80), (land, land), cost)


def test_closure_is_a_real_directed_leg():
    g = graph([edge(1, 1, 2), edge(2, 2, 3)])
    plan = generate(g, [1, 2, 3], 100)
    assert not plan.closed and "末段闭环" in plan.error
    g.edges.append(edge(3, 3, 1))
    plan = generate(g, [1, 2, 3], 100)
    assert plan.closed
    assert plan.actions[-1].target == 1
    assert plan.actions[-1].points[-1] == (160, 0)
    assert any(a.closure and a.edge_id == 3 for a in plan.actions)
    assert [a.source for a in plan.actions if a.kind == "sweep"] == [1, 2, 3]


def test_single_sweep_and_slopes():
    p = Platform(1, [Foothold(1, 0, 0, 0, 0, 500, 20, 0, 2), Foothold(2, 0, 0, 500, 20, 1000, 0, 1, 0)])
    g = TopologyGraph("single", {1:p}, [], [])
    plan = generate(g, [1], 100, "single")
    # 生产规划器端点留距为 motion.edge_margin(20)，不是旧的固定20px。
    assert plan.closed and len(plan.actions) == 2
    assert plan.seconds == pytest.approx(13.6)
    assert plan.actions[0].points == ((160, 6.4), (500, 20.0), (840, 6.4))
    assert surface_points(p, 80, 20) == ((80, 3.2), (20, 0.8))


def test_narrow_platform_collapses_to_hold_point():
    # 宽度≤sweep.point_span_px(160) → 生产规划器折叠为原地守点，不再左右往返。
    g = TopologyGraph("narrow", {1: platform(1, width=100)}, [], [])
    plan = generate(g, [1], 100, "single")
    assert plan.closed and not plan.error
    assert [plan.actions[0].points[0][0], plan.actions[0].points[-1][0]] == [30., 70.]


def test_walk_off_preview_accounts_for_trigger_outside_surface():
    # 触发区在平台外(1200>1000)：先走到平台边1000，再显示下落。
    g = graph([Edge(1, 1, 2, "walk_off", "right", (1200, 1200), (20, 20), .5), edge(2, 2, 1)])
    plan = generate(g, [1, 2], 100)
    fall = next(a for a in plan.actions if a.kind == "walk_off")
    assert plan.closed
    assert fall.points == ((1000, 0), (20, 100))
    assert fall.seconds == pytest.approx(.5)
    walk = next(a for a in plan.actions if a.kind == "walk" and a.points[-1][0] == 1000)
    assert walk.points[-1] == (1000, 0)


@pytest.mark.parametrize("ids,mode,speed", [([1],"multi",100), ([1,2],"single",100), ([1,1],"multi",100), ([99],"single",100), ([1],"single",0)])
def test_reject_invalid_inputs(ids,mode,speed):
    with pytest.raises(ValueError):
        generate(graph(),ids,speed,mode)


@pytest.fixture(scope="module")
def bundle():
    return load_bundle(Path(__file__).resolve().parents[2]/"data/maps/103010000/map.json")


def test_real_map_p50_and_standard_three_platforms(bundle):
    p = bundle.graph.platforms[50]
    assert (p.x_min,p.x_max,p.x_max-p.x_min) == (-2870,1700,4570)
    before = tuple(bundle.graph.edges)
    plan = generate(bundle.graph,[50,39,27],bundle.walk_speed)
    assert plan.closed and not plan.error
    # 动作段数由生产规划器的端点与固定行距决定；这里只固定必须成立的语义。
    assert plan.actions[0].kind == "sweep" and plan.actions[0].source == 50
    assert plan.actions[-1].points[-1][0] == -2710
    assert len(plan.actions[0].points) > 20
    # 展开的动作时间与规划器每圈时间一致，只差 find_path 对 total_time 的3位小数进位。
    assert plan.seconds == pytest.approx(plan.loop_seconds, abs=.01)
    assert [a.to_platform for a in plan.legs] == [39, 27, 50]
    assert tuple(bundle.graph.edges) == before


def test_loading_map_never_writes_cache(tmp_path):
    src = Path(__file__).resolve().parents[2]/"data/maps/103010000/map.json"
    target = tmp_path/"map.json"
    target.write_bytes(src.read_bytes())
    before = target.read_bytes()
    load_bundle(target)
    assert target.read_bytes() == before
    assert list(tmp_path.iterdir()) == [target]


def test_editor_invalidates_reorder_mode_name_and_saved_plan(app, paths, bundle):
    from src.ui.render.editor import RenderEditor
    w = RenderEditor(paths)
    w.bundle = bundle
    w.canvas.bundle = bundle
    for pid in (50,39,27):
        w.pick(pid)
    assert "4570" in w.selection.item(0).text()
    prepared = generate(bundle.graph,w.ids(),bundle.walk_speed)
    plan_seconds = prepared.seconds
    w.accept_plan(prepared)
    assert w.save_btn.isEnabled()
    w.save()
    saved = w.store.load(bundle.graph.map_id,w.name.text())
    assert saved["preview"]["closed"]
    assert saved["preview"]["offline"]
    assert saved["preview"]["actions"]
    assert saved["preview"]["seconds"] == pytest.approx(plan_seconds)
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
    from src.ui.render.editor import RenderEditor
    from src.ui.render.routes import MapBundle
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
    from src.ui.render.editor import RenderEditor
    from src.ui.render.routes import MapBundle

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
    # 生产端点留距为20px：宽1000的平台往返 (20→980) 共 19.2 秒。
    assert w.plan.seconds == pytest.approx(13.6)
    assert w.save_btn.isEnabled() and w.generate_btn.isHidden()
    assert "追怪范围" in w.single_note.text() and w.details_btn.isHidden()      # 单平台不再往返（§4.11）
    assert w.demo.timeline is None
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
