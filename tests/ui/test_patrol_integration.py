"""编辑器 ↔ 控制台的接入：正式路线目录往返、桥接客户端、规划委派到生产规划器。"""
import json
from pathlib import Path
import time

import pytest

from src.combat.patrol.route import load_route, resolve_route, topology_signature
from src.common.config import load_config
from src.topology.builder import BuildParams, Physics
from src.topology.cache import load_or_build
from src.topology.model import Edge, Foothold, Platform, TopologyGraph
from src.ui.render.routes import MapBundle, generate


ROOT = Path(__file__).resolve().parents[2]


def wide(pid, y=0, width=1000):
    return Platform(pid, [Foothold(pid, 0, 0, 0, y, width, y, 0, 0)])


def ring_graph(edges=None):
    platforms = {i: wide(i, (i-1)*100) for i in (1, 2, 3)}
    edges = edges if edges is not None else [
        Edge(1, 1, 2, 'jump', 'right', (80, 80), (80, 80), 1.),
        Edge(2, 2, 3, 'jump', 'right', (80, 80), (80, 80), 1.),
        Edge(3, 3, 1, 'jump', 'right', (80, 80), (80, 80), 1.)]
    return TopologyGraph('test', platforms, [], [], edges)


# ---- 保存到控制台正式目录并能被控制台读回 ----

def test_formal_store_writes_console_layout(paths, tmp_path):
    from src.ui.patrol_store import PatrolStore
    data = tmp_path / "maps"
    store = PatrolStore(paths, data)
    route = {"version": 1, "map_id": "103010000", "name": "正式路线", "patrol_mode": "single",
             "topology_signature": "sig", "platforms": [{"platform_id": 50, "pick": [0, 0], "x_range": None}]}
    store.save(route)
    assert (data / "103010000" / "patrol_routes" / "正式路线.json").is_file()
    assert store.load("103010000", "正式路线") == route
    assert store.formal is True
    # 预览模式仍在 M7 目录，且用哈希文件名，不受影响。
    preview = PatrolStore(paths)
    preview.save(route)
    assert preview.formal is False
    assert not (paths.root / "patrol_routes" / "正式路线.json").exists()
    assert preview.load("103010000", "正式路线") == route


def test_formal_store_rejects_name_the_console_cannot_load(paths, tmp_path):
    from src.ui.patrol_store import PatrolStore
    store = PatrolStore(paths, tmp_path / "maps")
    with pytest.raises(ValueError):
        store.save({"version": 1, "map_id": "103010000", "name": "坏/名字", "patrol_mode": "single",
                    "topology_signature": "s", "platforms": [{"platform_id": 50, "pick": [0, 0]}]})


def test_editor_saved_route_is_readable_by_console(tmp_path, paths):
    """编辑器写出 → 控制台 load_route/resolve_route 直接可执行（签名一致）。"""
    map_dir = ROOT / "data" / "maps" / "103010000"
    bundle = MapBundle(map_dir / "map.json",
                       load_or_build(map_dir, Physics.from_cfg(load_config()['physics']),
                                     BuildParams.from_cfg(load_config()['topology'])),
                       load_config()['physics']['walk_speed'],
                       topology_signature(map_dir, load_config()),
                       load_config())
    plan = generate(bundle.graph, [50, 39], bundle.walk_speed, "multi")
    assert plan.closed and not plan.error
    from src.ui.patrol_store import PatrolStore
    store = PatrolStore(paths, tmp_path / "maps")
    route = {"version": 1, "map_id": "103010000", "name": "两平台环线", "patrol_mode": "multi",
             "topology_signature": bundle.signature,
             "platforms": [{"platform_id": pid, "pick": [0, 0], "x_range": None} for pid in (50, 39)],
             "preview": {"version": 1, "offline": True, "closed": True, "seconds": plan.seconds}}
    store.save(route)
    # 控制台按名读取：resolve_route 不应因签名不符而重新定位。
    loaded = load_route("两平台环线", store._dir("103010000"))
    resolved = resolve_route(loaded, bundle.graph, "103010000", bundle.signature, load_config())
    assert resolved.remapped is False
    assert resolved.platform_ids == [50, 39]
    assert [p.platform_id for p in resolved.points] == [50, 50, 39, 39]
    assert not resolved.plan.errors


