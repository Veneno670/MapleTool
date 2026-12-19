import json
import os
import threading
import time
import urllib.error
import urllib.request

import pytest

from src.bridge.actions import ActionError, ExecutorBusy, Limits, SequenceExecutor, validate
from src.common.config import load_config
from src.common.storage import StorageManager
from src.input.hid_usage import usage
from src.input.input_driver import InputBlocked, InputDriver

KEYS = {"left": "LEFT", "right": "RIGHT", "up": "UP", "down": "DOWN", "jump": "ALT",
        "attack": "A"}
LIMITS = Limits(max_sequence_ms=1000, max_steps=20, max_wait_ms=500)


class FakeBackend:
    def __init__(self):
        self.events = []

    def send(self, physical, down):
        self.events.append((physical, down))

    def mouse_backend(self, **kwargs):
        from types import SimpleNamespace
        return SimpleNamespace(client_to_screen=lambda *a: None, move=lambda *a: None,
                               key_down=lambda *a: False, cursor=lambda: None, flush=lambda: None)


def make_driver(gate=lambda: True):
    backend = FakeBackend()
    return InputDriver(KEYS, backend, gate), backend


def test_hid_usage_lookup():
    assert usage("A") == 0x04
    assert usage("alt") == 0xE2
    assert usage("LEFT") == 0x50
    assert usage("pgdn") == 0x4E
    with pytest.raises(KeyError):
        usage("NOPE")


def test_default_config_loads():
    cfg = load_config()
    assert cfg["window"]["client_size"] == [1366, 768]
    assert cfg["input"]["keys"]["attack"] == "A"
    assert cfg["runtime"]["storage_limit_gb"] == 5


def test_driver_tracks_facing_and_releases():
    driver, backend = make_driver()
    driver.key_down("left")
    driver.key_down("jump")
    assert driver.facing == "left" and driver.active == {"left", "jump"}
    driver.key_up("jump")
    driver.release_all()
    assert driver.active == set()
    assert ("LEFT", False) in backend.events and ("ALT", False) in backend.events


def test_driver_gate_blocks_and_releases():
    allowed = {"v": True}
    driver, backend = make_driver(lambda: allowed["v"])
    driver.key_down("right")
    allowed["v"] = False
    with pytest.raises(InputBlocked):
        driver.key_down("attack")
    assert driver.active == set()
    assert ("A", True) not in backend.events


def test_driver_listener_receives_events():
    driver, _ = make_driver()
    seen = []
    driver.add_listener(lambda k, d, t: seen.append((k, d)))
    driver.tap("attack", 0.001)
    assert seen == [("attack", True), ("attack", False)]


def test_validate_rejects_bad_steps():
    ok, total = validate([{"tap": "right", "ms": 100}, {"wait": 50}], set(KEYS), LIMITS)
    assert total == 150 and ok[0] == {"tap": "right", "ms": 100}
    for bad in ([], [{"tap": "esc"}], [{"wait": 600}], [{"rm": "x"}],
                [{"tap": "right", "ms": 400}, {"wait": 400}, {"wait": 400}],
                [{"down": "left", "up": "left"}]):
        with pytest.raises(ActionError):
            validate(bad, set(KEYS), LIMITS)


def test_executor_always_releases_and_reports():
    driver, backend = make_driver()
    ex = SequenceExecutor(driver, LIMITS)
    result = ex.run([{"down": "right"}, {"wait": 10}, {"tap": "jump", "ms": 10}])
    assert result["ok"] and driver.active == set()
    assert ("RIGHT", True) in backend.events and backend.events[-1][1] is False


def test_executor_cancel_and_busy():
    driver, _ = make_driver()
    ex = SequenceExecutor(driver, LIMITS)
    out = {}
    t = threading.Thread(target=lambda: out.update(ex.run([{"down": "left"}, {"wait": 500}])))
    t.start()
    time.sleep(0.05)
    with pytest.raises(ExecutorBusy):
        ex.run([{"wait": 1}])
    ex.cancel.set()
    t.join(2)
    assert out["ok"] is False and driver.active == set()


