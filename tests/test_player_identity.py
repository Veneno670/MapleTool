"""身份状态机的冲突与外观学习门禁（06A §7.5、§9）。"""
import json

import cv2
import numpy as np
import pytest

from src.common.config import load_config
from src.player.appearance import Appearance
from src.player.evidence import Cluster
from src.player.identity import AMBIGUOUS, LOCKED, Frame, IdentityMachine
from src.player.templates import PlayerTemplates
from src.player.tracker import SelfParams


def params():
    return SelfParams.from_cfg(load_config()['perception']['self_tracking'])


def machine():
    return IdentityMachine(params(), 1.)


def cluster(feet, kinds=('name_full',), score=.95):
    return Cluster(feet, kinds, 0, score)


def locked_machine():
    watch = machine()
    for index in range(3):
        watch.update(Frame(ts=1. + index * .2, mode='patrol',
                           strong=(cluster((100., 100.)),),
                           strong_in_gate=(cluster((100., 100.)),),
                           gate=(100., 100., 20.), pose_world=(0., 0.),
                           pose_trusted=True, shift=(0., 0.)))
    assert watch.state == LOCKED
    return watch


def test_visual_conflict_voids_estimate_after_conflict_frames():
    """门控内弱簇离估计位置太远（§7.5）：连续 conflict_frames 帧后作废估计。"""
    class Estimate:
        feet_screen = (100., 100.)
        error = (2., 2.)
        usable = True
        reason = ''

    watch = locked_machine()
    weak = Cluster((150., 100.), ('medal', 'hat'), 0, .9)
    base = dict(ts=2., mode='patrol', weak_in_gate=(weak,), gate=(100., 100., 40.),
                estimate=Estimate(), pose_world=(0., 0.), pose_trusted=True, shift=(0., 0.))
    first = watch.update(Frame(**base))
    assert first.position == 'estimated'          # 第一帧仍用估计位置
    second = watch.update(Frame(**{**base, 'ts': 2.2}))
    assert second.position == 'unusable' and second.reason == 'visual_conflict'


def test_ambiguous_state_ignores_weak_evidence_and_clears_later():
    watch = locked_machine()
    from src.player.contract import OtherRegion
    other = OtherRegion(100., 100., 30., 'other', True)
    frame = Frame(ts=2., mode='patrol', weak_in_gate=(Cluster((100., 100.), ('medal', 'hat'), 0, .9),),
                  gate=(100., 100., 25.), pose_world=(0., 0.), pose_trusted=True,
                  shift=(0., 0.), others=(other,))
    result = watch.update(frame)
    assert result.identity == AMBIGUOUS and result.position == 'unusable'
    assert not result.seen
    # 歧义持续 ambiguous_clear_s 之后回到 locked
    cleared = None
    for index in range(1, 8):
        cleared = watch.update(Frame(ts=2. + index * .2, mode='patrol', gate=(100., 100., 25.),
                                     pose_world=(0., 0.), pose_trusted=True, shift=(0., 0.)))
    assert cleared.identity == LOCKED


def body_templates(tmp_path):
    directory = tmp_path / 'player'
    directory.mkdir()
    tag = np.full((18, 48, 3), (40, 40, 160), np.uint8)
    cv2.putText(tag, 'AB', (4, 14), cv2.FONT_HERSHEY_SIMPLEX, .45, (255, 255, 255), 1, cv2.LINE_AA)
    cv2.imwrite(str(directory / 'nametag.png'), tag)
    cv2.imwrite(str(directory / 'medal.png'), np.full((16, 30, 3), 120, np.uint8))
    body = np.random.default_rng(3).integers(0, 255, (60, 40, 3), dtype=np.uint8)
    cv2.imwrite(str(directory / 'body.png'), body)
    (directory / 'meta.json').write_text(json.dumps({
        'character': '测试', 'medal_offset': [0., 18.], 'feet_offset': [-4., -14.],
        'body_offset': [20., 40.]}), encoding='utf-8')
    return directory


def appearance(tmp_path, **overrides):
    cfg = dict(load_config()['perception']['self_tracking'])
    cfg.update(overrides)
    templates = PlayerTemplates(body_templates(tmp_path), cfg)
    return Appearance(SelfParams.from_cfg(cfg), templates)