def test_editor_bundle_signature_matches_console(tmp_path):
    """签名必须与控制台完全一致，否则控制台会把路线当拓扑变化而重新定位。"""
    map_dir = ROOT / "data" / "maps" / "103010000"
    from src.ui.render.routes import load_bundle
    bundle = load_bundle(map_dir / "map.json")
    assert bundle.signature == topology_signature(map_dir, load_config())


# ---- 桥接客户端 ----

def test_bridge_client_reports_missing_console(tmp_path):
    from src.ui.bridge_client import BridgeError, read_info
    with pytest.raises(BridgeError, match="控制台未运行"):
        read_info(tmp_path)


def test_bridge_client_surfaces_console_reason(tmp_path, monkeypatch):
    import src.ui.bridge_client as client
    root = tmp_path / "repo"
    (root / ".runtime").mkdir(parents=True)
    (root / ".runtime" / "bridge.json").write_text(
        json.dumps({"url": "http://127.0.0.1:1", "token": "t"}), encoding="utf-8")
    responses = {}

    def fake_call(info, method, path, body=None, timeout=60.):
        responses['body'] = body
        return 403, json.dumps({"error": "启动自动战斗需「允许控制」及 approved=true 明确批准"}).encode()

    monkeypatch.setattr(client, "call", fake_call)
    from src.ui.bridge_client import BridgeError, start_patrol
    with pytest.raises(BridgeError, match="允许控制"):
        start_patrol(root, "某路线")
    assert responses['body'] == {"approved": True, "strategy": "sweep", "route": "某路线"}


def test_bridge_client_full_map_start_omits_route(tmp_path, monkeypatch):
    import src.ui.bridge_client as client
    root = tmp_path / "repo"
    (root / ".runtime").mkdir(parents=True)
    (root / ".runtime" / "bridge.json").write_text(
        json.dumps({"url": "http://127.0.0.1:1", "token": "t"}), encoding="utf-8")
    seen = {}
    monkeypatch.setattr(client, "call",
                        lambda info, m, p, body=None, timeout=60.: seen.update(body=body) or (200, b'{"running": true}'))
    from src.ui.bridge_client import start_patrol
    assert start_patrol(root)["running"] is True
    assert "route" not in seen['body']


def test_start_patrol_brings_game_to_foreground_before_starting(tmp_path, monkeypatch):
    import src.ui.bridge_client as client
    root = tmp_path / "repo"
    (root / ".runtime").mkdir(parents=True)
    (root / ".runtime" / "bridge.json").write_text(
        json.dumps({"url": "http://127.0.0.1:1", "token": "t"}), encoding="utf-8")
    state = {"foreground": False}
    calls, activated = [], []

    def fake_call(info, method, path, body=None, timeout=60.):
        calls.append(path)
        if path == "/status":
            return 200, json.dumps({"window": {"hwnd": 42, "foreground": state["foreground"],
                                               "minimized": True}}).encode()
        assert state["foreground"], "必须先切到游戏前台再发启动请求"
        return 200, b'{"running": true}'

    def fake_activate(hwnd, minimized):
        activated.append((hwnd, minimized))
        state["foreground"] = True

    monkeypatch.setattr(client, "call", fake_call)
    focus = lambda info: client.focus_game(info, activate=fake_activate, sleep=lambda s: None)
    assert client.start_patrol(root, "某路线", focus=focus)["running"] is True
    assert activated == [(42, True)]
    assert calls[-1] == "/combat/start"


