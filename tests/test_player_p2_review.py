"""P2 复审必修项：跨帧缓存不重复计命中、默认配置换人、暂停恢复、歧义计时、弱簇一致性。"""
import json
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from src.common.config import load_config
from src.minimap.tracker import MinimapResult
from src.player.contract import OtherDot, OtherRegion, TrackingContext
from src.player.evidence import Cluster
from src.player.identity import AMBIGUOUS, LOCKED, Frame, IdentityMachine
from src.player.tracker import SelfParams, SelfTracker

WIDTH, HEIGHT = 320, 240
FEET = (160., 170.)
PLATE = (40, 40, 160)


def params(**overrides):
    cfg = dict(load_config()['perception']['self_tracking'])
    cfg.update(overrides)
    return SelfParams.from_cfg(cfg)


def nametag():
    tag = np.full((18, 48, 3), PLATE, np.uint8)
    cv2.putText(tag, 'AB', (4, 14), cv2.FONT_HERSHEY_SIMPLEX, .45, (255, 255, 255), 1, cv2.LINE_AA)
    return tag


def medal():
    return np.random.default_rng(5).integers(0, 255, (20, 36, 3), dtype=np.uint8)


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


def templates_dir(tmp_path):
    directory = tmp_path / 'player'
    directory.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(directory / 'nametag.png'), nametag())
    cv2.imwrite(str(directory / 'medal.png'), medal())
    (directory / 'meta.json').write_text(json.dumps({
        'character': '测试', 'medal_offset': [0., 18.], 'feet_offset': [-4., -14.]}),
        encoding='utf-8')
    return directory


def tracker(tmp_path, **overrides):
    cfg = dict(load_config()['perception']['self_tracking'])
    cfg.update(overrides)
    return SelfTracker(templates_dir(tmp_path), cfg, 1., exclude=[(0, 0, 0, 0)])


def pose(world=(0., 0.), ts=1., *, trusted=True, others=()):
    minimap = MinimapResult(True, '', (0, 0, 100, 80), (0, 0), 1., False, None, None, 0, ts, [],
                            1., 1., not trusted)
    return SimpleNamespace(ok=True, t=ts, x=world[0], feet_y=world[1], raw_x=world[0],
                           raw_y=world[1], platform_id=1, rope_id=None, minimap=minimap,
                           step=(2., 2.), others=others)


def draw(image, feet, *, plate=True, badge=True):
    center = (feet[0] - (-4.), feet[1] - (-14.))
    tag = nametag()
    if plate:
        tx, ty = int(round(center[0] - 24)), int(round(center[1] - 9))
        image[ty:ty + 18, tx:tx + 48] = tag
    if badge:
        mx, my = int(round(center[0] - 18)), int(round(center[1] + 10))
        image[my:my + 20, mx:mx + 36] = medal()


def feed(watch, *, ts, feet=FEET, world=(0., 0.), plate=True, badge=True, mode='patrol',
         session=1, trusted=True, others=(), bg_shift=(0, 0)):
    image = background()
    if bg_shift != (0, 0):
        matrix = np.float32([[1, 0, bg_shift[0]], [0, 1, bg_shift[1]]])
        image = cv2.warpAffine(image, matrix, (WIDTH, HEIGHT), borderMode=cv2.BORDER_REPLICATE)
    if plate or badge:
        draw(image, feet, plate=plate, badge=badge)
    context = (TrackingContext('stationary', session, (1, feet[0], 8.))
               if mode == 'stationary' else TrackingContext(mode, session))
    return watch.update(image, pose(world, ts, trusted=trusted, others=others), context, ts,
                        int(ts * 10))


def lock(watch, *, mode='patrol'):
    observation = None
    for index in range(3):
        observation = feed(watch, ts=1. + index * .2, mode=mode)
    assert observation.identity == 'locked'
    return observation


# ---- 必修 1：跨帧缓存不能重复计命中 ----

