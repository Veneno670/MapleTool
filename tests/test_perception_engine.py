import json
import threading
from dataclasses import replace
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from src.capture.capture import FramePacket
from src.perception.observation import ObservationStore
from src.perception.player import PlayerView
from src.perception.mobs import MobDetection
from src.world.localizer import Pose
from src.perception.engine import PerceptionEngine, PerceptionLoop
from src.perception.attack import AttackView
from src.perception.tracker import TrackedMob


def observation(ts=1., ok=True):
    store = ObservationStore()
    store.publish(FramePacket(np.zeros((100, 200, 3), np.uint8), ts, int(ts*10), "test"),
                  Pose(ok, "" if ok else "lost", ts, x=100., feet_y=200.), [], "left")
    return store.latest


def engine(tmp_path):
    cfg = {"perception": {"screen_to_world": 1., "stale_s": .5, "tracker": {}},
           "skills": {"thunderbolt": {"range": {"lt": [-170, -70], "rb": [170, 70]}}}}
    e = PerceptionEngine(tmp_path, [], cfg)
    e.player = SimpleNamespace(detect=lambda f, t, facing, world=None: PlayerView(True, feet=(100, 60), facing=facing, ts=t))
    e.mobs = SimpleNamespace(detect=lambda f, t: [MobDetection("0130100", (110, 30, 20, 30), .9, "move", t)],
                             last_error="", attack_overlap_area=600)
    return e


def test_parallel_detectors_overlap_and_preserve_same_frame(tmp_path):
    e = engine(tmp_path)
    e.cfg['parallel_detection'] = True
    barrier = threading.Barrier(2, timeout=2)
    obs = observation()
    player_detect, mob_detect = e.player.detect, e.mobs.detect

    def player(frame, ts, facing, world=None):
        assert frame is obs.packet.image and ts == obs.packet.timestamp
        barrier.wait()
        return player_detect(frame, ts, facing)

    def mobs(frame, ts):
        assert frame is obs.packet.image and ts == obs.packet.timestamp
        barrier.wait()
        return mob_detect(frame, ts)

    e.player.detect, e.mobs.detect = player, mobs
    try:
        result = e.process(obs).brief(now=1.1)
        assert result['mobs'][0]['world'] == (120., 200.)
        assert result['mobs'][0]['in_range']
    finally:
        if hasattr(e, 'close'):
            e.close()


def test_parallel_player_failure_drains_worker_before_next_frame(tmp_path):
    e = engine(tmp_path)
    e.cfg['parallel_detection'] = True
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    original = e.player.detect

    def mobs(frame, ts):
        started.set()
        assert release.wait(2)
        finished.set()
        return []

    def player(frame, ts, facing, world=None):
        assert started.wait(2)
        release.set()
        raise ValueError('player failed')

    e.mobs.detect, e.player.detect = mobs, player
    try:
        with pytest.raises(ValueError, match='player failed'):
            e.process(observation())
        assert finished.is_set()
        e.player.detect = original
        assert e.process(observation(2)).observation.packet.timestamp == 2
    finally:
        if hasattr(e, 'close'):
            e.close()


def test_parallel_detector_error_recovers_and_close_rejects_new_work(tmp_path):
    e = engine(tmp_path)
    e.cfg['parallel_detection'] = True
    detect = e.mobs.detect

    def fail(frame, ts):
        raise ValueError('mob failed')

    try:
        e.mobs.detect = fail
        with pytest.raises(ValueError, match='mob failed'):
            e.process(observation())
        e.mobs.detect = detect
        assert len(e.process(observation(2)).mobs) == 1
        # Prediction frames do not call the failing detector.
        e.mobs.detect = fail
        assert e.process(observation(2.01), detect_mobs=False).mobs[0].last_seen == 2
    finally:
        e.close()
    e.close()
    with pytest.raises(RuntimeError, match='已关闭'):
        e.process(observation(3))


@pytest.mark.parametrize('parallel', [False, True])
def test_map_replacement_clears_previous_tracks(tmp_path, parallel):
    e = engine(tmp_path)
    e.cfg['parallel_detection'] = parallel
    try:
        assert e.process(observation()).mobs
        e.replace_mobs(SimpleNamespace(detect=lambda f, t: [], last_error=''))
        assert not e.process(observation(1.01)).mobs
    finally:
        e.close()