def test_focus_game_skips_activation_when_already_foreground(monkeypatch):
    import src.ui.bridge_client as client
    monkeypatch.setattr(client, "call", lambda info, m, p, body=None, timeout=60.:
                        (200, b'{"window": {"hwnd": 7, "foreground": true}}'))
    activated = []
    assert client.focus_game(None, activate=lambda *a: activated.append(a)) is True
    assert activated == []


# ---- 规划委派 ----

def test_generate_loop_seconds_matches_production_planner():
    from src.combat.patrol.route import plan_multi_platform
    from src.ui.render.routes import planner_config
    g, cfg = ring_graph(), load_config()
    speed = cfg['physics']['walk_speed']
    plan = generate(g, [1, 2, 3], speed, "multi", cfg=cfg)
    assert plan.closed and not plan.error
    # 同一走速下，编辑器显示的每圈时间必须等于生产规划器的结果。
    expected = plan_multi_platform(g, [1, 2, 3], planner_config(speed, cfg=cfg)).loop_seconds
    assert plan.loop_seconds == pytest.approx(expected)
    # 每段都带上生产规划器的耗时与途经平台，供界面显示。
    assert len(plan.legs) == 3
    assert [leg.to_platform for leg in plan.legs] == [2, 3, 1]


def test_generate_uses_direction_chosen_by_production_planner():
    """进入方向由 P2 决定：编辑器不再一律从左端进入。"""
    from src.combat.patrol.route import plan_multi_platform
    g, cfg = ring_graph(), load_config()
    planned = plan_multi_platform(g, [1, 2, 3], cfg)
    first = next(p.x for p in planned.points if p.platform_id == 1)
    plan = generate(g, [1, 2, 3], 100, "multi", cfg=cfg)
    sweep_first = next(a for a in plan.actions if a.kind == "sweep")
    assert sweep_first.points[0][0] == first


# ---- 签名不同的路线：按点选重新定位，而不是拒绝 ----

def test_console_route_with_foreign_signature_is_remapped_by_pick(paths, tmp_path):
    """控制台创建的路线（无 preview、签名来自换行符不同的 checkout）也能在编辑器里打开。"""
    from src.ui.patrol_store import PatrolStore
    from src.ui.render.library import RenderLibrary
    data = tmp_path / "maps"
    (data / "103010000").mkdir(parents=True)
    src_map = ROOT / "data" / "maps" / "103010000" / "map.json"
    (data / "103010000" / "map.json").write_bytes(src_map.read_bytes())
    route = json.loads((ROOT / "data/maps/103010000/patrol_routes/P50固定平台.json").read_text(encoding="utf-8"))
    route["topology_signature"] = "from-another-checkout"
    store = PatrolStore(paths, data)
    store.save(route)
    library = RenderLibrary(paths)
    library.store = store
    selected, bundle, plan, image, stamp, warning = library.prepare(("103010000", "P50固定平台"))
    assert selected["platforms"][0]["platform_id"] == 50
    assert selected["topology_signature"] == bundle.signature
    assert plan.closed and not plan.error
    assert "重新定位" in warning


def test_foreign_signature_with_unpickable_point_is_rejected(paths, tmp_path):
    from src.ui.patrol_store import PatrolStore
    from src.ui.render.library import RenderLibrary
    data = tmp_path / "maps"
    (data / "103010000").mkdir(parents=True)
    (data / "103010000" / "map.json").write_bytes((ROOT / "data/maps/103010000/map.json").read_bytes())
    store = PatrolStore(paths, data)
    store.save({"version": 1, "map_id": "103010000", "name": "空白点", "patrol_mode": "single",
                "topology_signature": "old", "platforms": [{"platform_id": 50, "pick": [99999, 99999], "x_range": None}]})
    library = RenderLibrary(paths)
    library.store = store
    with pytest.raises(ValueError, match="无法重新定位"):
        library.prepare(("103010000", "空白点"))
