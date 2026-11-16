"""Adapter boundaries: original screenshots, calibrated feet, and identity evidence."""
import hashlib
import json
import time
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from src.common.config import ROOT, load_config
from src.minimap.tracker import MinimapResult, MinimapTracker
from src.player.contract import TrackingContext
from src.player.standalone.minimap import StandaloneMinimap
from src.player.standalone.tracker import StandaloneSelfTracker
from src.topology.builder import BuildParams, Physics
from src.topology.cache import load_or_build
from src.world.localizer import Localizer, Pose


def capture(directory):
    directory.mkdir(parents=True, exist_ok=True)
    name = np.full((26, 150, 3), (125, 90, 35), np.uint8)
    cv2.putText(name, 'PLAYER', (12, 20), cv2.FONT_HERSHEY_SIMPLEX, .7, (255, 255, 255), 2)
    (directory/'nametag.png').write_bytes(cv2.imencode('.png', name)[1].tobytes())
    (directory/'medal.png').write_bytes(cv2.imencode('.png', name)[1].tobytes())
    (directory/'meta.json').write_text(json.dumps(dict(
        feet_offset=[-5, -20], medal_offset=[0, 30], client_size=[1366, 768])), encoding='utf-8')
    frame = np.full((768, 1366, 3), 40, np.uint8)
    frame[460:486, 600:750] = name
    return frame


def pose_at(timestamp):
    return Pose(True, '', timestamp, 0., 0., 0., 0., platform_id=1,
                minimap=MinimapResult(True, timestamp=timestamp, confidence=.95), step=(16., 16.))


@pytest.fixture
def tracker(tmp_path):
    frame = capture(tmp_path)
    tracker = StandaloneSelfTracker(tmp_path, {}, 1., [])
    assert tracker.ready, tracker.missing
    yield tracker, frame
    tracker.close()


def test_real_native_name_match_uses_existing_calibrated_feet(tracker, tmp_path):
    item, frame = tracker
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in tmp_path.iterdir()}
    # Native bootstrap runs a background search; each acceptance still uses a fresh frame.
    deadline = time.perf_counter()+3
    index = 0
    while time.perf_counter() < deadline:
        ts = time.perf_counter()
        result = item.update(frame, pose_at(ts), TrackingContext('idle', 0), ts, index)
        if result.seen:
            break
        time.sleep(.03)
        index += 1
    assert result.seen and result.evidence == 'strong' and result.position == 'visual'
    assert result.feet_screen == pytest.approx((670., 453.), abs=1.)
    assert result.feet_world == (0., 0.)
    assert before == {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in tmp_path.iterdir()}


def test_minimap_preserves_navigation_coordinate_system():
    cfg = load_config()
    directory = ROOT/'data/maps/103010000'
    graph = load_or_build(directory, Physics.from_cfg(cfg['physics']), BuildParams.from_cfg(cfg['topology']))
    localizer = Localizer(directory, graph, cfg)
    assert isinstance(localizer.tracker, StandaloneMinimap)
    for index, name in enumerate(('minimap_stand.png', 'minimap_jump.png')):
        frame = cv2.imdecode(np.frombuffer((ROOT/'tests/fixtures'/name).read_bytes(), np.uint8), 1)
        result = localizer.update(frame, float(index+1))
        assert result.ok and result.minimap.offset == (81, 0)
        assert result.minimap.dot_local[0] == pytest.approx(137.5, abs=.6)
        if index == 0:
            assert result.platform_id == 14 and result.feet_y == pytest.approx(696, abs=.5)
        else:
            assert result.platform_id is None and result.rope_id is None
    blank = np.zeros_like(frame)
    assert not localizer.update(blank, 3.).ok


def test_new_minimap_requires_current_artwork_even_if_yellow_detected(monkeypatch):
    from src.minimap.tracker import MinimapParams
    tracker = StandaloneMinimap(ROOT/'data/maps/103010000/minimap.png', MinimapParams.from_cfg(load_config()['minimap']))
    monkeypatch.setattr(tracker.native, 'detect', lambda frame: SimpleNamespace(
        inner_box=(6, 72, 210, 129), is_detected=True, subpixel_pos=(137.5, 42.5)))
    result = tracker.update(np.zeros((768, 1366, 3), np.uint8), 1.)
    assert not result.ok and result.reason == 'standalone_canvas_unmatched'


