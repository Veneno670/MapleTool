"""M7 合并后的单平台（定点开 / 关、追怪、吃花，docs/backlog/MOB_CHASE.md §4.0、§4.6）：预览、参数面板、
点选定点、保存/载入与运行状态展示；离线，不控制游戏。"""
from pathlib import Path
import time

import pytest

from src.ui.render.routes import generate, load_bundle
from src.topology.model import Foothold, Platform, TopologyGraph

ROOT = Path(__file__).resolve().parents[2]


def graph(width=1000):
    return TopologyGraph("test", {i: Platform(i, [Foothold(i, 0, 0, 0, i*100, width, i*100, 0, 0)]) for i in (1, 2)},
                         [], [], [])


def wait(app, w, seconds=3):
    deadline = time.monotonic()+seconds
    while time.monotonic() < deadline and (w.future or w.plan is None):
        app.processEvents()
        time.sleep(.01)
    assert w.plan is not None


def test_generate_single_reports_station_range_and_switches():
    plan = generate(graph(), [1], 100, "single")
    assert plan.closed and not plan.error
    a = plan.anchor
    assert a["x"] == 500. and a["point_source"] == "spawn_center" and a["chase_on_platform"]
    assert a["endpoints"] == [160., 840.] and a["bounds"] == [0., 1000.]
    ranged = generate(graph(), [1], 100, "single", x_range=(100, 900))
    assert ranged.anchor["bounds"] == [100., 900.] and ranged.anchor["endpoints"] == [260., 740.]
    assert not generate(graph(), [1], 100, "single", chase=False).anchor["chase_on_platform"]
    flower = generate(graph(), [1], 100, "single", flower={"enabled": True, "x": 300})
    assert flower.anchor["x"] == 500. and flower.anchor["flower_x"] == 300.      # 吃花位与站点分开
    assert flower.anchor["flower"]["lead_s"] == 15
    station = generate(graph(), [1], 100, "single", anchor={"x": 420})
    assert station.anchor["x"] == 420. and station.anchor["point_source"] == "manual"
    bad = generate(graph(), [1], 100, "single", flower={"enabled": True, "x": 500, "tolerance_px": 190})
    assert not bad.closed and "容差" in bad.error
    missing = generate(graph(), [1], 100, "single", flower={"enabled": True})
    assert not missing.closed and "选择位置" in missing.error
    wide = generate(graph(3000), [1], 100, "single", x_range=(0, 2000))
    assert not wide.closed and "超过上限" in wide.error


def test_real_map_107000400_p34_old_anchor_route_holds_spawn_center():
    bundle = load_bundle(ROOT/"data/maps/107000400/map.json")
    plan = generate(bundle.graph, [34], bundle.walk_speed, "anchor", cfg=bundle.cfg, guard=bundle.guard)
    assert plan.closed and not plan.error
    a = plan.anchor
    lo, hi = a["bounds"]
    # 刷新点中点压在刷新点上时挪开（11-18），仍是自动站点
    assert lo <= a["x"] <= hi and a["point_source"] in ("spawn_center", "spawn_avoid")
    assert 20 <= a["tolerance_px"] <= 139


def test_store_checks_single_fields(paths):
    from src.ui.patrol_store import check
    base = {"version": 1, "map_id": "1", "name": "a", "topology_signature": "s", "patrol_mode": "anchor",
            "platforms": [{"platform_id": 1, "pick": [0, 0], "x_range": None}]}
    check(dict(base, anchor={"sweep_laps": 2, "interval_s": 40, "chase_on_platform": False}))   # 旧字段照读
    check(dict(base, anchor={"x": 300}, chase_on_platform=False, flower={"enabled": True, "lead_s": 12}))
    for bad in ({"anchor": {"x": "a"}}, {"anchor": {"unknown": 1}}, {"chase_on_platform": 1},
                {"flower": {"enabled": 1}}, {"flower": {"bogus": 1}}):
        with pytest.raises(ValueError):
            check(dict(base, **bad))
    check(dict(base, patrol_mode="single", anchor={"x": 300}))      # 单平台的 anchor 是站点
    with pytest.raises(ValueError):
        check(dict(base, patrol_mode="multi", anchor={}))
    with pytest.raises(ValueError, match="选择位置"):
        check(dict(base, patrol_mode="single", flower={"enabled": True}))


