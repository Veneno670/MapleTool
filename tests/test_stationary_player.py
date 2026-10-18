"""定点位置状态机（docs/design/02A §4、§6、§7）：状态契约、坐标公式、误差预算与失效。"""
import json
import math
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from src.perception.stationary import (StationaryParams, StationaryPlayer, StationaryPlayerState,
                                       StationaryPrediction)

BASE = {'enabled': True, 'max_position_error_px': 20., 'actor_margin_px': 14.,
        'scene_residual_px': .5, 'anchor_error_px': 3., 'quantum_error_px': 8.,
        'max_constraint_age_s': .5}


def params(**overrides):
    return StationaryParams.from_cfg({**BASE, **overrides})


def minimap(confidence=.9, ambiguous=False, held=False):
    return SimpleNamespace(confidence=confidence, ambiguous=ambiguous, offset_from_hold=held)


def pose(t=1., x=1000., feet_y=500., *, platform=14, rope=None, ok=True, confidence=.9,
         ambiguous=False, held=False, raw=None, actors=(), step=(16., 16.)):
    raw_x = x if raw is None else raw[0]
    raw_y = (feet_y-24.) if raw is None else raw[1]
    return SimpleNamespace(ok=ok, t=t, x=x, feet_y=feet_y, raw_x=raw_x, raw_y=raw_y,
                           platform_id=platform, rope_id=rope,
                           minimap=minimap(confidence, ambiguous, held),
                           actors=tuple(actors), step=step)


def seen(feet=(300., 200.)):
    return SimpleNamespace(found=True, feet=feet, identity='labels_confirmed')


def hidden():
    return SimpleNamespace(found=False, feet=None, identity='unknown')


def weak_body(feet=(300., 200.)):
    return SimpleNamespace(found=True, feet=feet, identity='tracked_body')