def test_p19_dark_background_marker_recovered_from_current_artwork():
    from src.minimap.tracker import MinimapParams
    frame = cv2.imread(str(ROOT/'tests/fixtures/standalone-p19-right.png'))
    tracker = StandaloneMinimap(ROOT/'data/maps/200010111/minimap.png',
                               MinimapParams.from_cfg(load_config()['minimap']))
    # Original ring-only detector rejects this real marker: the surrounding
    # sky is dark and bright recovery rays occur on only one side.
    assert not tracker.native.detect(frame).is_detected
    result = tracker.update(frame, 1.)
    assert result.ok and result.confidence >= .7 and not result.ambiguous
    assert result.dot_canvas == pytest.approx((60.5, 54.5))

    # The very same shape baked into the map is scenery, not a player.
    tracker.canvas[52:58, 58:64] = frame[124:130, 64:70]
    assert not tracker.update(frame, 2.).ok


def test_p19_recovery_still_requires_current_map_alignment(monkeypatch):
    from src.minimap.tracker import MinimapParams
    import src.player.standalone.minimap as module
    frame = cv2.imread(str(ROOT/'tests/fixtures/standalone-p19-right.png'))
    tracker = StandaloneMinimap(ROOT/'data/maps/200010111/minimap.png',
                               MinimapParams.from_cfg(load_config()['minimap']))
    monkeypatch.setattr(module, 'match_opaque_viewport', lambda *a: None)
    assert tracker.update(frame, 1.).reason == 'standalone_canvas_unmatched'


def fake_native(item, monkeypatch, *, seen, source, estimated=True, conflict=False):
    item._session, item._shape = 1, (768, 1366)
    native = item.native
    def detect(frame):
        native.last_player_matched_this_frame = seen
        native.last_player_source = source
        native.last_player_timings_ms = {}
        native._player_camera_prior.packet = dict(estimated=estimated, screen=(670., 453.), sigma=(2., 3.))
        native._player_camera_prior.conflicted = conflict
        return True, (670., 453.), (640, 398, 60, 55)
    monkeypatch.setattr(native, 'detect_player', detect)


def test_estimate_needs_identity_and_keeps_visual_evidence_distinct(tracker, monkeypatch):
    item, frame = tracker
    fake_native(item, monkeypatch, seen=False, source='world_camera_estimate')
    ts = time.perf_counter()
    result = item.update(frame, pose_at(ts), TrackingContext('patrol', 1), ts, 1)
    assert result.position == 'unusable' and not result.seen
    item._last_strong = ts-.1
    result = item.update(frame, pose_at(ts), TrackingContext('patrol', 1), ts, 2)
    assert result.position == 'estimated' and not result.seen and result.evidence == 'none'
    assert result.error_screen == (6., 9.) and result.body_box is None


def test_conflict_or_stale_minimap_cannot_publish_attack_coordinates(tracker, monkeypatch):
    item, frame = tracker
    fake_native(item, monkeypatch, seen=True, source='nametag_text', conflict=True)
    ts = time.perf_counter()
    result = item.update(frame, pose_at(ts), TrackingContext('patrol', 1), ts, 1)
    assert result.identity == 'ambiguous' and result.feet_world is None
    result = item.update(frame, pose_at(ts-1), TrackingContext('patrol', 1), ts-1, 2)
    assert result.position == 'unusable' and item._last_strong is None


