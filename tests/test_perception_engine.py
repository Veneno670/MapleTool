import copy
import json
import threading
from dataclasses import replace
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from src.capture.capture import FramePacket
from src.common.config import load_config
from src.perception.observation import ObservationStore
from src.perception.mobs import MobDetection
from src.player.contract import SelfObservation, TrackingContext
from src.world.localizer import Pose
from src.perception.engine import PerceptionEngine, PerceptionLoop
from src.perception.attack import AttackView
from src.perception.tracker import TrackedMob


def config():
    """最小感知配置：沿用真实 default.yaml 的感知段，避免测试里重复维护阈值。"""
    perception = copy.deepcopy(load_config()["perception"])
    perception.update(screen_to_world=1., stale_s=.5, tracker={})
    perception['parallel_detection'] = False
    return {"perception": perception,
            "skills": {"thunderbolt": {"range": {"lt": [-170, -70], "rb": [170, 70]}}}}


def observation(ts=1., ok=True, context=TrackingContext('patrol', 0)):
    store = ObservationStore()
    store.publish(FramePacket(np.zeros((100, 200, 3), np.uint8), ts, int(ts*10), "test"),
                  Pose(ok, "" if ok else "lost", ts, x=100., feet_y=200.), [], "left", context)
    return store.latest


class FakeSelfTracker:
    """假人物识别：默认每帧给出强证据的视觉位置；可按需失效或抛错。"""

    def __init__(self, feet=(100., 60.), world=(100., 200.)):
        self.feet, self.world = feet, world
        self.lost = False
        self.ready = True
        self.calls = []
        self.resets = []

    def reset(self, reason):
        self.resets.append(reason)

    def update(self, frame, pose, context, ts, frame_id, mob_boxes=()):
        self.calls.append((frame, ts, context, frame_id, tuple(mob_boxes)))
        if self.lost or not pose.ok or not isinstance(context, TrackingContext):
            return SelfObservation(ts=ts, frame_id=frame_id, identity='lost', seen=False,
                                   evidence='none', position='unusable', reason='lost_timeout')
        return SelfObservation(ts=ts, frame_id=frame_id, identity='locked', seen=True,
                               evidence='strong', position='visual', feet_screen=self.feet,
                               feet_world=self.world, error_screen=(0., 0.),
                               nametag_box=(80, 50, 50, 16), reason='tracked_strong')


def engine(tmp_path, tracker=None):
    e = PerceptionEngine(tmp_path, [], config())
    e.self_tracker = tracker or FakeSelfTracker()
    e.mobs = SimpleNamespace(detect=lambda f, t: [MobDetection("0130100", (110, 30, 20, 30), .9, "move", t)],
                             last_error="", attack_overlap_area=600)
    return e


def test_parallel_detectors_overlap_and_preserve_same_frame(tmp_path):
    e = engine(tmp_path)
    e.cfg['parallel_detection'] = True
    barrier = threading.Barrier(2, timeout=2)
    obs = observation()
    player_update = e.self_tracker.update
    mob_detect = e.mobs.detect

    def player(frame, pose, context, ts, frame_id, mob_boxes=()):
        assert frame is obs.packet.image and ts == obs.packet.timestamp
        barrier.wait()
        return player_update(frame, pose, context, ts, frame_id, mob_boxes)

    def mobs(frame, ts):
        assert frame is obs.packet.image and ts == obs.packet.timestamp
        barrier.wait()
        return mob_detect(frame, ts)

    e.self_tracker.update, e.mobs.detect = player, mobs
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
    original = e.self_tracker.update

    def mobs(frame, ts):
        started.set()
        assert release.wait(2)
        finished.set()
        return []

    def player(frame, pose, context, ts, frame_id, mob_boxes=()):
        assert started.wait(2)
        release.set()
        raise ValueError('player failed')

    e.mobs.detect, e.self_tracker.update = mobs, player
    try:
        with pytest.raises(ValueError, match='player failed'):
            e.process(observation())
        assert finished.is_set()
        e.self_tracker.update = original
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
        assert 'map_changed' in e.self_tracker.resets
        assert not e.process(observation(1.01)).mobs
    finally:
        e.close()


def test_engine_projects_only_same_frame_and_exposes_json(tmp_path):
    e = engine(tmp_path)
    snapshot = e.process(observation())
    result = snapshot.brief(now=1.1)
    assert result["mobs"][0]["world"] == (120., 200.)
    assert result["mobs"][0]["in_range"]
    assert result["self"]["position"] == "visual" and result["projection_source"] == "visual"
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
    e.self_tracker.lost = True
    result = e.process(observation(1.1)).brief(now=1.1)
    assert result["self"]["position"] == "unusable"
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


@pytest.mark.parametrize('backend,minimap,player', [
    ('legacy', 'MinimapTracker', 'SelfTracker'),
    ('standalone', 'StandaloneMinimap', 'StandaloneSelfTracker')])