def test_engine_projects_only_same_frame_and_exposes_json(tmp_path):
    e = engine(tmp_path)
    snapshot = e.process(observation())
    result = snapshot.brief(now=1.1)
    assert result["mobs"][0]["world"] == (120., 200.)
    assert result["mobs"][0]["in_range"]
    assert result["player"]["facing"] == "left"
    json.dumps(result, allow_nan=False)


def test_overlap_threshold_follows_replaced_templates_and_world_scale(tmp_path):
    e = engine(tmp_path)
    e.cfg['screen_to_world'] = 2
    result = e.process(observation()).brief(now=1.1)
    assert result['attack']['min_overlap_area'] == 2400
    assert result['mobs'][0]['min_overlap_area'] == 2400
    assert result['mobs'][0]['in_range']
    e.replace_mobs(SimpleNamespace(detect=e.mobs.detect, last_error='', attack_overlap_area=1500))
    result = e.process(observation(1.1)).brief(now=1.2)
    assert result['attack']['min_overlap_area'] == 6000
    assert not result['mobs'][0]['in_range']


def test_workspace_overlay_uses_green_for_fresh_mobs_outside_attack_range(tmp_path):
    e=engine(tmp_path)
    e.skill={'range':{'lt':[-1,-1],'rb':[1,1]}}
    snapshot=e.process(observation())
    assert not snapshot.brief(now=1.1)['mobs'][0]['in_range']
    pixels=snapshot.workspace_overlay(now=1.1)
    assert list(pixels[40,110])==[0,255,0]


def test_api_freshness_expires_without_new_frames(tmp_path):
    e = engine(tmp_path)
    result = e.process(observation()).brief(now=1.501)
    assert result["stale"]
    assert not result["mobs"][0]["fresh"]
    assert not result["mobs"][0]["in_range"]
    assert result["attack"]["in_range"] == ()
    assert result["attack"]["box_world"] is None


def test_missing_pose_does_not_publish_attack_world(tmp_path):
    e = engine(tmp_path)
    result = e.process(observation(ok=False)).brief(now=1.)
    assert result["mobs"][0]["world"] is None
    assert result["attack"]["box_world"] is None


def test_lost_player_clears_projection_and_old_world_tracks(tmp_path):
    e = engine(tmp_path)
    e.process(observation())
    e.player.detect = lambda f, t, facing, world=None: PlayerView(False, facing=facing, ts=t)
    result = e.process(observation(1.1)).brief(now=1.1)
    assert result["mobs"][0]["world"] is None
    assert not result["mobs"][0]["in_range"]


def test_overlay_is_a_copy_of_processed_frame(tmp_path):
    e = engine(tmp_path)
    snapshot = e.process(observation())
    drawn = snapshot.overlay(now=1.)
    assert np.any(drawn)
    assert not np.any(snapshot.observation.packet.image)


def test_missing_map_keeps_console_diagnostic_bridge_available(tmp_path):
    from src.core import ConsoleCore
    from src.common.config import load_config
    cfg = load_config()
    cfg["runtime"]["dir"] = str(tmp_path)
    cfg["bot"]["map_id"] = "missing-map-for-test"
    cfg["window"]["title"] = "__not_a_game__"
    core = ConsoleCore(cfg, input_backend=SimpleNamespace(send=lambda key, down: None))
    try:
        assert not core.pose()["ok"]
        assert core.perception_status()["ready"] is False
    finally:
        core.shutdown()


def test_api_reselects_nearest_outside_after_previous_nearest_expires(tmp_path):
    snapshot = engine(tmp_path).process(observation())
    tracks = (
        TrackedMob(1, "a", (0, 0, 20, 20), .9, "move", 1, .6, (0, 0), (280, 200), (270, 180, 20, 20), True),
        TrackedMob(2, "a", (0, 0, 20, 20), .9, "move", 1, .9, (0, 0), (310, 200), (300, 180, 20, 20), True),
        TrackedMob(3, "a", (0, 0, 20, 20), .9, "move", 1, .9, (0, 0), (100, 200), (90, 180, 20, 20), True))
    snapshot = replace(snapshot, mobs=tracks, attack=AttackView((-70, 130, 340, 140), None, (3,), 1))
    assert snapshot.brief(now=1.05)["attack"]["nearest_outside"] == 1
    result = snapshot.brief(now=1.11)
    assert result["attack"]["nearest_outside"] == 2
    assert result["attack"]["in_range"] == (3,)