def test_editor_single_panel_range_flower_point_save_and_reload(app, paths):
    from src.ui.render.editor import RenderEditor
    from src.ui.render.routes import MapBundle
    w = RenderEditor(paths)
    try:
        w.bundle = w.canvas.bundle = MapBundle(Path("not-read"), graph(), 100, "anchor-test")
        w.show()
        w.group.button(0).setChecked(True)
        w.mode_changed()
        panel = w.anchor_panel
        assert w.mode() == "single" and panel.isVisible() and panel.chase.isChecked()
        assert not panel.rows[panel.point].isVisible()              # 不勾吃花：不显示吃花位
        w.pick(1)
        wait(app, w)
        assert w.plan.anchor["x"] == 500. and w.plan.anchor["point_source"] == "spawn_center"
        assert (panel.range_left.value(), panel.range_right.value()) == (0, 1000) and panel.x_range is None
        panel.range_left.setValue(100)                              # 改工作范围
        panel.range_right.setValue(900)
        wait(app, w)
        assert w.plan.anchor["bounds"] == [100., 900.] and panel.x_range == [100., 900.]
        assert panel.pick_target == "station" and not panel.pick_flower.isVisible()
        w.pick_point(1, 450.2)                                      # 不勾吃花：地图点选设站点，偏移 -50
        wait(app, w)
        assert w.plan.anchor["x"] == 450. and w.plan.anchor["point_source"] == "manual"
        assert panel.station.value() == -50
        panel.flower.setChecked(True)                               # 勾吃花：吃花位默认在站点，点选切到吃花位
        wait(app, w)
        assert panel.rows[panel.point].isVisible() and panel.pick_target == "flower"
        assert w.plan.anchor["flower_x"] == 450. and panel.point.value() == -50
        w.pick_point(1, 612.4)                                      # 地图上点选吃花位：偏移 +112，站点不动
        wait(app, w)
        assert w.plan.anchor["x"] == 450. and w.plan.anchor["flower_x"] == 612.
        assert w.canvas.anchor["flower_x"] == 612.
        assert panel.point.value() == 112 and "吃花位 X 612（偏移 +112）" in panel.summary.text()
        panel.chase.setChecked(False)
        w.name.setText("单平台预设")
        wait(app, w)
        w.save()
        saved = w.store.load("test", "单平台预设")
        assert saved["patrol_mode"] == "single" and saved["anchor"] == {"x": 450.}
        assert saved["chase_on_platform"] is False and saved["flower"] == {"enabled": True, "lead_s": 15, "x": 612.}
        assert saved["platforms"][0]["x_range"] == [100., 900.]
        w.group.button(1).setChecked(True); w.mode_changed()
        assert not panel.isVisible()
        panel.set_route("single", None, None, None)
        w.load_saved()
        wait(app, w)
        assert w.mode() == "single" and panel.flower.isChecked() and not panel.chase.isChecked()
        assert panel.station_x == 450. and panel.flower_x == 612. and panel.x_range == [100., 900.]
        assert w.plan.anchor["x"] == 450. and w.plan.anchor["flower_x"] == 612.
        panel.station.setValue(0)                                   # 站点偏移 0：回到自动（刷新点中点）
        wait(app, w)
        assert w.plan.anchor["point_source"] == "spawn_center" and panel.route_fields()[1] is None
    finally:
        w.close()


def test_default_route_name_follows_mode_until_user_renames(app, paths):
    from src.ui.render.editor import RenderEditor
    w = RenderEditor(paths)
    try:
        assert w.name.text() == "多平台路线"
        w.group.button(0).setChecked(True); w.mode_changed()
        assert w.name.text() == "单平台路线"
        w.group.button(1).setChecked(True); w.mode_changed()
        assert w.name.text() == "多平台路线"
        w.name.setText("P18 守点")
        w.group.button(0).setChecked(True); w.mode_changed()
        assert w.name.text() == "P18 守点"                   # 自己起的名字不跟着换
    finally:
        w.close()


