import threading
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from src.common.config import ROOT, load_config
from src.core import ConsoleCore
from src.minimap.identify import MapIdentifier
from src.minimap.tracker import MinimapParams

MAPS = ROOT / "data" / "maps"


def params():
    return MinimapParams.from_cfg(load_config()["minimap"])


def frame_with_minimap(map_id, size=(768, 1366)):
    """Game frame whose top-left minimap shows the given map's full canvas inside a white border."""
    raw = cv2.imdecode(np.fromfile(str(MAPS / map_id / "minimap.png"), np.uint8), cv2.IMREAD_UNCHANGED)
    a = raw[..., 3:4].astype(np.float32) / 255.0
    canvas = (raw[..., :3] * a + np.array([60, 60, 60], np.float32) * (1 - a)).astype(np.uint8)
    frame = np.full((*size, 3), 30, np.uint8)
    h, w = canvas.shape[:2]
    x, y = 10, 70
    cv2.rectangle(frame, (x - 1, y - 1), (x + w, y + h), (255, 255, 255), 1)
    frame[y:y + h, x:x + w] = canvas
    return frame


@pytest.mark.parametrize("map_id", ["103010000", "106000130", "107000400"])
def test_identifies_map_from_minimap(map_id):
    match = MapIdentifier(MAPS, params()).identify(frame_with_minimap(map_id))
    assert match.map_id == map_id
    assert match.score > 0.9 and match.score - match.runner_up > 0.2


def test_identifies_narrow_minimap_with_light_gray_side_padding():
    """第 2 军营（101030111）等窄条小地图在 108px 游戏框内两侧带浅灰补边，也能高分自动识别。"""
    raw = cv2.imdecode(np.fromfile(str(MAPS / "101030111" / "minimap.png"), np.uint8), cv2.IMREAD_UNCHANGED)
    a = raw[..., 3:4].astype(np.float32) / 255.0
    canvas = (raw[..., :3] * a + np.array([60, 60, 60], np.float32) * (1 - a)).astype(np.uint8)
    ch, cw = canvas.shape[:2]
    box_w, box_h = 108, ch
    frame = np.full((768, 1366, 3), 30, np.uint8)
    x, y = 6, 72
    cv2.rectangle(frame, (x - 1, y - 1), (x + box_w, y + box_h), (255, 255, 255), 1)
    frame[y:y + box_h, x:x + box_w] = (119, 119, 119)
    pad_l = (box_w - cw) // 2
    frame[y:y + ch, x + pad_l:x + pad_l + cw] = canvas
    match = MapIdentifier(MAPS, params()).identify(frame)
    assert match.map_id == "101030111"
    assert match.score > 0.9 and match.score - match.runner_up > 0.5


def test_no_minimap_is_unknown():
    assert MapIdentifier(MAPS, params()).identify(np.full((768, 1366, 3), 30, np.uint8)).map_id is None


def fake_core(current="106000130", running=False):
    cfg = load_config()
    cfg["bot"]["map_id"] = current
    switched = []
    core = SimpleNamespace(cfg=cfg, localizer=object(), _map_lock=threading.Lock(), _map_switching=False,
                           combat=SimpleNamespace(running=running),
                           map_identifier=MapIdentifier(MAPS, params()))
    core._switch_map = lambda map_id, score: switched.append(map_id)
    core._maybe_switch_map = ConsoleCore._maybe_switch_map.__get__(core)
    return core, switched


def run_switch(core):
    # _maybe_switch_map starts _switch_map on a thread; join it before asserting.
    before = set(threading.enumerate())
    core._maybe_switch_map(frame_with_minimap("107000400"))
    for thread in set(threading.enumerate()) - before:
        thread.join(3)


def test_switch_needs_two_consistent_identifications():
    core, switched = fake_core()
    run_switch(core)
    assert switched == []
    run_switch(core)
    assert switched == ["107000400"]


def test_no_switch_while_patrolling_or_on_same_map():
    core, switched = fake_core(running=True)
    run_switch(core); run_switch(core)
    core2, switched2 = fake_core(current="107000400")
    run_switch(core2); run_switch(core2)
    assert switched == switched2 == []


def test_switch_map_reloads_core_map_state():
    from src.perception.engine import PerceptionEngine
    cfg = load_config()
    cfg["bot"]["map_id"] = "106000130"
    core = SimpleNamespace(cfg=cfg, motion=None, navigator=None, localizer=None, map_error="old",
                           timings=None, _map_lock=threading.Lock(), _map_switching=True,
                           executor=SimpleNamespace(_busy=threading.Lock(), cancel=threading.Event()),
                           driver=SimpleNamespace(active=set()),
                           combat=SimpleNamespace(running=False, map_doc={}, attach_motion=lambda m: None),
                           perception=SimpleNamespace(engine=PerceptionEngine(
                               MAPS.parent / 'templates', [], cfg)))
    events = []
    core.emit = events.append
    core._mob_ids = ConsoleCore._mob_ids
    for name in ("_load_map", "_apply_map", "_switch_map"):
        setattr(core, name, getattr(ConsoleCore, name).__get__(core))
    core._switch_map("107000400", 0.98)
    assert cfg["bot"]["map_id"] == "107000400"
    assert core.motion.graph.map_id == "107000400" and core.combat.map_doc["map_id"] == "107000400"
    assert core.map_dir == MAPS / "107000400" and core.map_error == ""
    assert events[-1]["type"] == "map_changed" and "error" not in events[-1]
    assert core._map_switching is False


def test_map_being_imported_is_not_a_candidate(tmp_path):
    import msvcrt
    import shutil
    from src.mapimport.worker import IMPORT_MARKER
    target = tmp_path / "107000400"
    target.mkdir()
    for name in ("minimap.png", "map.json"):
        shutil.copy2(MAPS / "107000400" / name, target / name)
    lock_path = tmp_path / "map-import.lock"
    (target / IMPORT_MARKER).write_text(str(lock_path), encoding="utf-8")
    identifier = MapIdentifier(tmp_path, params())
    frame = frame_with_minimap("107000400")
    with lock_path.open("a+b") as lock:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        assert identifier.identify(frame).map_id is None
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
    # 导入进程已退出（锁已释放）时残留标记不再挡识别
    assert identifier.identify(frame).map_id == "107000400"
    (target / IMPORT_MARKER).unlink()
    assert identifier.identify(frame).map_id == "107000400"