def test_wide_scan_cache_does_not_repeat_one_detection(tmp_path):
    """预算只够扫两条横带时，同一块名牌只能在“扫到它的那一帧”计一次命中。"""
    watch = tracker(tmp_path, wide_budget_ms=0.)
    frames = []
    for index in range(6):
        frames.append(feed(watch, ts=1. + index * .2))
    # 名牌在 0 号横带：0、2、4 帧扫到它，至少第 3 帧时还不足以建立身份
    assert frames[2].identity != 'locked'
    assert frames[-1].identity == 'locked'


def test_stale_wide_cluster_can_not_be_used_for_anchor(tmp_path):
    watch = tracker(tmp_path, wide_budget_ms=0.)
    feed(watch, ts=1.)                      # 第 0 帧扫到名牌
    before = watch.camera.anchored
    for index in range(1, 3):               # 这两帧没扫到它：不能靠旧缓存建立身份
        feed(watch, ts=1. + index * .2)
    assert not watch.camera.anchored and not before
    assert watch.identity.state != LOCKED


# ---- 必修 2：默认配置下换人机制必须能生效 ----

def test_challenger_switch_works_with_default_config(tmp_path):
    watch = tracker(tmp_path)                # 默认 challenger_scan_s = 1.0、window = 1.0、hits = 3
    lock(watch)
    target = (FEET[0] + 120., FEET[1])
    switched = None
    for index in range(8):
        image = background()
        draw(image, target)                  # 远处出现同一块名牌（别人/自己错位），自己不可见
        observation = watch.update(image, pose((0., 0.), 2. + index * .2),
                                   TrackingContext('patrol', 1), 2. + index * .2, index)
        if observation.reason == 'identity_switched':
            switched = observation
            break
    assert switched is not None, '默认配置下必须能在 1 秒窗口内凑够 3 次命中'
    assert switched.identity == 'locked' and switched.seen
    assert switched.feet_screen[0] == pytest.approx(target[0], abs=4.)


# ---- 必修 3：暂停恢复 ----

def test_pause_invalidates_scene_reference_and_gates_resume(tmp_path):
    watch = tracker(tmp_path)
    lock(watch, mode='stationary')
    feed(watch, ts=2., mode='stationary', plate=False, badge=False)
    assert watch.scene.has_reference
    feed(watch, ts=3., mode='paused')
    resumed = feed(watch, ts=4., mode='stationary', feet=(FEET[0] + 90., FEET[1]))
    assert not watch.scene.has_reference        # §6.7：恢复后旧背景参考作废
    assert not resumed.seen                     # 超出 resume_gate_px，不能直接接
    assert resumed.identity == 'locked'


def test_resume_timeout_loses_identity(tmp_path):
    watch = tracker(tmp_path)
    lock(watch, mode='stationary')
    feed(watch, ts=2., mode='paused')
    last = None
    for index in range(1, 12):
        last = feed(watch, ts=2. + index, mode='stationary', plate=False, badge=False)
        if last.identity == 'lost':
            break
    assert last.identity == 'lost'


def test_resume_accepts_nearby_strong_evidence(tmp_path):
    watch = tracker(tmp_path)
    lock(watch, mode='stationary')
    feed(watch, ts=2., mode='paused')
    resumed = feed(watch, ts=3., mode='stationary')
    assert resumed.seen and resumed.identity == 'locked'


# ---- 必修 4：歧义退出计时与学习禁令 ----

def locked_machine():
    watch = IdentityMachine(params(), 1.)
    full = Cluster((100., 100.), ('name_full',), 0, .95)
    for index in range(3):
        watch.update(Frame(ts=1. + index * .2, mode='patrol', strong=(full,),
                           strong_in_gate=(full,), gate=(100., 100., 20.),
                           pose_world=(0., 0.), pose_trusted=True, shift=(0., 0.)))
    assert watch.state == LOCKED
    return watch


