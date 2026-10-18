"""P2 第二次复审：长暂停恢复、同帧丢失清模板、恢复弱证据单位与基准、换参考提前触发。"""
import json

import numpy as np

import pytest

from src.common.config import load_config
from src.player.appearance import LearnedTemplate
from src.player.contract import TrackingContext
from src.player.identity import Frame, IdentityMachine
from src.player.scene import FLOW_RELIABLE_PX, SceneTracker
from src.player.tracker import SelfParams, SelfTracker
from src.player.evidence import Cluster

from tests.test_player_p2_review import (FEET, background, draw, feed, lock, nametag, pose,
                                         templates_dir)


def pause_for(watch, *, start, seconds, mode, step=0.5):
    """按真实帧率暂停：暂停帧一直进来，最后一帧紧挨着恢复首帧。"""
    count = int(round(seconds / step))
    for index in range(count):
        feed(watch, ts=start + index * step, mode='paused')
    end = start + count * step
    feed(watch, ts=end - 0.05, mode='paused')     # 恢复前最后一帧紧挨着恢复首帧
    return end


def make_tracker(tmp_path, **overrides):
    cfg = dict(load_config()['perception']['self_tracking'])
    cfg.update(overrides)
    return SelfTracker(templates_dir(tmp_path), cfg, 1., exclude=[(0, 0, 0, 0)])


# ---- 必修 1：长暂停后身份保持，门控不扩张 ----

@pytest.mark.parametrize('mode', ['patrol', 'stationary'])
def test_resume_after_long_pause_keeps_identity(tmp_path, mode):
    watch = make_tracker(tmp_path)
    lock(watch, mode=mode)
    resume_ts = pause_for(watch, start=2., seconds=30., mode=mode)   # 暂停 30 秒
    resumed = feed(watch, ts=resume_ts, mode=mode)   # 恢复首帧：名牌仍在原地
    assert resumed.identity == 'locked' and resumed.seen
    # 暂停时长不计入“看不到自己”的间隔：时钟被冻结在暂停最后一帧
    assert watch.identity.last_seen_ts >= resume_ts - 0.6
    assert resumed.reason == 'tracked_strong'


@pytest.mark.parametrize('mode', ['patrol', 'stationary'])
def test_gate_radius_does_not_grow_during_pause(tmp_path, mode):
    watch = make_tracker(tmp_path)
    lock(watch, mode=mode)
    resume_ts = pause_for(watch, start=2., seconds=30., mode=mode)
    context = (TrackingContext('stationary', 1, (1, FEET[0], 8.)) if mode == 'stationary'
               else TrackingContext('patrol', 1))
    gate = watch._gate(None, context, resume_ts + 0.1)   # 恢复后紧接一帧，还没接受到证据
    growth = gate[2] - watch.params.gate_min_px
    assert 0 <= growth <= watch.params.gate_speed_patrol_px_s * 0.2


# ---- 必修 2：同一帧里丢失又重建，也要清空在线外观 ----

def test_loss_and_reacquire_in_one_frame_clears_appearance(tmp_path):
    watch = make_tracker(tmp_path)
    lock(watch)
    image = background()[:20, :20].copy()
    mask = np.full(image.shape[:2], 255, np.uint8)
    watch.appearance.learned.append(LearnedTemplate(image, mask, (0, 0), 'right', 1.5))
    watch.extractor.learned_body = ((image, mask, (0, 0), 'right'),)
    # 巡逻 hold=3 s：直接跳到 5 s 之后，本帧既判丢失、又因看到强证据重新进入 acquiring
    observation = feed(watch, ts=7.)
    assert watch.appearance.learned == []
    assert watch.extractor.learned_body == ()
    assert observation.identity in ('lost', 'acquiring')


# ---- 必修 3：恢复弱证据的单位与基准 ----

def _locked(scale=1.0):
    machine = IdentityMachine(SelfParams.from_cfg(
        load_config()['perception']['self_tracking']), scale)
    full = Cluster((100., 100.), ('name_full',), 0, .95)
    for index in range(3):
        machine.update(Frame(ts=1. + index * .2, mode='patrol', strong=(full,),
                             strong_in_gate=(full,), gate=(100., 100., 20.),
                             pose_world=(0., 0.), pose_trusted=True, shift=(0., 0.)))
    assert machine.state == 'locked'
    return machine


def test_resume_weak_evidence_compares_screen_distance():
    machine = _locked(scale=2.0)                # 世界 1 px = 屏幕 0.5 px
    machine.pause((0., 0.), 2.)
    weak = Cluster((102., 100.), ('medal', 'hat'), 0, .9)
    # 世界距离 10 → 屏幕 5 px ≤ weak_consistency_px(6)：应当接受
    result = machine.update(Frame(ts=2.2, mode='patrol', weak_in_gate=(weak,),
                                  gate=(100., 100., 25.), pose_world=(10., 0.),
                                  pose_trusted=True, shift=None, resume=True,
                                  resumed_world=(0., 0.)))
    assert result.position == 'visual' and result.evidence == 'weak'


def test_resume_weak_evidence_uses_last_trusted_world_before_pause():
    machine = _locked(scale=1.0)
    machine.pause((100., 0.), 2.)               # 暂停前最后一次可信小地图读数不是锚点 (0,0)
    weak = Cluster((102., 100.), ('medal', 'hat'), 0, .9)
    result = machine.update(Frame(ts=2.2, mode='patrol', weak_in_gate=(weak,),
                                  gate=(100., 100., 25.), pose_world=(103., 0.),
                                  pose_trusted=True, shift=None, resume=True,
                                  resumed_world=(100., 0.)))
    assert result.position == 'visual' and result.evidence == 'weak'


# ---- 可选：换参考的提前触发与配置约束 ----

def test_rebase_when_inlier_ratio_nears_gate():
    from tests.test_player_scene import texture, window
    cfg = dict(load_config()['perception']['self_tracking'])
    cfg.update(scene_rebase_px=FLOW_RELIABLE_PX, scene_rebase_inlier_margin=0.05)
    image = texture()
    tracker_ = SceneTracker(SelfParams.from_cfg(cfg), exclude=())
    tracker_.anchor(window(image))
    result = tracker_.measure(window(image, 40, 0))   # 位移未超阈值，但内点比例已接近下限
    assert result.ok and result.reason == 'rebased'
    assert tracker_.rebases == 1


def test_rebase_config_must_stay_within_flow_range():
    cfg = dict(load_config()['perception']['self_tracking'])
    cfg['scene_rebase_px'] = FLOW_RELIABLE_PX + 20.
    with pytest.raises(ValueError, match='光流'):
        SelfParams.from_cfg(cfg)
