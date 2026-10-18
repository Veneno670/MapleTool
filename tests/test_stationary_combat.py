"""定点估计接通攻击链（docs/design/02A §9）：FrameObservation → engine → snapshot → combat。"""
import time
from dataclasses import replace
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from src.capture.capture import FramePacket
from src.combat.cast import CastController
from src.common.config import load_config
from src.minimap.tracker import MinimapResult
from src.perception.attack import evaluate_attack
from src.perception.engine import PerceptionEngine
from src.perception.mobs import MobDetection
from src.perception.observation import ObservationStore
from src.perception.player import PlayerDetector, PlayerView
from src.perception.stationary import StationaryPlayerState
from src.perception.tracker import TrackedMob
from src.world.localizer import Pose, WorldActor


def scene(shape=(240, 400), seed=9):
    rng = np.random.default_rng(seed)
    coarse = rng.integers(0, 256, (max(2, shape[0]//8), max(2, shape[1]//8), 3), dtype=np.uint8)
    return cv2.GaussianBlur(cv2.resize(coarse, (shape[1], shape[0])), (0, 0), 2)


def pose(t, *, x=1000., feet_y=500., platform=14, confidence=.9, actors=(), ok=True):
    return Pose(ok, '' if ok else 'lost', t, x, feet_y, x, feet_y, platform, None,
                MinimapResult(ok=ok, confidence=confidence, timestamp=t) if ok else None,
                tuple(actors), (16., 16.))


def observation(ts, image, *, stationary=True, keys=(), facing='right', reason='', session=0, **kw):
    store = ObservationStore()
    store.publish(FramePacket(image, ts, int(ts*1000), 'test'), pose(ts, **kw), keys, facing,
                  stationary, reason, session)
    return store.latest


class Detector(PlayerDetector):
    """真实 PlayerDetector（保证引擎走定点分支），结果由测试指定。"""

    def __init__(self, path, result=None):
        super().__init__(path, {})
        self.calls = []
        self.result = result or PlayerView(False)

    def detect(self, frame, ts, facing='right', world=None, world_trusted=False, others=(), own=None,
               learn=True, defer_learn=False):
        self.calls.append({'world': world, 'trusted': world_trusted, 'others': tuple(others),
                           'own': own, 'learn': learn, 'defer': defer_learn})
        return replace(self.result, ts=ts, facing=facing)


def engine(tmp_path, **tracking):
    cfg = {'perception': {'screen_to_world': 1., 'stale_s': .5, 'tracker': {},
                          'player': {'stationary_tracking': {
                              'enabled': True, 'max_position_error_px': 20., 'actor_margin_px': 14.,
                              'scene_residual_px': .5, 'anchor_error_px': 3.,
                              'quantum_error_px': 8., **tracking}}},
           'skills': {'thunderbolt': {'range': {'lt': [-170, -70], 'rb': [170, 70]},
                                      'key': 'attack', 'mob_count': 6}}}
    e = PerceptionEngine(tmp_path, [], cfg)
    e.player = Detector(tmp_path/'player')
    e.mobs = SimpleNamespace(detect=lambda frame, ts: [], last_error='', attack_overlap_area=600)
    return e


def confirmed(feet=(300., 200.)):
    return PlayerView(True, feet=feet, identity='labels_confirmed')


def occluded():
    return PlayerView(False)


def with_mob(x=380, y=180, w=24, h=30):
    return lambda frame, ts: [MobDetection('0100101', (x, y, w, h), .9, 'stand', ts)]


def test_engine_passes_own_and_other_regions_before_accepting_candidates(tmp_path):
    e = engine(tmp_path)
    image = scene()
    try:
        e.process(observation(1., image))
        e.player.result = confirmed()
        e.process(observation(1.1, image))
        assert e.player.calls[-1]['own'] is None            # 尚未建立锚点时没有可行区域
        actor = WorldActor('other', (1200., 500.), (0., 0.), .9, False, (8., 8.))
        e.process(observation(1.2, image, actors=(actor,)))
        call = e.player.calls[-1]
        assert call['own'] is not None and call['own'][:2] == pytest.approx((300., 200.), abs=2.)
        assert len(call['others']) == 1
        assert call['others'][0][:2] == pytest.approx((500., 200.), abs=2.)    # So = St + (Wo-Wt)/k
        assert call['learn'] is True and call['trusted'] is True
        overlap = WorldActor('party', (1005., 500.), (0., 0.), .9, False, (8., 8.))
        e.process(observation(1.3, image, actors=(overlap,)))
        assert e.player.calls[-1]['learn'] is False         # 区域重叠：冻结模板学习
    finally:
        e.close()


def test_occluded_sprite_still_projects_mobs_and_allows_attack(tmp_path):
    e = engine(tmp_path)
    image = scene()
    e.mobs.detect = with_mob()
    try:
        e.process(observation(1., image))
        e.player.result = confirmed()
        e.process(observation(1.1, image))
        e.player.result = occluded()
        snapshot = e.process(observation(1.2, image))
        assert not snapshot.player.found                       # 预测不改写“直接看见”
        state = snapshot.stationary_player
        assert state.mode == 'estimated' and state.position_usable
        assert state.last_identity_ts == pytest.approx(1.1)
        assert state.last_constraint_ts == pytest.approx(1.2)
        mob = snapshot.mobs[0]
        assert mob.world == pytest.approx((1092., 510.), abs=2.)   # 屏幕锚点 = bbox 底边中点
        brief = snapshot.brief(now=1.2)
        assert brief['stationary_player']['source'] == 'minimap_scene'
        assert brief['mobs'][0]['in_range'] is True
        assert brief['attack']['box_world'] is not None
        assert brief['attack']['judge_box_world'] is not None
        assert brief['attack']['error_world'] == pytest.approx(list(brief['stationary_player']['error_screen']))
    finally:
        e.close()


def test_uncertain_position_clears_projection_and_attack(tmp_path):
    e = engine(tmp_path)
    image = scene()
    e.mobs.detect = with_mob()
    try:
        e.process(observation(1., image))
        e.player.result = confirmed()
        e.process(observation(1.1, image))
        e.player.result = occluded()
        e.process(observation(1.2, image))
        # 黄点失去可信度：不再有位置约束
        stale = e.process(observation(1.3, image, confidence=.1))
        assert stale.stationary_player.mode == 'uncertain'
        assert not stale.stationary_player.position_usable
        assert stale.mobs[0].world is None
        brief = stale.brief(now=1.3)
        assert brief['attack']['box_world'] is None and brief['attack']['in_range'] == ()
        assert brief['stationary_player']['feet_screen'] is None
    finally:
        e.close()


def test_map_change_drops_the_anchor_so_old_geometry_never_revives(tmp_path):
    e = engine(tmp_path)
    image = scene()
    try:
        e.process(observation(1., image))
        e.player.result = confirmed()
        e.process(observation(1.1, image))
        e.replace_mobs(SimpleNamespace(detect=lambda frame, ts: [], last_error=''))
        e.player.result = occluded()
        snapshot = e.process(observation(1.2, image))
        assert snapshot.stationary_player.mode == 'lost'
        assert not snapshot.stationary_player.position_usable
    finally:
        e.close()


def test_held_attack_survives_an_occluded_sprite_and_releases_without_position(tmp_path):
    e = engine(tmp_path)
    image = scene()
    e.mobs.detect = with_mob()
    driver = SimpleNamespace(active=set(), facing='right',
                             key_down=lambda key: driver.active.add(key),
                             key_up=lambda key: driver.active.discard(key))
    caster = CastController(driver, load_config())
    try:
        e.process(observation(1., image))
        e.player.result = confirmed()
        e.process(observation(1.1, image))
        e.player.result = occluded()
        snapshot = e.process(observation(1.2, image))
        perception = snapshot.brief(now=1.2)
        assert caster.cast(perception)['ok'] and caster.holding
        caster.maintain(perception)
        assert caster.holding                                  # 持续按住逐帧通过同一门槛
        stale = e.process(observation(1.9, image, confidence=.1))
        caster.maintain(stale.brief(now=1.9))
        assert not caster.holding                              # 位置不可用立即释放
    finally:
        e.close()


def skill():
    return {'range': {'lt': [-170, -70], 'rb': [170, 70]}, 'origin_offset': (0, 0)}


def track(bbox, world=(1080., 500.)):
    return TrackedMob(1, '0100101', bbox, .9, 'stand', 1., 1., (0, 0), world, bbox, True)


def test_position_error_shrinks_the_hit_box_and_never_enlarges_it():
    from src.perception.projection import WorldProjection
    projection = WorldProjection((300., 200.), (1000., 500.), 1.)
    edge = track((1165., 480., 30, 30))        # 只在技能框右边缘内 5px
    plain = evaluate_attack((1000., 500.), (edge,), skill(), 'right', projection, 0)
    assert plain.in_range == (1,)
    guarded = evaluate_attack((1000., 500.), (edge,), skill(), 'right', projection, 0,
                              error_screen=(12., 8.))
    assert guarded.in_range == ()
    assert guarded.box_world == plain.box_world          # 显示框不变
    assert guarded.judge_box_world[2] < plain.box_world[2]
    assert guarded.error_world == (12., 8.)
    fat = evaluate_attack((1000., 500.), (edge,), skill(), 'right', projection, 0,
                          error_screen=(0., 0.))
    assert fat.box_world == plain.box_world and fat.in_range == plain.in_range


def test_invalid_position_error_fails_closed():
    plain = evaluate_attack((1000., 500.), (track((1080., 480., 30, 30)),), skill())
    assert plain.in_range == (1,)
    for error in [(float('nan'), 1.), (-1., 0.), (1., 2., 3.)]:
        blocked = evaluate_attack((1000., 500.), (track((1080., 480., 30, 30)),), skill(),
                                  error_screen=error)
        assert blocked.in_range == () and blocked.box_world is None
    huge = evaluate_attack((1000., 500.), (track((1080., 480., 30, 30)),), skill(),
                           error_screen=(1000., 1000.))
    assert huge.in_range == () and huge.judge_box_world is None


def test_stationary_state_reaches_the_combat_layer_without_a_can_attack_flag():
    state = StationaryPlayerState(mode='estimated', identity_status='locked', position_usable=True,
                                  feet_screen=(300., 200.), feet_world=(1000., 500.),
                                  error_screen=(11., 11.), source='minimap_scene',
                                  last_identity_ts=1., last_constraint_ts=2., timestamp=2.)
    assert 'can_attack' not in state.brief()


# ---- R2：视觉分支不能绕过定点仲裁 ----
def test_visual_candidate_cannot_bypass_the_uncertain_state(tmp_path):
    e = engine(tmp_path)
    image = scene()
    e.mobs.detect = with_mob()
    try:
        e.process(observation(1., image))
        e.player.result = confirmed()
        e.process(observation(1.1, image))
        # 强视觉跳到 (520,200)：状态机判定与预测矛盾 → 本帧不得输出攻击几何
        e.player.result = PlayerView(True, feet=(520., 200.), identity='labels_confirmed')
        snapshot = e.process(observation(1.2, image))
        assert snapshot.stationary_player.mode == 'uncertain'
        assert not snapshot.stationary_player.position_usable
        brief = snapshot.brief(now=1.2)
        assert brief['projection_source'] is None
        assert brief['attack']['box_world'] is None
        assert brief['mobs'][0]['world'] is None
    finally:
        e.close()


def test_weak_candidate_does_not_redefine_the_projection_source(tmp_path):
    e = engine(tmp_path)
    image = scene()
    e.mobs.detect = with_mob()
    try:
        e.process(observation(1., image))
        e.player.result = confirmed()
        e.process(observation(1.1, image))
        e.player.result = PlayerView(True, feet=(450., 200.), identity='tracked_body', source='body')
        snapshot = e.process(observation(1.2, image))
        assert snapshot.player.found                      # 原始检测结果照实输出
        assert snapshot.brief(now=1.2)['projection_source'] == 'stationary'
        assert snapshot.stationary_player.feet_screen == pytest.approx((300., 200.), abs=1.)
    finally:
        e.close()


def test_untrusted_dot_or_error_over_limit_yields_no_attack_geometry(tmp_path):
    e = engine(tmp_path)
    image = scene()
    e.mobs.detect = with_mob()
    try:
        e.process(observation(1., image))
        e.player.result = confirmed()
        e.process(observation(1.1, image))
        e.player.result = occluded()
        low = e.process(observation(1.2, image, confidence=.1))
        assert low.stationary_player.mode == 'uncertain'
        assert low.brief(now=1.2)['projection_source'] is None
        assert low.brief(now=1.2)['attack']['box_world'] is None
        # 视觉候选仍在也不能绕过：黄点不可信时没有完整位置约束
        e.player.result = confirmed()
        visual = e.process(observation(1.3, image, confidence=.1))
        assert visual.stationary_player.identity_status == 'locked'
        assert visual.brief(now=1.3)['projection_source'] is None
        assert visual.brief(now=1.3)['attack']['box_world'] is None
    finally:
        e.close()
    tight = engine(tmp_path/'tight', max_position_error_px=9.)
    tight.mobs.detect = with_mob()
    try:
        tight.process(observation(1., image))
        tight.player.result = confirmed()
        snapshot = tight.process(observation(1.1, image))
        assert not snapshot.stationary_player.position_usable     # 误差超限：失败关闭
        assert snapshot.brief(now=1.1)['mobs'][0]['world'] is None
    finally:
        tight.close()


# ---- F1：硬失效后仍由定点状态仲裁，旧视觉路径不得重新授权 ----
@pytest.mark.parametrize('candidate', [
    PlayerView(True, feet=(450., 200.), identity='tracked_body', source='body'),
    PlayerView(True, feet=(450., 200.), identity='labels_confirmed')])
def test_hard_reset_keeps_arbitration_so_visual_evidence_cannot_reauthorise(tmp_path, candidate):
    e = engine(tmp_path)
    image = scene()
    e.mobs.detect = with_mob()
    try:
        e.process(observation(1., image))
        e.player.result = confirmed()
        e.process(observation(1.1, image))
        e.player.result = occluded()
        assert e.process(observation(1.2, image)).stationary_player.position_usable
        # 平台变化是硬失效；帧内仍有 found=True 的候选，但不得再产生攻击几何
        e.player.result = candidate
        changed = e.process(observation(1.3, image, platform=15, reason='pose'))
        assert changed.stationary_player.mode == 'lost'
        assert not changed.stationary_player.position_usable
        assert changed.player.found                      # 原始检测结果照实输出，但没有被采纳
        brief = changed.brief(now=1.3)
        assert brief['projection_source'] is None and brief['attack']['box_world'] is None
        assert brief['attack']['in_range'] == ()
    finally:
        e.close()


def test_image_size_change_also_keeps_arbitration(tmp_path):
    e = engine(tmp_path)
    image = scene()
    e.mobs.detect = with_mob()
    try:
        e.process(observation(1., image))
        e.player.result = confirmed()
        e.process(observation(1.1, image))
        e.player.result = PlayerView(True, feet=(450., 200.), identity='tracked_body', source='body')
        resized = e.process(observation(1.3, scene((260, 420), seed=3)))
        assert resized.stationary_player.mode == 'lost'
        assert resized.brief(now=1.3)['projection_source'] is None
        assert resized.brief(now=1.3)['attack']['box_world'] is None
    finally:
        e.close()


def test_visual_evidence_is_still_used_after_leaving_the_stationary_strategy(tmp_path):
    """明确退出定点（reason=off_anchor）时交回旧策略：可见性判断保持不变。"""
    e = engine(tmp_path)
    image = scene()
    e.mobs.detect = with_mob()
    try:
        e.process(observation(1., image))
        e.player.result = confirmed()
        e.process(observation(1.1, image))
        e.player.result = PlayerView(True, feet=(300., 200.), identity='labels_confirmed')
        left = e.process(observation(1.2, image, stationary=False, reason='off_anchor'))
        assert left.stationary_player.mode == 'lost'
        assert left.brief(now=1.2)['projection_source'] == 'visual'
    finally:
        e.close()


# ---- F2：平台改变不能被软状态或光流失败掩盖 ----
def test_real_stationary_reason_flags_platform_change():
    from src.core import VisionLoop
    plan = SimpleNamespace(point=SimpleNamespace(platform_id=14), tolerance_px=60.)
    anchor = SimpleNamespace(plan=plan, anchor_x=500., state='hold')
    combat = SimpleNamespace(running=True, paused=False, worker=None, _anchor=anchor)
    pose = SimpleNamespace(ok=True, platform_id=15, x=500.)
    assert VisionLoop._stationary_reason(combat, pose) == 'pose'
    pose.platform_id = 14
    assert VisionLoop._stationary_reason(combat, pose) == ''
    pose.x = 700.
    assert VisionLoop._stationary_reason(combat, pose) == 'pose'
    pose.x = 500.
    combat.worker = SimpleNamespace()
    assert VisionLoop._stationary_reason(combat, pose) == 'worker'
    combat.worker = None
    anchor.state = 'sweep'
    assert VisionLoop._stationary_reason(combat, pose) == 'off_anchor'
    combat.running = False
    assert VisionLoop._stationary_reason(combat, pose) == 'session'


@pytest.mark.parametrize('reason', ['pose', 'worker'])
def test_platform_change_is_not_hidden_by_a_soft_reason(tmp_path, reason):
    """审核 F2 复现：平台 14→15、被遮挡、reason=pose/worker 时不得继续用旧坐标。"""
    e = engine(tmp_path)
    image = scene()
    e.mobs.detect = with_mob()
    try:
        e.process(observation(1., image))
        e.player.result = confirmed()
        e.process(observation(1.1, image))
        e.player.result = occluded()
        assert e.process(observation(1.2, image)).stationary_player.position_usable
        dropped = e.process(observation(1.3, image, stationary=False, reason=reason,
                                        platform=15, feet_y=650.))
        assert dropped.stationary_player.mode == 'lost'
        assert dropped.stationary_player.reason == 'platform_changed'
        assert not dropped.stationary_player.position_usable
        brief = dropped.brief(now=1.3)
        assert brief['projection_source'] is None and brief['attack']['box_world'] is None
    finally:
        e.close()


def test_platform_change_and_background_failure_together_clear_the_anchor(tmp_path):
    """平台改变 + 背景失配：平台必须先判定，不能返回 no_scene_shift 后还留着旧锚点。"""
    from src.perception.stationary import StationaryParams, StationaryPlayer
    player = StationaryPlayer(StationaryParams.from_cfg({
        'enabled': True, 'max_position_error_px': 20., 'actor_margin_px': 14.,
        'scene_residual_px': .5, 'anchor_error_px': 3.}))
    image = scene()
    for now in (1., 1.1):
        player.update(image, pose(now), confirmed(), now, stationary_allowed=True)
    flat = np.full_like(image, 30)          # 背景无法匹配
    state = player.update(flat, pose(1.2, platform=15), occluded(), 1.2, stationary_allowed=True)
    assert state.mode == 'lost' and state.reason == 'platform_changed'
    assert player._anchor is None


# ---- F3：任何位移/残差都要记账 ----
def test_sub_threshold_shift_is_still_accounted_in_the_error():
    """审核 F3 复现：低于旧阈值的 0.009px/帧 不能只改进位置、不改进误差。"""
    from src.perception.stationary import _Shift
    player, image, ts = acquired_helper()
    player._drift = 0.
    player._committed_ts = None
    for index in range(1, 2501):
        player._commit_shift(image, _Shift((.009, 0.), (.009*index, 0.), .2))
    assert player.brief()['drift_px'] == pytest.approx(2500*.2, abs=.1)
    state = player.update(image, pose(t=ts+.1), occluded(), ts+.1, stationary_allowed=True)
    assert state.mode == 'uncertain' and state.reason == 'error_exceeded'
    assert not state.position_usable


def test_zero_motion_with_residual_also_accumulates_error():
    from src.perception.stationary import _Shift
    player, image, ts = acquired_helper()
    player._drift = 0.
    player._committed_ts = None
    player._commit_shift(image, _Shift((0., 0.), (0., 0.), 0.))
    assert player.brief()['drift_px'] == 0.
    player._commit_shift(image, _Shift((0., 0.), (0., 0.), .2))
    assert player.brief()['drift_px'] == pytest.approx(.2, abs=1e-6)


# ---- F4：检测前与提交后同一份误差；学习必须在仲裁之后 ----
def test_predict_and_update_use_the_same_error_for_the_same_frame(tmp_path, monkeypatch):
    import src.perception.stationary as S
    monkeypatch.setattr(S, 'scene_shift', lambda *a, **k: (np.array([0., 0.], np.float32), .2))
    player = S.StationaryPlayer(S.StationaryParams.from_cfg({
        'enabled': True, 'max_position_error_px': 11.6, 'actor_margin_px': 14.,
        'scene_residual_px': .5, 'anchor_error_px': 3., 'quantum_error_px': 8.}))
    image = scene()
    for now in (1., 1.1):
        state = player.update(image, pose(now), confirmed(), now, stationary_allowed=True)
        assert state.mode == 'observed'
    prediction = player.predict(image, pose(1.2), 1.2, stationary_allowed=True)
    state = player.update(image, pose(1.2), occluded(), 1.2, stationary_allowed=True)
    # 本帧自身的位移已经记账：检测前就应判为不可信，不能先给区域再拒绝
    assert prediction.own is None and prediction.others == ()
    assert prediction.learning is False
    assert state.mode == 'uncertain' and state.reason == 'error_exceeded'
    assert state.error_screen is None


def test_predict_error_matches_committed_error_when_usable(tmp_path):
    player, image, ts = acquired_helper()
    prediction = player.predict(image, pose(t=ts+.1, actors=(actor_other(),)), ts+.1,
                                stationary_allowed=True)
    state = player.update(image, pose(t=ts+.1, actors=(actor_other(),)), occluded(), ts+.1,
                          stationary_allowed=True, actors=(actor_other(),))
    assert prediction.own is not None and state.position_usable
    assert prediction.error == pytest.approx(state.error_screen, abs=1e-9)
    assert prediction.own[2] == pytest.approx(max(state.error_screen), abs=1e-9)


def test_detector_defers_template_learning_until_commit(tmp_path):
    from tests.test_stationary_identity import setup as identity_setup
    det, image = identity_setup(tmp_path)
    calls = []
    det.body = SimpleNamespace(learn=lambda *a, **k: calls.append(a))
    det.feature.configured = True
    assert det.detect(image, 1., world=(0, 0), world_trusted=True, learn=True,
                      defer_learn=True).found
    assert calls == []                     # 检测期只登记候选
    assert det.commit_learning(False) is False and calls == []    # 仲裁未通过：丢弃
    det.detect(image, 1.1, world=(0, 0), world_trusted=True, learn=True, defer_learn=True)
    assert det.commit_learning(True) is True and len(calls) == 1
    # 未启用推迟时保持旧行为（直接写模板）
    det.detect(image, 1.2, world=(0, 0), world_trusted=True, learn=True)
    assert len(calls) == 2


def test_conflicting_visual_frame_never_reaches_template_learning(tmp_path):
    """审核 F4：真实检测链下，“上一帧 observed、本帧冲突”的学习请求必须在仲裁后丢弃。"""
    from src.perception.stationary import StationaryParams, StationaryPlayer
    from tests.test_stationary_identity import paste, read_templates, setup as identity_setup
    det, flat = identity_setup(tmp_path)
    tag, medal = read_templates(tmp_path)
    base = scene((240, 360), seed=5)
    own = paste(base, tag, medal, (180., 150.))
    moved = paste(base, tag, medal, (225., 150.))
    calls = []
    det.body = SimpleNamespace(learn=lambda *a, **k: calls.append(a))
    det.feature.configured = True
    player = StationaryPlayer(StationaryParams.from_cfg({
        'enabled': True, 'max_position_error_px': 20., 'actor_margin_px': 14.,
        'scene_residual_px': .5, 'anchor_error_px': 3., 'quantum_error_px': 8.}))
    view = det.detect(own, 1., world=(0, 0), world_trusted=True, defer_learn=True)
    assert view.found
    state = player.update(own, pose(1.), view, 1., stationary_allowed=True)
    assert state.mode == 'observed'
    assert det.commit_learning(player.learning_after_update(state)) is True
    assert len(calls) == 1
    # 强名字在 0.2 秒内右移 55px：与本帧预测冲突
    view2 = det.detect(moved, 1.2, world=None, world_trusted=False, defer_learn=True)
    assert view2.found
    state2 = player.update(moved, pose(1.2), view2, 1.2, stationary_allowed=True)
    assert state2.mode == 'uncertain' and state2.reason == 'visual_conflict'
    assert det.commit_learning(player.learning_after_update(state2)) is False
    assert len(calls) == 1                 # 冲突帧没有写模板


# ---- R4：退出定点上下文立即停止对外输出 ----

def actor_other():
    from src.world.localizer import WorldActor
    return WorldActor('other', (1200., 500.), (0., 0.), .9, False, (8., 8.))


def acquired_helper():
    from src.perception.stationary import StationaryParams, StationaryPlayer
    player = StationaryPlayer(StationaryParams.from_cfg({
        'enabled': True, 'max_position_error_px': 20., 'actor_margin_px': 14.,
        'scene_residual_px': .5, 'anchor_error_px': 3., 'quantum_error_px': 8.}))
    image = scene()
    state = None
    for now in (1., 1.1):
        state = player.update(image, pose(now), confirmed(), now, stationary_allowed=True)
    assert state.mode == 'observed' and state.position_usable
    return player, image, 1.1


# ---- R4：退出定点上下文立即停止对外输出 ----
@pytest.mark.parametrize('reason', ['off_anchor', 'session'])
def test_leaving_the_stationary_session_stops_reusing_old_coordinates(tmp_path, reason):
    e = engine(tmp_path)
    image = scene()
    e.mobs.detect = with_mob()
    try:
        e.process(observation(1., image))
        e.player.result = confirmed()
        e.process(observation(1.1, image))
        e.player.result = occluded()
        assert e.process(observation(1.2, image)).stationary_player.position_usable
        # 世界位置已经变了，但上下文已退出：不得再用旧坐标
        left = e.process(observation(1.3, image, stationary=False, reason=reason, x=1040.))
        assert left.stationary_player.mode == 'lost'
        assert not left.stationary_player.position_usable
        assert left.stationary_player.reason in ('session_ended', 'off_anchor')
        brief = left.brief(now=1.3)
        assert brief['projection_source'] is None and brief['attack']['box_world'] is None
    finally:
        e.close()


def test_moving_keys_win_over_a_temporarily_closed_context(tmp_path):
    """stationary_allowed=False 不能把“已在移动”当成短暂施法（审核 R4）。"""
    e = engine(tmp_path)
    image = scene()
    try:
        e.process(observation(1., image))
        e.player.result = confirmed()
        e.process(observation(1.1, image))
        e.player.result = occluded()
        moved = e.process(observation(1.2, image, stationary=False, reason='worker', keys=('right',)))
        assert moved.stationary_player.mode == 'lost'
        assert not moved.stationary_player.position_usable
        assert moved.brief(now=1.2)['projection_source'] is None
    finally:
        e.close()


def test_session_change_resets_the_anchor(tmp_path):
    e = engine(tmp_path)
    image = scene()
    try:
        e.process(observation(1., image, session=7))
        e.player.result = confirmed()
        e.process(observation(1.1, image, session=7))
        e.player.result = occluded()
        assert e.process(observation(1.2, image, session=7)).stationary_player.position_usable
        switched = e.process(observation(1.3, image, session=8))
        assert switched.stationary_player.mode == 'lost'
        assert not switched.stationary_player.position_usable
    finally:
        e.close()


# ---- R3：技能泛化与朝向重算沿用同一内缩 ----
def edge_perception(error_world, in_range=False):
    return dict(timestamp=1., stale=False, error='', player=dict(found=False),
                pose=dict(ok=True, x=1000., feet_y=500., platform=1, rope=None),
                mobs=[dict(track_id=1, mob_id='0100101', world=(1165., 500.),
                           world_bbox=(1165., 480., 30, 30), platform_id=1, fresh=True,
                           in_range=in_range, action='stand', min_overlap_area=0)],
                attack=dict(box_world=(830., 430., 340, 140), min_overlap_area=0,
                            error_world=error_world))


def test_skill_generalisation_keeps_the_conservative_hit_box():
    from src.combat.sweep_skills import sweep_cast_view
    cfg = load_config()
    assert cfg['sweep']['skill_generalization'] is True
    guarded = sweep_cast_view(edge_perception((11.5, 11.5)), cfg)
    assert guarded['mobs'][0]['in_range'] is False        # 边缘目标在误差内不再命中
    plain = sweep_cast_view(edge_perception(None), cfg)
    assert plain['mobs'][0]['in_range'] is True
    invalid = sweep_cast_view(edge_perception((float('nan'), 1.)), cfg)
    assert invalid['mobs'][0]['in_range'] is False        # 非法误差失败关闭


def test_facing_skill_cast_and_hold_share_the_same_inset():
    cfg = load_config()
    cfg['skills'][cfg['combat']['skill']]['needs_facing'] = True
    driver = SimpleNamespace(active=set(), facing='right',
                             key_down=lambda key: driver.active.add(key),
                             key_up=lambda key: driver.active.discard(key))
    caster = CastController(driver, cfg)
    edge = edge_perception((11.5, 11.5), in_range=True)
    assert caster.cast(edge) == {'ok': False, 'reason': 'no_target_or_cooldown'}
    plain = edge_perception(None, in_range=True)
    assert caster.cast(plain)['ok'] and caster.holding
    # 持续按键：同一误差下必须释放，零误差时保持
    left = edge_perception((11.5, 11.5), in_range=True)
    caster.maintain(left)
    assert not caster.holding
    caster.cast(plain)
    caster.maintain(plain)
    assert caster.holding
    caster.maintain(edge_perception((float('nan'), 0.), in_range=True))
    assert not caster.holding


def test_real_combat_loop_keeps_attacking_from_the_stationary_estimate(tmp_path):
    """R1：完整链路 FrameObservation → engine → snapshot → CombatLoop.tick 持续施法。"""
    from tests.test_anchor_patrol import anchor_scene
    from tests.test_patrol_route_loop import frame, kinds
    loop, core = anchor_scene(tmp_path)
    enable_tracking(core, True)
    core.cfg['sweep']['require_player_evidence'] = True
    e = engine(tmp_path/'engine')
    image = scene()
    e.mobs.detect = lambda f, ts: [MobDetection('0100101', (200, 180, 24, 30), .9, 'stand', ts)]
    t0 = time.perf_counter()

    def publish(step, **kw):
        snapshot = e.process(observation(t0+step, image, x=500., feet_y=200., platform=2, **kw))
        brief = snapshot.brief(now=t0+step)
        frame(core, t0+step, x=500., pid=2)     # 同步 M3 导航视图
        core.snapshot = dict(brief, pose=dict(brief['pose'], grounded=True))
        return snapshot

    try:
        publish(0.)
        e.player.result = confirmed()
        publish(.1)
        e.player.result = occluded()
        snapshot = publish(.2)
        assert not snapshot.player.found
        assert snapshot.stationary_player.position_usable
        assert core.snapshot['attack']['error_world'] is not None
        loop.tick(t0+.2)
        assert 'attack' in core.driver.active and loop.caster.holding
        assert 'perception_unavailable' not in kinds(loop)
        # 位置不可用后立即释放（同一入口）
        publish(.9, confidence=.1)
        loop.tick(t0+.9)
        assert 'attack' not in core.driver.active and not loop.caster.holding
    finally:
        loop.stop_session()
        e.close()


def test_closed_feature_keeps_requiring_visual_evidence(tmp_path):
    """关闭功能时 maintain 旧口径：没有视觉证据就不进入正常攻击阶段。"""
    from tests.test_anchor_patrol import anchor_scene
    from tests.test_patrol_route_loop import frame, kinds
    loop, core = anchor_scene(tmp_path)
    enable_tracking(core, False)
    t0 = time.perf_counter()
    try:
        frame(core, t0, x=500., pid=2)
        core.snapshot['player'] = {'found': False}
        core.snapshot['stationary_player'] = stationary(True)
        loop.tick(t0)
        assert 'attack' not in core.driver.active
    finally:
        loop.stop_session()



# ---- 战斗循环：定点不因单纯视觉丢失触发跳跃恢复（02A §9.2） ----
def enable_tracking(core, enabled=True):
    core.cfg['perception']['player'].setdefault('stationary_tracking', {})['enabled'] = enabled
    return core


def anchor_loop(tmp_path, tracking=True):
    from tests.test_anchor_patrol import anchor_scene
    loop, core = anchor_scene(tmp_path)
    enable_tracking(core, tracking)
    return loop, core


def stationary(usable):
    return {'mode': 'estimated' if usable else 'uncertain', 'identity_status': 'locked',
            'position_usable': usable, 'source': 'minimap_scene' if usable else 'none'}


def test_no_automatic_jump_in_stationary_mode_even_without_position_evidence(tmp_path):
    """新定点模式：单纯视觉丢失不得自动跳跃解除遮挡（位置可用与否都一样）。"""
    from tests.test_patrol_route_loop import frame, kinds
    loop, core = anchor_loop(tmp_path)
    try:
        t = time.perf_counter()
        frame(core, t, x=500.)
        loop.tick(t)
        for step in range(1, 35):
            frame(core, t+step, x=500.)
            core.snapshot['player'] = {'found': False}
            core.snapshot['stationary_player'] = stationary(step % 2 == 0)
            loop.tick(t+step)
        assert 'anchor_recognition_jump' not in kinds(loop)
        assert loop.running
    finally:
        loop.stop_session()


def test_anchor_recovery_jump_is_preserved_when_the_feature_is_disabled(tmp_path):
    """关闭新功能时保留旧行为：长期失识别仍跳一次（两套模式分别验收）。"""
    from tests.test_patrol_route_loop import frame, kinds
    loop, core = anchor_loop(tmp_path, tracking=False)
    try:
        t = time.perf_counter()
        frame(core, t, x=500.)
        loop.tick(t)
        for step in range(1, 35):
            frame(core, t+step, x=500.)
            core.snapshot['player'] = {'found': False}
            core.snapshot['stationary_player'] = stationary(False)
            loop.tick(t+step)
        assert 'anchor_recognition_jump' in kinds(loop)
    finally:
        loop.stop_session()
