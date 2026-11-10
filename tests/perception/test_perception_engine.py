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

    def update(self, frame, pose, context, ts, frame_id, mob_boxes=(), keys=()):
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

    def player(frame, pose, context, ts, frame_id, mob_boxes=(), keys=()):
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

    def player(frame, pose, context, ts, frame_id, mob_boxes=(), keys=()):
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


def test_startup_log_names_constructed_recognizers(tmp_path):
    from src.core import ConsoleCore
    cfg = load_config()
    cfg["runtime"]["dir"] = str(tmp_path)
    cfg["bot"]["map_id"] = "103010000"
    cfg["window"]["title"] = "__not_a_game__"
    core = ConsoleCore(cfg, input_backend=SimpleNamespace(send=lambda key, down: None))
    try:
        summary = core.localization_summary()
        assert '小地图=StandaloneMinimap，' in summary and '人物=StandaloneSelfTracker，' in summary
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


def test_new_frame_wakes_the_loop_instead_of_waiting_for_the_poll_grid():
    """新帧发布后马上处理：定时轮询平均要多等半个周期；测谎降频期间不被新帧叫醒。"""
    import time
    from src.perception.observation import ObservationStore

    delays = []

    class FakeEngine:
        def process(self, observation, detect_mobs=True):
            delays.append(time.perf_counter()-observation.packet.timestamp)
            return SimpleNamespace(error="")

        def close(self):
            pass

    class Store(ObservationStore):
        def push(self):
            with self._lock:
                self._latest = SimpleNamespace(packet=SimpleNamespace(timestamp=time.perf_counter()))
            for listener in list(self._listeners):
                listener()

    store = Store()
    loop = PerceptionLoop(store, FakeEngine(), fps=12, tracking_fps=10)     # 轮询周期 100ms
    loop.start()
    try:
        for _ in range(12):
            time.sleep(.117)        # 与轮询栅格不同步的帧间隔
            store.push()
        time.sleep(.05)
        assert len(delays) >= 10 and sorted(delays)[len(delays)//2] < .02
        loop.set_lie_detector(True, tracking_fps=2)
        time.sleep(.6)
        seen = len(delays)
        for _ in range(5):
            time.sleep(.03)
            store.push()
        assert len(delays)-seen <= 1
    finally:
        loop.stop()


def test_suspended_mob_detection_keeps_tracking_and_detects_right_after_resume():
    calls = []

    class FakeEngine:
        def process(self, observation, detect_mobs=True):
            calls.append(detect_mobs)
            return SimpleNamespace(error="")
    store = SimpleNamespace(latest=None)
    loop = PerceptionLoop(store, FakeEngine(), fps=12, tracking_fps=24)

    def frame(now):
        store.latest = SimpleNamespace(packet=SimpleNamespace(timestamp=now))
        loop._process_latest(now)
    frame(0.)
    loop.set_lie_detector(True)
    for tick in range(1, 49):          # 2 秒：只跟踪不检测
        frame(tick / 24)
    assert calls[0] is True and not any(calls[1:]) and len(calls) == 49
    assert not loop.throttled          # 没给 tracking_fps 就不降频
    loop.set_lie_detector(False)
    frame(2.01)                        # 恢复后的第一帧立即检测，不等原检测栅格
    assert calls[-1] is True and not loop.mobs_suspended


def test_lie_detector_throttles_tracking_and_wakes_immediately_on_exit():
    import time
    stamps = []

    class FakeEngine:
        def process(self, observation, detect_mobs=True):
            stamps.append((time.perf_counter(), detect_mobs))
            return SimpleNamespace(error="")

        def close(self):
            pass

    class Store:
        @property
        def latest(self):   # 每次取都是新帧：循环频率完全由周期决定
            return SimpleNamespace(packet=SimpleNamespace(timestamp=time.perf_counter()))
    loop = PerceptionLoop(Store(), FakeEngine(), fps=12, tracking_fps=30)
    loop.set_lie_detector(True, tracking_fps=5)
    assert loop.throttled and loop.mobs_suspended
    loop.start()
    try:
        time.sleep(1.05)
        slow = len(stamps)
        assert 4 <= slow <= 7 and not any(d for _, d in stamps)
        exited = time.perf_counter()
        loop.set_lie_detector(False)
        deadline = exited + 1.
        while len(stamps) == slow and time.perf_counter() < deadline:
            time.sleep(.005)
        assert stamps[slow][0] - exited < .1 and stamps[slow][1] is True   # 不等完 0.2s 周期
        time.sleep(.5)
        assert len(stamps) - slow >= 10 and not loop.throttled             # 回到 30 次/秒
    finally:
        loop.stop()
    assert not loop.is_alive()


def test_lie_detector_tracking_fps_never_speeds_the_loop_up():
    loop = PerceptionLoop(None, None, fps=12, tracking_fps=24)
    loop.set_lie_detector(True, tracking_fps=100)
    assert loop._slow_period == loop.period
    loop.set_lie_detector(True, pause_mobs=False, tracking_fps=5)
    assert not loop.mobs_suspended and loop.throttled


def test_workspace_overlay_draws_chase_zone_in_its_own_color(tmp_path):
    """总览标注：战斗循环给出的追怪范围（世界坐标）按同帧锚点画到屏幕上，颜色与攻击框不同。"""
    e = engine(tmp_path)
    snapshot = e.process(observation())
    me = snapshot.brief(now=1.)['self']
    fx, fy = me['feet_world']
    zone = ({'box_world': (fx-60, fy-30, 120, 60), 'color': (255, 200, 0), 'label': 'CHASE',
             'line_world': ((fx-50, fy), (fx+50, fy))},)
    plain = snapshot.workspace_overlay(now=1.)
    drawn = snapshot.workspace_overlay(now=1., extras=zone)
    changed = np.argwhere(np.any(drawn != plain, axis=2))
    assert len(changed)
    assert any(list(drawn[y, x]) == [255, 200, 0] for y, x in changed[:200])


def test_eval_frames_get_raw_detections_with_map_metadata(tmp_path):
    e = engine(tmp_path)
    e.runtime_cfg = {'bot': {'map_id': '200010111'}}
    e.mobs.templates = [SimpleNamespace(mob_id='0130100'), SimpleNamespace(mob_id='0130100')]
    calls = []
    e.mob_eval_frames = SimpleNamespace(observe=lambda image, dets, ts, mode, extra: calls.append((dets, ts, mode, extra)))
    e.process(observation())
    e.process(observation(2.), detect_mobs=False)        # 只追踪不检测的帧不送
    assert len(calls) == 1
    dets, ts, mode, extra = calls[0]
    assert dets[0].mob_id == '0130100' and ts == 1. and mode == 'patrol'
    assert extra == {'frame_id': 10, 'map_id': '200010111', 'mob_ids': ['0130100'], 'feet_screen': [100., 60.]}


def test_spawn_fade_detections_join_the_tracker_on_detection_frames(tmp_path):
    e = engine(tmp_path)
    e.mobs = SimpleNamespace(detect=lambda f, t: [], last_error="", attack_overlap_area=600)
    calls, noted = [], []

    def detect(image, ts, projection, detections, live_mobs):
        calls.append((ts, detections))
        return [MobDetection("5120001", (130, 20, 20, 30), .9, "stand", ts)]
    e.spawn_fade = SimpleNamespace(detect=detect, note_tracks=lambda mobs, ts: noted.append(ts),
                                   reset=lambda: calls.append('reset'), events=[])
    snapshot = e.process(observation())
    assert [m.mob_id for m in snapshot.mobs] == ["5120001"] and snapshot.mobs[0].fresh
    assert calls == [(1., [])] and noted == [1.]
    e.process(observation(2.), detect_mobs=False)                                   # 只跟踪的帧不跑
    e.process(observation(3., context=TrackingContext('idle', 0)))                  # 空闲不跑
    e.self_tracker.lost = True
    e.process(observation(4.))                                                      # 没有投影不跑
    assert len(calls) == 1
    e.replace_mobs(e.mobs)
    assert calls[-1] == 'reset'


def test_spawn_fade_error_does_not_break_perception(tmp_path):
    e = engine(tmp_path)

    def broken(*args):
        raise RuntimeError('boom')
    e.spawn_fade = SimpleNamespace(detect=broken, note_tracks=lambda *a: None, reset=lambda: None, events=[])
    assert [m.mob_id for m in e.process(observation()).mobs] == ["0130100"]
    assert e.process(observation(2.)).mobs