def real_scene(tmp_path):
    player_dir = tmp_path / "player"
    mob_dir = tmp_path / "mobs" / "0130100"
    player_dir.mkdir()
    mob_dir.mkdir(parents=True)
    rng = np.random.default_rng(871)
    tag = np.full((18, 48, 3), (155, 70, 25), np.uint8)
    tag[rng.random((18, 48)) > .7] = (240, 240, 240)
    sprite = np.zeros((48, 44, 4), np.uint8)
    sprite[:, :, :3] = np.random.default_rng(43).integers(0, 255, (48, 44, 3), dtype=np.uint8)
    sprite[3:45, 4:40, 3] = 255
    cv2.imwrite(str(player_dir / "nametag.png"), tag)
    cv2.imwrite(str(mob_dir / "stand_0.png"), sprite)
    (mob_dir / "meta.json").write_text(json.dumps({"frames": [
        {"file": "stand_0.png", "action": "stand", "origin": [12, 45], "size": [44, 48]}]}))
    cfg = {"perception": {"screen_to_world": 1, "tracker": {"ema_alpha": 1, "velocity_alpha": 1, "damping": 1}},
           "skills": {"thunderbolt": {"range": {"lt": [-170, -70], "rb": [170, 70]}}}}
    e = PerceptionEngine(tmp_path, ["0130100"], cfg)
    def shot(ts, camera=0, mob_x=250, visible=True):
        image = np.full((240, 400, 3), 35, np.uint8)
        image[121:139, 176+camera:224+camera] = tag
        if visible:
            mask = sprite[:, :, 3] > 0
            image[60:108, mob_x:mob_x+44][mask] = sprite[:, :, :3][mask]
        store = ObservationStore()
        store.publish(FramePacket(image, ts, int(ts*1000), "test"),
                      Pose(True, "", ts, x=100, feet_y=200), [], "right")
        return store.latest
    return e, shot


def test_real_inter_scan_prediction_uses_new_player_camera_without_new_hit(tmp_path):
    e, shot = real_scene(tmp_path)
    first = e.process(shot(1))
    assert first.player.found and len(first.mobs) == 1
    second = e.process(shot(1.1, mob_x=260))
    predicted = e.process(shot(1.15, camera=20, visible=False), detect_mobs=False)
    assert predicted.player.feet == pytest.approx((220, 121), abs=1)
    assert predicted.mobs[0].last_seen == 1.1
    assert predicted.mobs[0].track_id == second.mobs[0].track_id
    assert predicted.mobs[0].bbox[0] == pytest.approx(285, abs=1)
    assert predicted.mobs[0].world[0] == pytest.approx(177, abs=1)
    assert predicted.observation.packet.timestamp == 1.15
    assert not e.process(shot(1.600001, visible=False), detect_mobs=False).mobs[0].fresh


def test_loop_limits_real_detection_and_processes_inter_scan_observations(tmp_path):
    e, shot = real_scene(tmp_path)
    store = SimpleNamespace(latest=shot(1))
    loop = PerceptionLoop(store, e, fps=12, tracking_fps=24)
    loop._process_latest(10)
    first_id = loop.latest.mobs[0].track_id
    store.latest = shot(1.05, camera=20, visible=False)
    loop._process_latest(10.05)
    assert loop.latest.mobs[0].last_seen == 1
    assert loop.latest.mobs[0].bbox[0] == pytest.approx(270, abs=1)
    store.latest = shot(1.1, camera=20, mob_x=270)
    loop._process_latest(10.1)
    assert loop.latest.mobs[0].last_seen == 1.1
    assert loop.latest.mobs[0].track_id == first_id
    # 倒退帧忽略；新帧在墙钟未到检测间隔时只外推。
    store.latest = shot(1.09)
    loop._process_latest(10.2)
    assert loop.latest.observation.packet.timestamp == 1.1
    store.latest = shot(1.2, camera=20, visible=False)
    loop._process_latest(10.11)
    assert loop.latest.mobs[0].last_seen == 1.1
    assert loop._detection_count == 2 and loop._tracking_count == 4


@pytest.mark.parametrize("source_fps", [24, 26, 30])
def test_detection_schedule_keeps_twelve_hz_with_quantized_frames(source_fps):
    class FakeEngine:
        def process(self, observation, detect_mobs=True):
            return SimpleNamespace(error="")
    store = SimpleNamespace(latest=None)
    loop = PerceptionLoop(store, FakeEngine(), fps=12, tracking_fps=24)
    for tick in range(2400):
        now = tick * (1/24 + .0001)
        ts = int(now*source_fps)/source_fps
        store.latest = SimpleNamespace(packet=SimpleNamespace(timestamp=ts))
        loop._process_latest(now)
    assert 11.5 <= loop._detection_count/now <= 12.2