def frame(size=(400, 200), body=None):
    """纯色背景 + 一块清晰前景：GrabCut 需要真实的前景/背景差异。"""
    width, height = size
    image = np.full((height, width, 3), 60, np.uint8)
    if body is None:
        body = (40, 20, 40, 70)
    x, y, w, h = body
    # 前景比学习框小一圈：贴住左右边界会被判为“可能与他人重叠”，故意留出背景边
    inset = 8
    rng = np.random.default_rng(9)
    patch = rng.integers(0, 255, (max(1, h - 2 * inset), max(1, w - 2 * inset), 3), dtype=np.uint8)
    image[y + inset:y + inset + patch.shape[0], x + inset:x + inset + patch.shape[1]] = patch
    return image


def test_learning_requires_strong_locked_and_no_neighbours(tmp_path):
    learn = appearance(tmp_path)
    image = frame(body=(80, 20, 40, 60))
    nametag_center = (100., 60.)
    assert not learn.maybe_learn(image, (104., 74.), nametag_center, 1., identity='locked',
                                 evidence='weak', mode='patrol')
    assert not learn.maybe_learn(image, (104., 74.), nametag_center, 1., identity='ambiguous',
                                 evidence='strong', mode='patrol')
    assert not learn.maybe_learn(image, (104., 74.), nametag_center, 1., identity='locked',
                                 evidence='strong', mode='recovering')
    assert not learn.maybe_learn(image, (104., 74.), nametag_center, 1., identity='locked',
                                 evidence='strong', mode='patrol', clusters=2)
    assert learn.learned == []


def test_learning_respects_interval_and_isolation(tmp_path):
    learn = appearance(tmp_path)
    image = frame(body=(80, 20, 40, 60))
    from src.player.contract import OtherRegion
    other = OtherRegion(104., 74., 20., 'other', True)
    assert not learn.maybe_learn(image, (104., 74.), (100., 60.), 1., identity='locked',
                                 evidence='strong', mode='patrol', others=(other,))
    assert learn.maybe_learn(image, (104., 74.), (100., 60.), 1., identity='locked',
                             evidence='strong', mode='patrol')
    assert len(learn.learned) == 1
    # 间隔内不重复学习（返回值表示“这次是否写入/刷新”，被门禁拒绝就是 False）
    assert not learn.maybe_learn(image, (104., 74.), (100., 60.), 1.1, identity='locked',
                                 evidence='strong', mode='patrol')
    assert len(learn.learned) == 1
    # 不同姿势：间隔到了会再存一张
    different = frame((400, 200), body=(280, 20, 40, 60))
    assert learn.maybe_learn(different, (300., 74.), (296., 60.), 2., identity='locked',
                             evidence='strong', mode='patrol')
    assert len(learn.learned) == 2


def test_learning_prunes_by_ttl_and_capacity(tmp_path):
    learn = appearance(tmp_path, learn_ttl_s=5., learn_max_templates=2)
    for index, offset in enumerate((100, 120, 140)):
        image = frame(body=(offset - 20, 20, 40, 60))
        learn.maybe_learn(image, (float(offset), 74.), (offset - 4., 60.), 1. + index * .6,
                          identity='locked', evidence='strong', mode='patrol')
    assert len(learn.learned) <= 2
    stale = learn.learned[0].ts
    learn.maybe_learn(frame(body=(176, 20, 40, 60)), (200., 74.), (196., 60.), stale + 10.,
                      identity='locked', evidence='strong', mode='patrol')
    assert all(item.ts >= stale + 10. - 5. for item in learn.learned)


def test_learning_skips_when_no_static_body_template(tmp_path):
    directory = tmp_path / 'player'
    directory.mkdir()
    tag = np.full((18, 48, 3), (40, 40, 160), np.uint8)
    cv2.putText(tag, 'AB', (4, 14), cv2.FONT_HERSHEY_SIMPLEX, .45, (255, 255, 255), 1, cv2.LINE_AA)
    cv2.imwrite(str(directory / 'nametag.png'), tag)
    cv2.imwrite(str(directory / 'medal.png'), np.full((16, 30, 3), 120, np.uint8))
    (directory / 'meta.json').write_text(json.dumps({
        'character': '测试', 'medal_offset': [0., 18.], 'feet_offset': [-4., -14.]}),
        encoding='utf-8')
    templates = PlayerTemplates(directory, load_config()['perception']['self_tracking'])
    learn = Appearance(params(), templates)
    assert not learn.enabled
    assert not learn.maybe_learn(frame(), (104., 74.), (100., 60.), 1., identity='locked',
                                 evidence='strong', mode='patrol')