def test_storage_prune(tmp_path):
    shots = tmp_path / "shots"
    shots.mkdir()
    for i in range(5):
        p = shots / f"{i}.bin"
        p.write_bytes(b"x" * 100)
        os.utime(p, (1000 + i, 1000 + i))
    (tmp_path / "bridge.json").write_text("{}")
    sm = StorageManager(tmp_path, limit_bytes=250)
    assert sm.prune() == 3
    assert sorted(p.name for p in shots.iterdir()) == ["3.bin", "4.bin"]
    assert (tmp_path / "bridge.json").exists()


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    from src.bridge.server import BridgeServer
    from src.capture.card import RemoteScreen
    from src.core import ConsoleCore

    monkeypatch.setattr("src.core.RemoteScreen",
                        lambda c, **kw: RemoteScreen(c, backend_factory=lambda: None, start=False, **kw))
    cfg = load_config()
    cfg["runtime"]["dir"] = str(tmp_path)
    cfg["window"]["title"] = "__no_such_window__"
    core = ConsoleCore(cfg, input_backend=FakeBackend())
    server = BridgeServer(core, "127.0.0.1", 0, tmp_path / "bridge.json")
    server.start()
    yield core, server
    server.stop()
    core.shutdown()


def test_core_snapshot_survives_blocked_disk_usage_scan(bridge, monkeypatch):
    from src.ui.core_adapter import CoreBackend
    core, _ = bridge
    entered, release = threading.Event(), threading.Event()

    def blocked_scan():
        entered.set()
        assert release.wait(3)
        return 1024

    monkeypatch.setattr(core.storage, 'usage_bytes', blocked_scan)
    backend = CoreBackend(core, timeout_s=1.)
    try:
        first = backend.snapshot()
        assert entered.wait(1)
        assert first.system['storage_mb'] is None
        assert backend.snapshot().system['storage_mb'] is None
    finally:
        release.set()
        backend.close()


def _req(server, method, path, body=None, token=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{server.port}{path}", data=data,
                                 method=method, headers={"X-Token": token or server.token})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_bridge_auth_status_and_permission(bridge):
    core, server = bridge
    assert _req(server, "GET", "/status", token="wrong")[0] == 401
    code, status = _req(server, "GET", "/status")
    assert code == 200 and status["window"] is None and status["allowed"] is False
    assert _req(server, "POST", "/actions", {"steps": [{"tap": "right"}]})[0] == 403
    core.set_allowed(True)
    assert _req(server, "POST", "/actions", {"steps": [{"tap": "not_a_key"}]})[0] == 400
    # 游戏窗口不存在 → 门控拒绝，序列报告中断且无按键残留
    code, result = _req(server, "POST", "/actions", {"steps": [{"tap": "right", "ms": 10}]})
    assert code == 200 and result["ok"] is False and core.driver.active == set()
    assert _req(server, "POST", "/stop", {})[0] == 200
    info = json.loads((server.info_path).read_text())
    assert info["token"] == server.token


def test_focus_guard_survives_exception_and_releases_keys():
    from src.input.input_driver import FocusGuard

    driver, _ = make_driver()
    driver.key_down("right")
    calls = {"n": 0}

    def flaky_fg():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient error")
        return False

    guard = FocusGuard(driver, flaky_fg, poll_s=0.01)
    guard.start()
    try:
        deadline = time.monotonic() + 1.0
        while (calls["n"] < 2 or driver.active) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert guard.is_alive() and driver.active == set()
    finally:
        guard.stop()
        guard.join(timeout=1.0)


def test_set_allowed_true_clears_executor_cancel(bridge):
    core, _ = bridge
    core.set_allowed(False)
    assert core.executor.cancel.is_set()
    core.set_allowed(True)
    assert core.allowed and not core.executor.cancel.is_set()