def test_ambiguity_requires_continuous_clear_time_to_exit():
    watch = locked_machine()
    other = OtherRegion(100., 100., 30., 'other', True)
    # 歧义持续到 t=2.6（超过 ambiguous_clear_s=0.5），期间一直有歧义
    for ts in (2., 2.2, 2.4, 2.6):
        result = watch.update(Frame(ts=ts, mode='patrol', gate=(100., 100., 25.),
                                    pose_world=(0., 0.), pose_trusted=True, shift=(0., 0.),
                                    others=(other,)))
    assert result.identity == AMBIGUOUS
    # 歧义消失后必须从“最后一帧有歧义之后”重新连续计满 0.5 s，而不是用歧义开始时间
    still = watch.update(Frame(ts=2.8, mode='patrol', gate=(100., 100., 25.),
                               pose_world=(0., 0.), pose_trusted=True, shift=(0., 0.)))
    assert still.identity == AMBIGUOUS
    cleared = watch.update(Frame(ts=3.3, mode='patrol', gate=(100., 100., 25.),
                                 pose_world=(0., 0.), pose_trusted=True, shift=(0., 0.)))
    assert cleared.identity == LOCKED


def test_learning_is_forbidden_while_ambiguity_reason_present():
    watch = locked_machine()
    other = OtherRegion(100., 100., 30., 'other', True)
    full = Cluster((100., 100.), ('name_full',), 0, .95)
    result = watch.update(Frame(ts=2., mode='patrol', strong=(full,), strong_in_gate=(full,),
                                gate=(100., 100., 25.), pose_world=(0., 0.),
                                pose_trusted=True, shift=(0., 0.), others=(other,)))
    assert result.seen and result.evidence == 'strong'      # 强证据仍然可用
    assert result.learn is False                            # 但在他人重叠时不许学外观


# ---- 必修 5：弱簇逐个判断，镜头不可用时只看门控 ----

def test_weak_cluster_in_gate_is_accepted_without_estimate():
    watch = locked_machine()
    weak = Cluster((108., 100.), ('medal', 'hat'), 0, .9)   # 距门控中心 8 px
    result = watch.update(Frame(ts=2., mode='patrol', weak_in_gate=(weak,),
                                gate=(100., 100., 25.), estimate=None,
                                estimate_reason='scene_unmeasured', pose_world=(0., 0.),
                                pose_trusted=True, shift=(0., 0.)))
    assert result.position == 'visual' and result.evidence == 'weak'


def test_weak_consistency_is_judged_per_cluster():
    class Estimate:
        feet_screen = (100., 100.)
        error = (2., 2.)
        usable = True
        reason = ''

    def run(cluster):
        watch = locked_machine()
        return watch.update(Frame(ts=2., mode='patrol', weak_in_gate=(cluster,),
                                  gate=(100., 100., 30.), estimate=Estimate(),
                                  pose_world=(0., 0.), pose_trusted=True, shift=(0., 0.)))

    near = run(Cluster((102., 100.), ('medal', 'hat'), 0, .9))     # 与估计一致
    far = run(Cluster((125., 100.), ('medal', 'hat'), 0, .9))      # 与估计矛盾
    assert near.position == 'visual' and near.feet_screen == (102., 100.)
    assert far.position != 'visual'                                # 矛盾的那条不采纳


def test_resume_accepts_weak_evidence_only_when_minimap_reading_unchanged():
    weak = Cluster((102., 100.), ('medal', 'hat'), 0, .9)

    def resume_frame(world):
        return Frame(ts=2., mode='patrol', weak_in_gate=(weak,), gate=(100., 100., 25.),
                     pose_world=world, pose_trusted=True, shift=None, resume=True,
                     resumed_world=(0., 0.))

    changed = locked_machine()
    changed.pause()
    moved = changed.update(resume_frame((50., 0.)))
    assert moved.position != 'visual' and moved.evidence == 'none'

    unchanged = locked_machine()
    unchanged.pause()
    accepted = unchanged.update(resume_frame((0., 0.)))
    assert accepted.position == 'visual' and accepted.evidence == 'weak'
