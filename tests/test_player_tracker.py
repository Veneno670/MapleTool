"""SelfTracker 集成：建立/跟踪/遮挡估计/镜头移动/挑战者/暂停与重置（06A §6、§7）。

合成画面：结构化背景模拟地形，名牌 + 勋章按模板偏移画在指定脚底位置。
"""
import json
import math
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from src.common.config import load_config
from src.minimap.tracker import MinimapResult
from src.player.contract import OtherDot, TrackingContext
from src.player.tracker import SelfTracker

WIDTH, HEIGHT = 320, 240
FEET = (160., 170.)
PLATE = (40, 40, 160)


def background(seed=11):
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:HEIGHT, 0:WIDTH]
    image = np.dstack([(xx * 255 // WIDTH), (yy * 255 // HEIGHT),
                       ((xx + yy) * 255 // (WIDTH + HEIGHT))]).astype(np.uint8)
    for _ in range(120):
        x, y = int(rng.integers(0, WIDTH)), int(rng.integers(0, HEIGHT))
        cv2.rectangle(image, (x, y), (x + int(rng.integers(8, 40)), y + int(rng.integers(6, 30))),
                      tuple(int(v) for v in rng.integers(0, 255, 3)), -1)
    return cv2.GaussianBlur(image, (3, 3), 0)


def nametag(text='林皇', size=(48, 18)):
    tag = np.full((size[1], size[0], 3), PLATE, np.uint8)
    cv2.putText(tag, 'AB', (4, size[1] - 5), cv2.FONT_HERSHEY_SIMPLEX, .45, (255, 255, 255), 1,
                cv2.LINE_AA)
    return tag


def medal(size=(36, 20), seed=5):
    rng = np.random.default_rng(seed)
    return rng.integers(0, 255, (size[1], size[0], 3), dtype=np.uint8)


def templates_dir(tmp_path):
    directory = tmp_path / 'player'
    directory.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(directory / 'nametag.png'), nametag())
    cv2.imwrite(str(directory / 'medal.png'), medal())
    (directory / 'meta.json').write_text(json.dumps({
        'character': '测试', 'medal_offset': [0., 18.], 'feet_offset': [-4., -14.]}),
        encoding='utf-8')
    return directory


def config(**overrides):
    cfg = dict(load_config()['perception']['self_tracking'])
    cfg.update(overrides)
    return cfg


def tracker(tmp_path, **overrides):
    return SelfTracker(templates_dir(tmp_path), config(**overrides), 1.,
                       exclude=[(0, 0, 0, 0)])


def draw_player(image, feet, *, nameplate=True, own_medal=True, tag=None, medal_image=None,
                offset=(0, 0)):
    """把名牌/勋章画在 ``feet`` 对应的位置（名牌中心 = feet - feet_offset）。"""
    tag = nametag() if tag is None else tag
    medal_image = medal() if medal_image is None else medal_image
    center = (feet[0] - (-4.), feet[1] - (-14.))     # feet_offset = (-4,-14)
    height, width = tag.shape[:2]
    tx, ty = int(round(center[0] - width / 2. + offset[0])), int(round(center[1] - height / 2. + offset[1]))
    if nameplate:
        image[ty:ty + height, tx:tx + width] = tag
    if own_medal:
        mh, mw = medal_image.shape[:2]
        mx = int(round(center[0] - mw / 2. + offset[0]))
        my = int(round(center[1] + 18 - mh / 2. + offset[1]))
        image[my:my + mh, mx:mx + mw] = medal_image


def pose(world=(0., 0.), ts=1., *, trusted=True, others=(), step=(2., 2.)):
    minimap = MinimapResult(True, '', (0, 0, 100, 80), (0, 0), 1., False, None, None, 0,
                            ts, [], 1., 1. if trusted else .2, not trusted)
    return SimpleNamespace(ok=True, t=ts, x=world[0], feet_y=world[1], raw_x=world[0],
                           raw_y=world[1], platform_id=1, rope_id=None, minimap=minimap,
                           step=step, others=others)


def other_dot(feet, *, world=(0., 0.), kind='other', confirmed=True, ambiguous=False):
    """他人点位：本夹具里世界 (0,0) 对应脚底屏幕 FEET，k=1。"""
    return OtherDot(kind, (0., 0.),
                    (world[0] + feet[0] - FEET[0], world[1] + feet[1] - FEET[1]),
                    1., confirmed, ambiguous)


def feed(watch, *, ts, feet=FEET, world=(0., 0.), bg_shift=(0, 0), nameplate=True,
         own_medal=True, mode='patrol', session=1, trusted=True, others=(), tag=None,
         challenger=None):
    image = background()
    if bg_shift != (0, 0):
        matrix = np.float32([[1, 0, bg_shift[0]], [0, 1, bg_shift[1]]])
        image = cv2.warpAffine(image, matrix, (WIDTH, HEIGHT), borderMode=cv2.BORDER_REPLICATE)
    if nameplate or own_medal:
        draw_player(image, feet, nameplate=nameplate, own_medal=own_medal, tag=tag,
                    offset=(bg_shift[0], bg_shift[1]))
    if challenger is not None:
        draw_player(image, challenger, offset=(bg_shift[0], bg_shift[1]))
    context = (TrackingContext('stationary', session, (1, feet[0], 8.))
               if mode == 'stationary' else TrackingContext(mode, session))
    return watch.update(image, pose(world, ts, trusted=trusted, others=others),
                        context, ts, int(ts * 10))


def lock(watch, *, ts=1., feet=FEET, world=(0., 0.)):
    for index in range(3):
        observation = feed(watch, ts=ts + index * .2, feet=feet, world=world)
    assert observation.identity == 'locked'
    return observation


# ---- 建立身份 ----

def test_single_strong_frame_does_not_lock_and_has_no_position(tmp_path):
    watch = tracker(tmp_path)
    observation = feed(watch, ts=1.)
    assert observation.identity == 'acquiring'
    assert observation.position == 'unusable' and not observation.seen
    assert observation.reason in ('acquiring', 'session_changed')


def test_three_consistent_strong_hits_lock_identity(tmp_path):
    watch = tracker(tmp_path)
    observations = [feed(watch, ts=1. + index * .2) for index in range(3)]
    assert [o.identity for o in observations[:2]] == ['acquiring', 'acquiring']
    locked = observations[-1]
    assert locked.identity == 'locked' and locked.seen
    assert locked.evidence == 'strong' and locked.position == 'visual'
    assert locked.feet_screen == pytest.approx(FEET, abs=1.)
    assert locked.reason == 'tracked_strong'


def test_only_yellow_dot_never_claims_identity_or_position(tmp_path):
    watch = tracker(tmp_path)
    for index in range(6):
        observation = feed(watch, ts=1. + index * .2, nameplate=False, own_medal=False)
    assert observation.identity == 'unknown'
    assert observation.position == 'unusable' and not observation.seen


def test_two_far_strong_clusters_do_not_advance_acquisition(tmp_path):
    watch = tracker(tmp_path)
    for index in range(5):
        image = background()
        draw_player(image, FEET)
        draw_player(image, (FEET[0] + 120., FEET[1]))
        observation = watch.update(image, pose((0., 0.), 1. + index * .2),
                                   TrackingContext('patrol', 1), 1. + index * .2, index)
    assert observation.identity != 'locked'
    assert observation.reason in ('acquire_multiple_strong', 'acquiring')


# ---- 跟踪与遮挡估计 ----

def test_stationary_occlusion_keeps_identity_and_estimates_position(tmp_path):
    watch = tracker(tmp_path)
    lock(watch)
    seen_ts = watch.identity.last_strong_ts
    observation = None
    for index in range(600):
        observation = feed(watch, ts=2. + index, nameplate=False, own_medal=False,
                           mode='stationary')
        if observation.position == 'unusable':
            break
    assert observation.identity == 'locked'
    assert observation.position == 'estimated' and not observation.seen
    assert observation.feet_screen == pytest.approx(FEET, abs=2.)
    assert observation.error_screen[0] <= watch.params.max_error_px
    assert watch.identity.last_strong_ts == seen_ts      # 估计位置不刷新强证据时间
    assert observation.reason == 'occluded_estimated'


def test_patrol_estimate_expires_then_identity_is_lost(tmp_path):
    watch = tracker(tmp_path)
    lock(watch)
    ts = 2.
    observation = feed(watch, ts=ts, nameplate=False, own_medal=False)
    assert observation.position == 'estimated'
    ts += watch.params.patrol_estimate_max_s + .2
    observation = feed(watch, ts=ts, nameplate=False, own_medal=False)
    assert observation.position == 'unusable' and observation.reason == 'patrol_timeout'
    ts += watch.params.identity_hold_patrol_s
    observation = feed(watch, ts=ts, nameplate=False, own_medal=False)
    assert observation.identity == 'lost' and observation.position == 'unusable'


def test_camera_shift_moves_estimated_feet_with_background(tmp_path):
    watch = tracker(tmp_path)
    lock(watch)
    shift = 12
    observation = feed(watch, ts=2., feet=(FEET[0] + shift, FEET[1]),
                       bg_shift=(shift, 0), nameplate=False, own_medal=False)
    assert observation.position == 'estimated'
    assert observation.feet_screen[0] == pytest.approx(FEET[0] + shift, abs=1.5)
    assert observation.feet_screen[1] == pytest.approx(FEET[1], abs=1.5)


def test_unmeasurable_background_is_not_treated_as_zero_shift(tmp_path):
    watch = tracker(tmp_path)
    lock(watch)
    for index in range(3):
        flat = np.full((HEIGHT, WIDTH, 3), 70, np.uint8)
        observation = watch.update(flat, pose((0., 0.), 2. + index),
                                   TrackingContext('patrol', 1), 2. + index, 20 + index)
    assert observation.position == 'unusable'
    assert observation.reason == 'scene_unmeasured'


def test_untrusted_dot_disables_estimation_but_not_visual_evidence(tmp_path):
    watch = tracker(tmp_path)
    lock(watch)
    occluded = feed(watch, ts=2., trusted=False, nameplate=False, own_medal=False)
    assert occluded.position == 'unusable' and occluded.reason == 'pose_untrusted'
    visual = feed(watch, ts=2.2, trusted=False)
    assert visual.position == 'visual' and visual.seen


def test_world_jump_makes_estimate_unusable(tmp_path):
    watch = tracker(tmp_path)
    lock(watch)
    jump = watch.params.max_world_jump_px + 10.
    observation = feed(watch, ts=2., world=(jump, 0.), nameplate=False, own_medal=False)
    assert observation.position == 'unusable' and observation.reason == 'world_jump'


# ---- 挑战者 / 他人区域 / 歧义 ----

def test_challenger_requires_all_conditions_before_switching(tmp_path):
    watch = tracker(tmp_path, challenger_scan_s=.2)
    lock(watch)
    # 自己在门控外右侧出现"同名同底板"的强簇：1~2 帧不换人
    target = (FEET[0] + 110., FEET[1])
    first = feed(watch, ts=2., nameplate=False, own_medal=False, challenger=target)
    second = feed(watch, ts=2.2, nameplate=False, own_medal=False, challenger=target)
    assert first.reason != 'identity_switched' and second.reason != 'identity_switched'
    assert second.identity == 'locked'
    switched = None
    for index in range(3, 10):
        observation = feed(watch, ts=2. + index * .2, nameplate=False, own_medal=False,
                           challenger=target)
        if observation.identity == 'locked' and observation.seen and \
                observation.feet_screen[0] > FEET[0] + 100:
            switched = observation
            break
    assert switched is not None, '满足条件后必须切换到挑战者'
    assert switched.evidence == 'strong' and switched.reason == 'identity_switched'


def test_challenger_inside_trusted_other_region_is_rejected(tmp_path):
    from src.player.contract import OtherRegion
    watch = tracker(tmp_path, challenger_scan_s=.2)
    lock(watch)
    other = OtherRegion(FEET[0] + 160., FEET[1], 30., 'other', True)
    for index in range(6):
        observation = feed(watch, ts=2. + index * .2, feet=(FEET[0] + 110., FEET[1]),
                           nameplate=False, own_medal=False, others=(other,))
    assert not observation.seen                     # 挑战者被排除，自己仍不可见
    assert observation.identity == 'locked'


def test_ambiguous_when_other_region_overlaps_gate_and_no_learning(tmp_path):
    from src.player.contract import OtherRegion
    watch = tracker(tmp_path)
    lock(watch)
    other = other_dot(FEET)
    observation = feed(watch, ts=2., others=(other,), nameplate=False, own_medal=False)
    assert observation.identity == 'ambiguous'
    assert observation.reason in ('ambiguous_overlap', 'occluded_estimated')
    assert not watch.appearance.learned


# ---- 重置 / 暂停 / 会话 ----

def test_session_change_resets_identity(tmp_path):
    watch = tracker(tmp_path)
    lock(watch)
    observation = feed(watch, ts=2., session=2)
    # 新会话重新开始：同一帧里看到强证据只会进入 acquiring，不会沿用旧身份
    assert observation.identity in ('unknown', 'acquiring')
    assert observation.position == 'unusable'


def test_paused_mode_freezes_identity_without_output(tmp_path):
    watch = tracker(tmp_path)
    lock(watch)
    observation = feed(watch, ts=2., mode='paused')
    assert observation.position == 'unusable' and observation.reason == 'paused'
    resumed = feed(watch, ts=3.)
    assert resumed.identity == 'locked' and resumed.seen


def test_reset_reason_is_reported_once(tmp_path):
    watch = tracker(tmp_path)
    watch.reset('map_changed')
    observation = feed(watch, ts=1.)
    assert observation.reason == 'map_changed'
    assert feed(watch, ts=1.2).reason != 'map_changed'


def test_diag_contains_state_and_frame_count(tmp_path):
    watch = tracker(tmp_path)
    observation = lock(watch)
    assert observation.diag['state'] == 'locked'
    assert observation.diag['frames'] >= 3
    json.dumps(observation.brief(), ensure_ascii=False)
