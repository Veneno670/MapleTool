from dataclasses import replace
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from src.perception.player import PlayerView
from src.perception.mobs import MobDetection
from src.perception.projection import WorldProjection
from src.perception.tracker import MobTracker


def test_projection_loss_and_recovery_preserve_id_and_first_seen():
    tracker = MobTracker({})
    p = WorldProjection((100, 100), (1000, 500), 1)
    def d(ts): return [MobDetection('a', (120, 80, 30, 30), .9, 'stand', ts)]
    a = tracker.update(d(1), 1, p)[0]
    b = tracker.update(d(1.1), 1.1, None)[0]
    c = tracker.update(d(1.2), 1.2, p)[0]
    assert a.track_id == b.track_id == c.track_id
    assert b.world is None and c.world == a.world
    assert c.first_seen == 1


def test_visual_bridge_compensates_camera_and_expires():
    from src.perception.continuity import PlayerContinuity
    rng = np.random.default_rng(8)
    image = rng.integers(0, 256, (400, 600, 3), dtype=np.uint8)
    moved = cv2.warpAffine(image, np.float32([[1, 0, -12], [0, 1, 5]]), (600, 400))
    bridge = PlayerContinuity({'max_s': .4})
    player = PlayerView(True, feet=(300, 200), ts=1, source='nametag')
    pose = SimpleNamespace(ok=True, x=1000, feet_y=500, platform_id=1, rope_id=None, t=1)
    bridge.update(image, player, pose, True, 1, 1)
    missing = PlayerView(False)
    pose.x = 1020; pose.t = 1.1
    result = bridge.update(moved, missing, pose, True, 1.1, 1)
    assert result.found and result.source == 'continuity'
    assert np.allclose(result.feet, (308, 205), atol=1)
    pose.t = 1.5
    assert not bridge.update(moved, missing, pose, True, 1.5, 1).found


def test_bridge_rejects_untrusted_pose_or_unsupported_image_motion():
    from src.perception.continuity import PlayerContinuity
    image = np.zeros((400, 600, 3), np.uint8)
    bridge = PlayerContinuity({'max_s': .4})
    pose = SimpleNamespace(ok=True, x=1000, feet_y=500, platform_id=1, rope_id=None, t=1)
    player = PlayerView(True, feet=(300, 200), ts=1)
    bridge.update(image, player, pose, True, 1, 1)
    pose.t = 1.1
    assert not bridge.update(image, PlayerView(False), pose, False, 1.1, 1).found
    assert not bridge.update(image, PlayerView(False), pose, True, 1.1, 1).found


def test_engine_retains_id_through_unbridged_missing_player(tmp_path):
    from tests.test_perception_engine import engine, observation
    e = engine(tmp_path)
    detect = e.player.detect
    first = e.process(observation(1))
    e.player.detect = lambda *a, **kw: PlayerView(False)
    missing = e.process(observation(1.1))
    assert missing.attack.box_world is None
    e.player.detect = detect
    recovered = e.process(observation(1.2))
    assert first.mobs[0].track_id == missing.mobs[0].track_id == recovered.mobs[0].track_id
    assert recovered.mobs[0].first_seen == 1


def test_bridged_hold_requires_recent_original_target_and_never_starts_cast():
    from src.combat.cast import CastController
    from src.common.config import load_config
    from tests.test_combat import Driver, mob, perception
    caster = CastController(Driver(), load_config())
    p = perception([mob()], ts=1)
    assert caster.cast(p)['ok']
    p['player'] = {'found': True, 'source': 'continuity'}
    p['timestamp'] = 1.1
    p['mobs'][0]['last_seen'] = 1.05
    caster.maintain(p)
    assert caster.holding
    p['mobs'][0]['track_id'] = 2
    caster.maintain(p)
    assert not caster.holding
    assert not caster.cast(p)['ok']
    p['player']['source'] = 'body'
    assert caster.cast(p)['ok']


def test_bridge_map_reset_and_platform_change_disable_continuity():
    from src.perception.continuity import PlayerContinuity
    image = np.random.default_rng(8).integers(0, 256, (400, 600, 3), dtype=np.uint8)
    b = PlayerContinuity({})
    pose = SimpleNamespace(ok=True, x=1000, feet_y=500, platform_id=1, rope_id=None, t=1)
    b.update(image, PlayerView(True, feet=(300, 200)), pose, True, 1, 1)
    pose.platform_id = 2; pose.t = 1.1
    assert not b.update(image, PlayerView(False), pose, True, 1.1, 1).found


def stationary_scene():
    from src.perception.continuity import PlayerContinuity
    image = np.random.default_rng(8).integers(0, 256, (400, 600, 3), dtype=np.uint8)
    b = PlayerContinuity({})
    pose = SimpleNamespace(ok=True, x=1000, feet_y=500, raw_x=1000, raw_y=460,
                           platform_id=1, rope_id=None, t=1)
    visual = PlayerView(True, feet=(300, 200), source='nametag')
    for t in (1, 1.1, 1.2, 1.31):
        pose.t = t
        result = b.update(image, visual, pose, True, t, 1, stationary_allowed=True)
    assert result.source == 'stationary'
    return b, image, pose


def test_stationary_occlusion_outlives_motion_timeout_without_drift():
    b, image, pose = stationary_scene()
    for t in np.arange(1.4, 4, .1):
        pose.t = t
        result = b.update(image, PlayerView(False), pose, True, t, 1, stationary_allowed=True)
        assert result.found and result.source == 'stationary' and result.feet == (300, 200)
    pose.t = 4
    body = PlayerView(True, feet=(305, 195), source='body')
    assert b.update(image, body, pose, True, 4, 1, stationary_allowed=True).feet == (300, 200)


@pytest.mark.parametrize('change', ['raw_y', 'raw_x', 'camera', 'keys', 'platform', 'untrusted', 'sweep', 'gap'])
def test_stationary_lock_exits_on_motion_or_uncertain_evidence(change):
    b, image, pose = stationary_scene()
    pose.t = 1.4
    keys = ()
    if change == 'raw_y': pose.raw_y += 15  # Snapped feet still report the old platform.
    if change == 'raw_x': pose.raw_x += 15
    if change == 'platform': pose.platform_id = 2
    if change == 'keys': keys = ('right',)
    if change == 'gap': pose.t = 2
    if change == 'camera':
        image = cv2.warpAffine(image, np.float32([[1, 0, 8], [0, 1, 0]]), (600, 400))
    result = b.update(image, PlayerView(False), pose, change != 'untrusted', pose.t, 1,
                      keys=keys, stationary_allowed=change != 'sweep')
    assert not result.found
    assert b.stationary is None
    pose.platform_id = 1; b.reset()
    assert not b.update(image, PlayerView(False), pose, True, 1.1, 1).found