def test_engine_builds_standalone_tracker_and_follows_map_change(tmp_path):
    from src.perception.engine import PerceptionEngine
    cfg = load_config()
    cfg['character'] = {}
    # 默认已是重写后的识别器；旧识别器留作后备，要显式选择
    cfg['perception']['self_tracking'] = dict(cfg['perception'].get('self_tracking', {}), backend='standalone')
    capture(tmp_path/'player')
    engine = PerceptionEngine(tmp_path, [], cfg)
    try:
        assert isinstance(engine.self_tracker, StandaloneSelfTracker)
        cfg['bot']['map_id'] = 'new-map'
        engine.replace_mobs(engine.mobs)
        assert engine.self_tracker.map_id == 'new-map'
    finally:
        engine.close()


def test_obsolete_backend_key_is_ignored_when_loading_config(tmp_path):
    from src.common import config as app_config
    (tmp_path/'config'/'characters').mkdir(parents=True)
    (tmp_path/'config'/'default.yaml').write_bytes((app_config.CONFIG_DIR/'default.yaml').read_bytes())
    (tmp_path/'config'/'local.yaml').write_text('localization:\n  backend: legacy\n', encoding='utf-8')
    cfg = load_config(tmp_path/'config')
    assert 'backend' not in cfg['localization']


def test_pipeline_never_constructs_map_identification_tracker(monkeypatch, tmp_path):
    import src.perception.engine as engine_module
    def forbidden(*args, **kwargs):
        raise AssertionError('localization used the map-identification MinimapTracker')
    monkeypatch.setattr(MinimapTracker, '__init__', forbidden)
    cfg = load_config()
    cfg['character'] = {}
    directory = ROOT/'data/maps/103010000'
    graph = load_or_build(directory, Physics.from_cfg(cfg['physics']), BuildParams.from_cfg(cfg['topology']))
    localizer = Localizer(directory, graph, cfg)
    frame = cv2.imdecode(np.frombuffer((ROOT/'tests/fixtures/minimap_stand.png').read_bytes(), np.uint8), 1)
    assert localizer.update(frame, time.perf_counter()).ok
    capture(tmp_path/'player')
    engine = engine_module.PerceptionEngine(tmp_path, [], cfg)
    try:
        ts = time.perf_counter()
        engine.self_tracker.update(frame, localizer.update(frame, ts), TrackingContext('idle', 0), ts, 1)
    finally:
        engine.close()


def test_new_other_markers_filter_static_artwork_and_reset_confirmation():
    from src.player.standalone.others import StandaloneOthers
    from src.world.localizer import MapGeometry
    cfg = load_config()['minimap']['others']
    canvas = np.zeros((60, 80, 3), np.uint8)
    canvas[10:14, 10:14] = (0, 0, 255)
    frame = canvas.copy()
    frame[30:34, 20:24] = (0, 0, 255)
    frame[30:34, 40:44] = (0, 140, 255)
    tracker = SimpleNamespace(canvas=canvas, last_native=SimpleNamespace(other_players=[(12,12), (22,32)]))
    adapter = StandaloneOthers(tracker, MapGeometry(0,0,800,600,80,60), 30, cfg, 35)
    mm = MinimapResult(True, inner_box=(0,0,80,60), offset=(0,0), dot_local=(60,50))
    result = adapter.update(frame, mm, 1.)
    assert {dot.kind for dot in result} == {'other', 'party'}
    assert len(result) == 2 and all(not dot.confirmed for dot in result)
    for index in range(cfg['confirm_frames']):
        result = adapter.update(frame, mm, index+2.)
    assert all(dot.confirmed for dot in result)
    adapter.reset()
    assert all(not dot.confirmed for dot in adapter.update(frame, mm, 10.))


@pytest.mark.parametrize('metadata', [[], {'feet_offset':[0,0], 'body_offset':[0,0], 'feature':[]}])
def test_invalid_metadata_does_not_crash_new_backend(tmp_path, metadata):
    capture(tmp_path)
    (tmp_path/'meta.json').write_text(json.dumps(metadata), encoding='utf-8')
    tracker = StandaloneSelfTracker(tmp_path, {}, 1., [])
    try:
        if not isinstance(metadata, dict):
            assert not tracker.ready
    finally:
        tracker.close()
    assert not tracker.ready