def test_startup_log_names_constructed_recognizers(tmp_path, backend, minimap, player):
    from src.core import ConsoleCore
    cfg = load_config()
    cfg["runtime"]["dir"] = str(tmp_path)
    cfg["bot"]["map_id"] = "103010000"
    cfg["window"]["title"] = "__not_a_game__"
    cfg["localization"]["backend"] = backend
    core = ConsoleCore(cfg, input_backend=SimpleNamespace(send=lambda key, down: None))
    try:
        summary = core.localization_summary()
        assert f'人物与小地图识别={backend}' in summary
        assert f'小地图={minimap}，' in summary and f'人物={player}，' in summary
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


# 真实识别 → 投影 → 两次检测之间的外推：用完整模板与结构化背景跑真实管线。
def real_scene(tmp_path):
    player_dir = tmp_path / "player"
    mob_dir = tmp_path / "mobs" / "0130100"
    player_dir.mkdir()
    mob_dir.mkdir(parents=True)
    tag = np.full((18, 48, 3), (155, 70, 25), np.uint8)
    cv2.putText(tag, 'ABCD', (4, 14), cv2.FONT_HERSHEY_SIMPLEX, .45, (245, 245, 245), 1,
                cv2.LINE_AA)
    medal = np.random.default_rng(5).integers(0, 255, (16, 40, 3), dtype=np.uint8)
    sprite = np.zeros((48, 44, 4), np.uint8)
    sprite[:, :, :3] = np.random.default_rng(43).integers(0, 255, (48, 44, 3), dtype=np.uint8)
    sprite[3:45, 4:40, 3] = 255
    cv2.imwrite(str(player_dir / "nametag.png"), tag)
    cv2.imwrite(str(player_dir / "medal.png"), medal)
    (player_dir / "meta.json").write_text(json.dumps({
        "character": "测试", "medal_offset": [0., 18.], "feet_offset": [-4., -14.]}))
    cv2.imwrite(str(mob_dir / "stand_0.png"), sprite)
    (mob_dir / "meta.json").write_text(json.dumps({"frames": [
        {"file": "stand_0.png", "action": "stand", "origin": [12, 45], "size": [44, 48]}]}))
    cfg = config()
    cfg['perception']['tracker'] = {"ema_alpha": 1, "velocity_alpha": 1, "damping": 1}
    engine_ = PerceptionEngine(tmp_path, ["0130100"], cfg)

    background = np.zeros((300, 460, 3), np.uint8)
    yy, xx = np.mgrid[0:300, 0:460]
    background[:] = np.dstack([(xx * 255 // 460), (yy * 255 // 300),
                               ((xx + yy) * 255 // 760)]).astype(np.uint8)
    rng = np.random.default_rng(11)
    for _ in range(200):
        x, y = int(rng.integers(0, 420)), int(rng.integers(0, 260))
        cv2.rectangle(background, (x, y), (x + int(rng.integers(8, 40)),
                                            y + int(rng.integers(6, 30))),
                      tuple(int(v) for v in rng.integers(0, 255, 3)), -1)

    def shot(ts, camera=0, mob_x=300, visible=True, feet=(380., 260.)):
        image = background.copy()
        if camera:
            matrix = np.float32([[1, 0, -camera], [0, 1, 0]])
            image = cv2.warpAffine(image, matrix, (460, 300), borderMode=cv2.BORDER_REPLICATE)
        center = (feet[0] + camera - (-4.), feet[1] - (-14.))
        tx = int(round(center[0] - 24))
        ty = int(round(center[1] - 9))
        image[ty:ty + 18, tx:tx + 48] = tag
        my = int(round(center[1] + 18 - 8))
        mx = int(round(center[0] - 20))
        image[my:my + 16, mx:mx + 40] = medal
        if visible:
            mask = sprite[:, :, 3] > 0
            image[60:108, mob_x + camera:mob_x + camera + 44][mask] = sprite[:, :, :3][mask]
        store = ObservationStore()
        store.publish(FramePacket(image, ts, int(ts * 1000), "test"),
                      Pose(True, "", ts, x=100, feet_y=200), [], "right")
        return store.latest

    return engine_, shot


def test_real_recognition_drives_projection_and_between_detection_prediction(tmp_path):
    engine_, shot = real_scene(tmp_path)
    try:
        first = engine_.process(shot(1.))
        assert first.self_obs.position == 'unusable'          # 单帧不建立身份
        for index in range(2, 5):
            snapshot = engine_.process(shot(1. + index * .2))
        assert snapshot.self_obs.identity == 'locked'
        assert snapshot.self_obs.position == 'visual'
        assert snapshot.self_obs.feet_screen[0] == pytest.approx(380, abs=6)
        assert snapshot.brief(now=snapshot.observation.packet.timestamp)['projection_source'] == 'visual'
        assert len(snapshot.mobs) == 1 and snapshot.mobs[0].world is not None
        world = snapshot.mobs[0].world
        # 镜头右移 20（背景与人物一起右移）：两次检测之间仍能按镜头模型外推
        shifted = engine_.process(shot(2.0, camera=20, visible=False), detect_mobs=False)
        assert shifted.self_obs.position == 'visual'
        assert shifted.self_obs.feet_screen[0] == pytest.approx(400, abs=6)
        assert shifted.mobs[0].world == pytest.approx(world, abs=8)
        assert not engine_.process(shot(2.35, camera=20, visible=False),
                                   detect_mobs=False).mobs[0].fresh
    finally:
        engine_.close()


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
