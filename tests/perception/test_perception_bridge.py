import json
from types import SimpleNamespace
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import numpy as np
import pytest

from src.bridge.server import BridgeServer
from src.capture.capture import FramePacket
from src.perception.observation import ObservationStore
from src.world.localizer import Pose


@pytest.fixture
def server(tmp_path):
    store = ObservationStore()
    packet = FramePacket(np.ones((10, 20, 3), np.uint8), 12.5, 7, "test")
    store.publish(packet, Pose(True, "", 12.5, x=100, feet_y=200), ["left"], "left")
    core = SimpleNamespace(observations=store, perception=SimpleNamespace(latest=None),
                           perception_status=lambda: {"ready": False},
                           capture=SimpleNamespace(get_frame=lambda: packet, last_error=""), allowed=False)
    s = BridgeServer(core, "127.0.0.1", 0, tmp_path / "bridge.json")
    s.start()
    yield s
    s.stop()


def get(server, path, authorized=True):
    headers = {"X-Token": server.token} if authorized else {}
    return urlopen(Request(f"http://127.0.0.1:{server.port}{path}", headers=headers))


def test_coherent_metadata_is_attached_to_exact_png(server):
    with get(server, "/frame?metadata=1") as r:
        meta = json.loads(r.headers["X-Observation"])
        assert meta["timestamp"] == 12.5 and meta["frame_id"] == 7
        assert meta["keys"] == ["left"]
        assert r.read().startswith(b"\x89PNG")


def test_perception_read_only_does_not_need_allow(server):
    with get(server, "/perception") as r:
        assert json.load(r) == {"ready": False}
    with pytest.raises(HTTPError) as exc:
        get(server, "/perception", False)
    assert exc.value.code == 401


@pytest.mark.parametrize("roi", ["-1,0,2,2", "0,0,0,2", "0,0,30,2", "0,0,2", "x,0,2,2"])
def test_frame_roi_is_validated(server, roi):
    with pytest.raises(HTTPError) as exc:
        get(server, "/frame?roi="+roi)
    assert exc.value.code == 400


def test_overlay_without_a_processed_snapshot_is_unavailable(server):
    with pytest.raises(HTTPError) as exc:
        get(server, "/frame?overlay=1")
    assert exc.value.code == 503


def test_new_read_api_does_not_add_write_operations(server):
    with pytest.raises(HTTPError) as exc:
        urlopen(Request(f"http://127.0.0.1:{server.port}/perception", data=b"{}", headers={"X-Token":server.token}))
    assert exc.value.code == 404


def test_old_server_cleanup_does_not_delete_new_instance_token(tmp_path):
    path = tmp_path / "bridge.json"
    old = BridgeServer(SimpleNamespace(), "127.0.0.1", 0, path)
    old.start()
    new = {"url":"http://127.0.0.1:55555", "token":"replacement"}
    path.write_text(json.dumps(new), encoding="utf-8")
    old.stop()
    assert json.loads(path.read_text(encoding="utf-8")) == new


def test_bridge_info_cleanup_happens_before_port_release(tmp_path):
    path = tmp_path/"bridge.json"
    server = BridgeServer(SimpleNamespace(), "127.0.0.1", 0, path)
    server.start()
    close = server.httpd.server_close
    cleanup_seen = []
    def record_close():
        cleanup_seen.append(not path.exists())
        close()
    server.httpd.server_close = record_close
    server.stop()
    assert cleanup_seen == [True]