def test_workspace_editor_shows_single_panel(app, paths):
    from src.ui.workspace.routes import WorkspaceRouteEditor
    w = WorkspaceRouteEditor(paths, ROOT/"data/maps/107000400/map.json")
    try:
        w.show()
        w.group.button(1).setChecked(True); w.mode_changed()
        assert not w.anchor_panel.isVisible()
        w.group.button(0).setChecked(True); w.mode_changed()
        w.pick(34)
        wait(app, w, 8)
        assert w.anchor_panel.isVisible() and w.direction.text().startswith("单平台 · P34")
        assert "追怪" in w.duration.text() and w.duration_key.text() == "追怪范围" and "↔" in w.duration.text()
        # 单平台不再往返：逐段动作、防击落信息、每圈时间说明都不显示
        assert not w.actions_fold.isVisible() and not w.guard_fold.isVisible() and not w.duration_note.isVisible()
        w.group.button(1).setChecked(True); w.mode_changed()
        assert w.actions_fold.isVisible() and w.guard_fold.isVisible() and w.duration_key.text() == "预计时间"
    finally:
        w.close()


def test_runtime_single_line():
    from src.ui.event_mapping import anchor_line
    text = anchor_line({"state": "chase", "anchor_on": True, "chase_count": 4, "recenter_count": 7,
                        "flower_status": {"remaining_s": 42.3, "got": 3, "missed": 1}})
    assert text.startswith("单平台：追怪") and "回站点 7 次" in text and "神圣祈祷剩 42 秒" in text
    assert anchor_line({"state": "patrol", "anchor_on": False}).startswith("单平台：巡逻")


def test_editor_summary_lists_merged_step():
    plan = generate(load_bundle(ROOT/"data/maps/200010111/map.json").graph, [18], 131.25, "anchor", anchor={"x": -115})
    assert [s["platform_id"] for s in plan.anchor["merged_steps"]] == [19]
    plan_off = generate(load_bundle(ROOT/"data/maps/200010111/map.json").graph, [18], 131.25, "anchor",
                        anchor={"x": -115}, merge_steps=False)
    assert plan_off.anchor["merged_steps"] == []


def test_workspace_editor_merge_steps_checkbox_round_trip(app, paths):
    from src.ui.workspace.routes import WorkspaceRouteEditor
    w = WorkspaceRouteEditor(paths, ROOT/"data/maps/211042200/map.json")
    try:
        w.show()
        w.group.button(0).setChecked(True); w.mode_changed()
        w.pick(15)
        wait(app, w, 8)
        assert w.anchor_panel.merge_steps.isChecked()
        assert 19 in [s["platform_id"] for s in w.plan.anchor["merged_steps"]]
        merged_right = w.plan.anchor["endpoints"][-1]
        assert "P19" in w.direction.text()

        # 取消勾选「合并相邻台阶」：端点实时收缩且可保存读取
        w.anchor_panel.merge_steps.setChecked(False)
        wait(app, w, 8)
        assert w.plan.anchor["merged_steps"] == []
        unmerged_endpoints = list(w.plan.anchor["endpoints"])
        assert unmerged_endpoints[-1] < merged_right - 100.
        assert w.direction.text() == "单平台 · P15"

        w.name.setText("P15不合并岩浆")
        wait(app, w, 8)
        w.save()
        saved = w.store.load("211042200", "P15不合并岩浆")
        assert saved["merge_steps"] is False

        w.anchor_panel.merge_steps.setChecked(True)
        w.load_saved()
        wait(app, w, 8)
        assert not w.anchor_panel.merge_steps.isChecked()
        assert w.plan.anchor["endpoints"] == unmerged_endpoints
    finally:
        w.close()