def scene(shape=(400, 600), seed=7):
    """有纹理但平滑的背景：Lucas-Kanade 能稳定跟住，和真实地图纹理更接近。"""
    rng = np.random.default_rng(seed)
    coarse = rng.integers(0, 256, (max(2, shape[0]//8), max(2, shape[1]//8), 3), dtype=np.uint8)
    return cv2.GaussianBlur(cv2.resize(coarse, (shape[1], shape[0])), (0, 0), 2)


def shifted(image, dx, dy=0):
    return cv2.warpAffine(image, np.float32([[1, 0, dx], [0, 1, dy]]),
                          (image.shape[1], image.shape[0]))


def run(player, frames):
    """frames: (ts, pose, player_view, image, stationary_allowed, keys)"""
    state = None
    for ts, p, view, image, allowed, keys in frames:
        state = player.update(image, p, view, ts, stationary_allowed=allowed, keys=keys)
    return state


def acquired(**overrides):
    """四帧强视觉确认后进入 observed；返回 (模块, 画面, 时间基准)。"""
    player = StationaryPlayer(params(**overrides))
    image = scene()
    state = None
    for index, ts in enumerate((1., 1.1, 1.2, 1.31)):
        state = player.update(image, pose(t=ts), seen(), ts, stationary_allowed=True)
    assert state.mode == 'observed' and state.position_usable
    return player, image, 1.31


# ---- 数据契约 ----
def test_state_contract_hides_coordinates_when_unusable():
    with pytest.raises(ValueError):
        StationaryPlayerState(mode='uncertain', feet_screen=(1., 2.))
    with pytest.raises(ValueError):
        StationaryPlayerState(mode='unknown')
    with pytest.raises(ValueError):
        StationaryPlayerState(position_usable=True, feet_screen=(1., 2.), feet_world=(3., 4.),
                              error_screen=(-1., 0.))
    with pytest.raises(ValueError):
        StationaryPlayerState(visual_confirmed=True, identity_status='unknown')
    state = StationaryPlayerState(mode='estimated', identity_status='locked', position_usable=True,
                                  feet_screen=(300., 200.), feet_world=(1000., 500.),
                                  error_screen=(11.5, 11.5), source='minimap_scene',
                                  last_identity_ts=1., last_constraint_ts=2., timestamp=2.)
    payload = state.brief()
    assert payload['position_usable'] and payload['error_screen'] == [11.5, 11.5]
    json.dumps(payload, allow_nan=False)


def test_params_require_error_bounds_when_enabled():
    assert StationaryParams.from_cfg({}).enabled is False     # 旧配置保留原行为
    assert StationaryParams.from_cfg(None).enabled is False
    assert StationaryParams.from_cfg({'enabled': True, **BASE}).enabled is True
    with pytest.raises(ValueError, match='缺少误差上限'):
        StationaryParams.from_cfg({'enabled': True, 'max_position_error_px': 20.})
    for name, value in [('max_position_error_px', float('inf')),
                        ('actor_margin_px', 0), ('scene_residual_px', -1),
                        ('anchor_error_px', float('nan')), ('min_dot_confidence', 2)]:
        with pytest.raises(ValueError):
            StationaryParams.from_cfg({'enabled': True, **BASE, name: value})


def test_disabled_module_outputs_nothing():
    player = StationaryPlayer(StationaryParams.from_cfg({}))
    image = scene()
    state = player.update(image, pose(), seen(), 1., stationary_allowed=True)
    assert state.mode == 'uninitialized' and not state.position_usable
    assert state.feet_screen is None and player.predict(image, pose(), 1., stationary_allowed=True) is None


# ---- 启动即遮挡不能凭空生成位置 ----
def test_visible_dot_alone_never_creates_the_initial_position():
    player = StationaryPlayer(params())
    image = scene()
    for ts in np.arange(1., 3., .1):
        state = player.update(image, pose(t=ts), hidden(), ts, stationary_allowed=True)
        assert state.mode == 'uninitialized' and not state.position_usable
        assert state.feet_screen is None and state.last_identity_ts is None
    prediction = player.predict(image, pose(t=3.), 3., stationary_allowed=True)
    assert prediction.own is None and prediction.others == ()   # 没有可用区域，也没有学习许可
    assert prediction.learning is False


def test_area_matches_until_a_full_nameplate_confirms_identity():
    player = StationaryPlayer(params())
    image = scene()
    state = player.update(image, pose(t=1.), weak_body(), 1., stationary_allowed=True)
    assert state.mode == 'uninitialized' and not state.position_usable
    state = player.update(image, pose(t=1.1), seen(), 1.1, stationary_allowed=True)
    assert state.mode == 'observed' and state.visual_confirmed and state.identity_status == 'locked'
    assert state.feet_screen == (300., 200.)


# ---- 遮挡期间按公式维持 ----
def test_thirty_seconds_of_pure_occlusion_keeps_estimated_without_renewing_identity():
    player, image, ts = acquired()
    identity_ts = player._identity_ts
    kept = 0
    for index, now in enumerate(np.arange(ts+.1, ts+30.1, .1)):
        state = player.update(image, pose(t=now), hidden(), now, stationary_allowed=True)
        assert state.mode == 'estimated', (index, state.reason)
        assert state.position_usable and state.source == 'minimap_scene'
        assert state.feet_screen == pytest.approx((300., 200.), abs=.5)
        assert state.last_identity_ts == identity_ts      # 预测不刷新身份时间
        assert state.error_screen[0] <= 20
        kept += 1
    assert kept >= 300
    assert player.brief()['drift_px'] == 0.


def test_camera_follow_and_clamped_edge_do_not_double_count_player_motion():
    # 镜头跟随：世界 +40，背景 -40 → 屏幕位置不变
    player = StationaryPlayer(params(max_world_jump_px=200.))
    image = scene()
    for ts in (1., 1.1, 1.2, 1.31):
        player.update(image, pose(t=ts), seen(), ts, stationary_allowed=True)
    follow = shifted(image, -40)
    state = player.update(follow, pose(t=1.41, x=1040.), hidden(), 1.41, stationary_allowed=True)
    assert state.feet_screen == pytest.approx((300., 200.), abs=1.5)
    # 镜头夹边：背景不动，世界 +40 → 人物屏幕 +40
    player = StationaryPlayer(params(max_world_jump_px=200.))
    for ts in (1., 1.1, 1.2, 1.31):
        player.update(image, pose(t=ts), seen(), ts, stationary_allowed=True)
    state = player.update(image, pose(t=1.41, x=1040.), hidden(), 1.41, stationary_allowed=True)
    assert state.feet_screen == pytest.approx((340., 200.), abs=1.5)
    # 比例 k=2：世界位移换算屏幕位移要除以 k
    player = StationaryPlayer(params(max_world_jump_px=200.), scale=2.)
    for ts in (1., 1.1, 1.2, 1.31):
        player.update(image, pose(t=ts), seen(), ts, stationary_allowed=True, scale=2.)
    state = player.update(image, pose(t=1.41, x=1040.), hidden(), 1.41,
                          stationary_allowed=True, scale=2.)
    assert state.feet_screen == pytest.approx((320., 200.), abs=1.5)


def test_background_failure_drops_to_uncertain_and_recovers_with_new_constraint():
    player, image, ts = acquired()
    flat = np.full_like(image, 30)
    state = player.update(flat, pose(t=ts+.1), hidden(), ts+.1, stationary_allowed=True)
    assert state.mode == 'uncertain' and state.reason == 'no_scene_shift'
    assert not state.position_usable and state.feet_screen is None
    state = player.update(image, pose(t=ts+.2), hidden(), ts+.2, stationary_allowed=True)
    assert state.mode == 'estimated' and state.position_usable    # 约束恢复即可用，无需黄点以外的证据
    assert state.last_identity_ts == player._identity_ts


def test_error_budget_accumulates_scene_residual_and_disables_over_limit():
    from src.perception.stationary import _Shift
    player, image, _ts = acquired()
    player._drift = 0.
    player._commit_shift(image, _Shift((1., 0.), (1., 0.), .5))
    player._commit_shift(image, _Shift((1., 0.), (2., 0.), .5))
    assert player.brief()['drift_px'] == pytest.approx(1., abs=1e-3)      # 线性上界相加
    player._commit_shift(image, _Shift((0., 0.), (2., 0.), 0.))           # 完全静止且零残差：不记账
    assert player.brief()['drift_px'] == pytest.approx(1., abs=1e-3)
    player._commit_shift(image, _Shift((0., 0.), (2., 0.), .3))           # 零净位移但残差非零必须记账
    assert player.brief()['drift_px'] == pytest.approx(1.3, abs=1e-3)
    # 亚像素漂移同样累计：0.4px/帧不再被“单帧阈值”豁免
    for _ in range(10):
        player._commit_shift(image, _Shift((.4, 0.), (2., 0.), .2))
    assert player.brief()['drift_px'] >= 3. - 1e-3
    tight = StationaryPlayer(params(max_position_error_px=9.))
    for ts in (1., 1.1, 1.2, 1.31):
        tight.update(image, pose(t=ts), seen(), ts, stationary_allowed=True)
    state = tight.update(image, pose(t=1.4), hidden(), 1.4, stationary_allowed=True)
    assert state.mode == 'uncertain' and state.reason == 'error_exceeded'
    assert not state.position_usable


def test_sub_quantum_dot_jitter_neither_changes_identity_nor_removes_the_error_floor():
    """黄点在量化范围内抖动：位置仍可用，但误差不会被压到 0（保留未观测位移）。"""
    player, image, ts = acquired()
    base = player._base_error(pose(t=ts, x=1000.), (1000., 500.), None, 1.)
    state = None
    for step, dx in enumerate((8., -8., 8., -8.), start=1):
        now = ts + step*.1
        state = player.update(image, pose(t=now, x=1000.+dx), hidden(), now, stationary_allowed=True)
        assert state.mode == 'estimated' and state.position_usable
        assert state.error_screen[0] >= base[0] - .01
        assert state.feet_screen[0] == pytest.approx(300.+dx, abs=1.)
    assert state.last_identity_ts == player._identity_ts


# ---- 硬失效 ----
@pytest.mark.parametrize('change', ['moving', 'jump', 'platform', 'rope', 'scale', 'airborne'])
def test_hard_context_change_wipes_the_anchor(change):
    player, image, ts = acquired()
    keys, kwargs, scale = (), {}, 1.
    if change == 'moving':
        keys = ('right',)
    elif change == 'jump':
        keys = ('jump',)
    elif change == 'platform':
        kwargs['platform'] = 15
    elif change == 'rope':
        kwargs['rope'] = 9
    elif change == 'scale':
        scale = 2.
    else:
        kwargs['platform'] = None
    state = player.update(image, pose(t=ts+.1, **kwargs), hidden(), ts+.1,
                          stationary_allowed=True, keys=keys, scale=scale)
    assert state.mode == 'lost' and not state.position_usable
    assert player._anchor is None and state.source == 'none'
    # 恢复必须重新确认身份：黄点与光照恢复也不复活旧锚点
    state = player.update(image, pose(t=ts+.2), hidden(), ts+.2, stationary_allowed=True)
    assert not state.position_usable and player._anchor is None


def test_leaving_the_stationary_context_stops_output_without_leaking_into_patrol():
    player, image, ts = acquired()
    state = player.update(image, pose(t=ts+.1), hidden(), ts+.1, stationary_allowed=False)
    assert state.mode == 'estimated' and state.position_usable   # 短暂上下文丢失（施法）仍可用
    state = player.update(image, pose(t=ts+.8), hidden(), ts+.8, stationary_allowed=False)
    assert state.mode == 'uncertain' and state.reason == 'constraint_stale'
    assert not state.position_usable


def test_long_absence_of_constraints_forgets_the_anchor_and_requires_reconfirmation():
    """长时间离开定点（换会话/巡逻）后不跨会话复活：锚点清除，恢复需重新确认身份。"""
    player, image, ts = acquired()
    state = player.update(image, pose(t=ts+11.), hidden(), ts+11., stationary_allowed=False)
    assert state.mode == 'lost' and state.reason == 'anchor_expired'
    assert not state.position_usable and player._anchor is None
    state = player.update(image, pose(t=ts+11.1), hidden(), ts+11.1, stationary_allowed=True)
    assert not state.position_usable and state.identity_status == 'unknown'


def test_time_regression_and_non_finite_timestamp_do_not_advance_state():
    player, image, ts = acquired()
    before = player._constraint_ts
    state = player.update(image, pose(t=ts-.5), hidden(), ts-.5, stationary_allowed=True)
    assert state.reason == 'time_regressed' and not state.position_usable
    state = player.update(image, pose(t=float('nan')), hidden(), float('nan'), stationary_allowed=True)
    assert state.reason == 'non_finite_timestamp'
    assert player._constraint_ts == before


# ---- 约束细节 ----
def test_untrusted_dot_is_not_a_position_constraint():
    player, image, ts = acquired()
    for kwargs, reason in (({'ambiguous': True}, 'untrusted_dot'),
                           ({'held': True}, 'untrusted_dot'),
                           ({'confidence': .3}, 'untrusted_dot')):
        state = player.update(image, pose(t=ts+.1, **kwargs), hidden(), ts+.1, stationary_allowed=True)
        assert state.mode == 'uncertain' and state.reason == reason
        player, image, ts = acquired()


def test_world_jump_needs_two_frames_then_rebases_without_renewing_identity():
    player, image, ts = acquired()
    identity_ts = player._identity_ts
    state = player.update(image, pose(t=ts+.1, x=1060., raw=(1060., 476.)), hidden(), ts+.1,
                          stationary_allowed=True)
    assert state.mode == 'uncertain' and state.reason == 'world_jump'
    state = player.update(image, pose(t=ts+.2, x=1060., raw=(1060., 476.)), hidden(), ts+.2,
                          stationary_allowed=True)
    assert state.mode == 'estimated' and state.position_usable
    assert state.last_identity_ts == identity_ts
    assert state.feet_world == (1060., 500.)


def test_strong_visual_contradicting_the_prediction_pauses_for_one_frame():
    player, image, ts = acquired()
    far = seen(feet=(520., 200.))
    state = player.update(image, pose(t=ts+.1), far, ts+.1, stationary_allowed=True)
    assert state.mode == 'uncertain' and state.reason == 'visual_conflict'
    assert not state.visual_confirmed and state.identity_status == 'locked'
    state = player.update(image, pose(t=ts+.2), far, ts+.2, stationary_allowed=True)
    assert state.mode == 'observed' and state.visual_confirmed
    assert state.feet_screen == (520., 200.)


# ---- R8/R10：检测前约束与锚点寿命 ----
@pytest.mark.parametrize('bad', ['low_confidence', 'held', 'platform'])
def test_predict_withholds_exclusion_evidence_when_the_constraint_is_invalid(bad):
    """R8：不可靠投影不能成为排除自己的硬证据，也不能放行模板学习。"""
    player, image, ts = acquired()
    kwargs = {'low_confidence': {'confidence': .1}, 'held': {'held': True},
              'platform': {'platform': 15}}[bad]
    prediction = player.predict(image, pose(t=ts, actors=(actor(),), **kwargs), ts,
                               stationary_allowed=True)
    assert prediction.own is None and prediction.others == ()
    assert prediction.learning is False


def test_predict_also_requires_the_error_limit():
    player = StationaryPlayer(params(max_position_error_px=9.))
    image = scene()
    for now in (1., 1.1):
        player.update(image, pose(t=now), seen(), now, stationary_allowed=True)
    prediction = player.predict(image, pose(t=1.2, actors=(actor(),)), 1.2, stationary_allowed=True)
    assert prediction.own is None and prediction.others == () and not prediction.learning


def test_anchor_is_forgotten_before_a_late_recovery_frame_can_renew_it():
    """R10：中间完全没有 update 的长间隔，恢复帧不得先把约束时间续期。"""
    player, image, ts = acquired()
    prediction = player.predict(image, pose(t=ts+30.), ts+30., stationary_allowed=True)
    assert prediction.own is None and prediction.others == ()
    state = player.update(image, pose(t=ts+30.), hidden(), ts+30., stationary_allowed=True)
    assert state.mode == 'lost' and state.reason == 'anchor_expired'
    assert state.last_constraint_ts is None and not state.position_usable


def test_moving_keys_are_checked_before_a_closed_context():
    """R4：stationary_allowed=False 不能掩盖“已经在按方向键”。"""
    player, image, ts = acquired()
    state = player.update(image, pose(t=ts+.1), hidden(), ts+.1,
                          stationary_allowed=False, keys=('right',))
    assert state.mode == 'lost' and state.reason == 'moving_input'
    assert player._anchor is None


@pytest.mark.parametrize('reason', ['off_anchor', 'session'])
def test_leaving_the_stationary_context_is_a_hard_exit(reason):
    player, image, ts = acquired()
    state = player.update(image, pose(t=ts+.1), hidden(), ts+.1,
                          stationary_allowed=False, reason=reason)
    assert state.mode == 'lost' and player._anchor is None
    assert not state.position_usable and player._anchor is None


def test_session_change_resets_the_anchor():
    player = StationaryPlayer(params())
    image = scene()
    for now in (1., 1.1):
        player.update(image, pose(t=now), seen(), now, stationary_allowed=True, session=7)
    assert player._anchor is not None
    state = player.update(image, pose(t=1.2), hidden(), 1.2, stationary_allowed=True, session=8)
    assert state.mode == 'lost' and player._anchor is None



def test_sub_pixel_camera_scroll_moves_the_estimate_and_eventually_disables_it():
    """审核 R5：每帧 0.4px 的持续背景位移必须累计到位移与误差里，不能无限续命。"""
    player, image, ts = acquired()
    total, last = 0., None
    state = None
    for index in range(1, 320):
        total += .4
        state = player.update(shifted(image, total), pose(t=ts+index*.1), hidden(),
                              ts+index*.1, stationary_allowed=True)
        if state.mode == 'uncertain':
            break
        last = state
        assert state.feet_screen == pytest.approx((300.+total, 200.), abs=2.5)
    assert state.mode == 'uncertain'
    assert state.reason in ('error_exceeded', 'estimate_out_of_frame')
    assert not state.position_usable
    assert last is not None and last.feet_screen[0] > 300.
    assert player.brief()['drift_px'] > 5.


def test_estimate_leaving_the_frame_is_refused():
    player = StationaryPlayer(params(max_world_jump_px=1000.))
    image = scene()
    for now in (1., 1.1):
        player.update(image, pose(t=now), seen(), now, stationary_allowed=True)
    state = player.update(image, pose(t=1.2, x=1400., raw=(1400., 476.)), hidden(), 1.2,
                          stationary_allowed=True)
    assert state.mode == 'uncertain' and state.reason == 'estimate_out_of_frame'
    assert not state.position_usable


# ---- 他人点位 ----
def actor(kind='other', world=(1200., 500.), confidence=.9, ambiguous=False):
    return SimpleNamespace(kind=kind, world=world, confidence=confidence, ambiguous=ambiguous,
                           canvas=(0., 0.))


def test_other_player_projections_are_separate_from_the_prediction_and_are_not_hard_evidence():
    player, image, ts = acquired()
    prediction = player.predict(image, pose(t=ts, actors=(actor(),)), ts, stationary_allowed=True)
    assert isinstance(prediction, StationaryPrediction) and prediction.learning
    assert prediction.own[0] == pytest.approx(300., abs=1.)
    # So = St + (Wo - Wt)/k → 300 + (1200-1000) = 500
    assert len(prediction.others) == 1
    assert prediction.others[0][:2] == pytest.approx((500., 200.), abs=.5)
    assert prediction.others[0][2] == pytest.approx(prediction.own[2] + 14., abs=.1)
    state = player.update(image, pose(t=ts+.1, actors=(actor(),)), hidden(), ts+.1,
                          stationary_allowed=True, actors=pose().actors + (actor(),))
    assert state.mode == 'estimated' and state.identity_status == 'locked'
    assert state.actor_count == 1


def test_overlapping_other_actor_makes_identity_ambiguous_but_keeps_independent_position():
    player, image, ts = acquired()
    overlapped = actor(world=(1005., 500.))     # 屏幕位置几乎与自己重合
    prediction = player.predict(image, pose(t=ts, actors=(overlapped,)), ts, stationary_allowed=True)
    assert prediction.learning is False
    state = player.update(image, pose(t=ts+.1, actors=(overlapped,)), hidden(), ts+.1,
                          stationary_allowed=True)
    assert state.identity_status == 'ambiguous'
    assert state.mode == 'estimated' and state.position_usable    # 位置约束仍独立有效


def test_ambiguous_or_low_quality_actor_is_never_a_hard_exclusion_region():
    player, image, ts = acquired()
    weak = (actor(ambiguous=True), actor(confidence=.1))
    prediction = player.predict(image, pose(t=ts, actors=weak), ts, stationary_allowed=True)
    assert prediction.others == ()
    assert prediction.learning is True