def test_narrow_nameplate_without_glyph_identity_is_not_ready(tmp_path):
    capture(tmp_path)
    narrow = np.full((18, 45, 3), (125, 90, 35), np.uint8)
    cv2.putText(narrow, 'AB', (6, 14), cv2.FONT_HERSHEY_SIMPLEX, .45, (255, 255, 255), 1)
    (tmp_path/'nametag.png').write_bytes(cv2.imencode('.png', narrow)[1].tobytes())
    tracker = StandaloneSelfTracker(tmp_path, {}, 1., [])
    try:
        assert not tracker.ready and any('45px' in m and '48px' in m for m in tracker.missing)
        assert tracker.update(narrow, None, TrackingContext('idle', 0), 1., 1).reason == 'templates_missing'
    finally:
        tracker.close()


def test_minimap_dropout_resets_marker_confirmation():
    cfg = load_config()
    directory = ROOT/'data/maps/103010000'
    graph = load_or_build(directory, Physics.from_cfg(cfg['physics']), BuildParams.from_cfg(cfg['topology']))
    localizer = Localizer(directory, graph, cfg)
    calls = []
    localizer.others.reset = lambda: calls.append(1)
    assert not localizer.update(np.zeros((768, 1366, 3), np.uint8), 1.).ok
    assert calls


def test_empty_template_is_reported_as_missing(tmp_path):
    capture(tmp_path)
    (tmp_path/'nametag.png').write_bytes(b'')
    tracker = StandaloneSelfTracker(tmp_path, {}, 1., [])
    try:
        assert not tracker.ready and tracker.missing
    finally:
        tracker.close()


def blocked_native(item, monkeypatch, *, source, found=True, estimated=True):
    item._session, item._shape = 1, (768, 1366)
    native = item.native
    def detect(frame):
        native.last_player_matched_this_frame = False
        native.last_player_source = source
        native.last_player_timings_ms = {}
        native._player_camera_prior.packet = dict(estimated=estimated, screen=(670., 453.), sigma=(2., 3.))
        native._player_camera_prior.conflicted = False
        native.feature_identity_blocked = True            # pending / motion-vetoed hat
        return (True, (670., 453.), (640, 398, 60, 55)) if found else (False, None, None)
    monkeypatch.setattr(native, 'detect_player', detect)


def test_blocked_hat_keeps_the_cores_camera_estimate(tracker, monkeypatch):
    """The core only marks a blocked hat as not visually fresh; its estimate stays."""
    item, frame = tracker
    item._last_strong = time.perf_counter()-.1
    blocked_native(item, monkeypatch, source='world_camera_estimate')
    ts = time.perf_counter()
    result = item.update(frame, pose_at(ts), TrackingContext('patrol', 1), ts, 1)
    assert result.position == 'estimated' and not result.seen and result.identity == 'locked'
    assert result.diag['feature_blocked'] is True


@pytest.mark.parametrize('found, estimated', [(False, True), (True, False)])
def test_blocked_hat_without_estimate_is_ambiguous(tracker, monkeypatch, found, estimated):
    item, frame = tracker
    item._last_strong = time.perf_counter()-.1
    blocked_native(item, monkeypatch, source='world_camera_estimate', found=found, estimated=estimated)
    ts = time.perf_counter()
    result = item.update(frame, pose_at(ts), TrackingContext('patrol', 1), ts, 1)
    assert result.identity == 'ambiguous' and result.position == 'unusable'


def test_identity_policy_switch_reaches_the_core(tmp_path):
    capture(tmp_path)
    for cfg, policy in (({}, 'strict'), ({'identity_policy': 'balanced'}, 'balanced')):
        item = StandaloneSelfTracker(tmp_path, cfg, 1., [])
        try:
            assert item.ready and item.policy == policy and item.native.feature_identity.policy == policy
        finally:
            item.close()
    assert load_config()['perception']['self_tracking']['identity_policy'] == 'strict'
    wrong = StandaloneSelfTracker(tmp_path, {'identity_policy': 'loose'}, 1., [])
    assert not wrong.ready and 'identity_policy' in wrong.missing[0]
