"""人物识别的契约与配置校验（06A §3、§13）。

P1 阶段：SelfTracker 恒定输出 unusable，证据/身份/镜头在 P2 实装；这里锁定“契约不可违反、
配置非法必须失败关闭”这条底线。
"""
import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from src.common.config import load_config
from src.player.contract import OtherDot, OtherRegion, SelfObservation, TrackingContext
from src.player.others import OtherDotDetector, OthersParams
from src.player.templates import PlayerTemplates, foreground_mask, polygon_mask
from src.player.tracker import SelfParams, SelfTracker


def self_cfg():
    return dict(load_config()['perception']['self_tracking'])


def usable_observation(**changes):
    values = dict(ts=1., frame_id=1, identity='locked', seen=True, evidence='strong',
                  position='visual', feet_screen=(100., 200.), feet_world=(50., 300.),
                  error_screen=(0., 0.))
    values.update(changes)
    return SelfObservation(**values)


def templates_dir(tmp_path, *, medal=True, meta=True, glyph=True):
    directory = tmp_path / 'player'
    directory.mkdir(exist_ok=True)
    tag = np.full((18, 48, 3), (40, 40, 160), np.uint8)
    if glyph:
        tag[6:12, 6:42] = (250, 250, 250)
    cv2.imwrite(str(directory / 'nametag.png'), tag)
    if medal:
        cv2.imwrite(str(directory / 'medal.png'), np.full((10, 30, 3), (30, 120, 220), np.uint8))
    if meta:
        (directory / 'meta.json').write_text(json.dumps(
            {'character': '测试', 'medal_offset': [0., 18.], 'feet_offset': [-4., -14.]}),
            encoding='utf-8')
    return directory


# ---- 契约 ----

def test_tracking_context_validates_mode_session_and_anchor():
    assert TrackingContext('idle', 0).brief() == {'mode': 'idle', 'session': 0, 'anchor': None}
    assert TrackingContext('stationary', 3, (12, 100., 8.)).brief()['anchor'] == [12, 100., 8.]
    with pytest.raises(ValueError, match='模式'):
        TrackingContext('standing', 0)
    with pytest.raises(ValueError, match='整数'):
        TrackingContext('idle', 1.5)
    with pytest.raises(ValueError, match='不能为负'):
        TrackingContext('idle', -1)
    with pytest.raises(ValueError, match='定点锚点'):
        TrackingContext('stationary', 0)
    with pytest.raises(ValueError, match='只有定点'):
        TrackingContext('patrol', 0, (1, 2., 3.))
    with pytest.raises(ValueError, match='平台编号'):
        TrackingContext('stationary', 0, ('1', 2., 3.))
    with pytest.raises(ValueError, match='容差'):
        TrackingContext('stationary', 0, (1, 2., -3.))


def test_self_observation_enforces_invariants():
    observation = usable_observation()
    assert observation.brief()['position'] == 'visual'
    with pytest.raises(ValueError, match='全部为 None'):
        usable_observation(position='unusable')
    with pytest.raises(ValueError, match='必须同时给出'):
        usable_observation(feet_screen=None)
    with pytest.raises(ValueError, match='seen=True'):
        usable_observation(seen=False, evidence='none')
    with pytest.raises(ValueError, match='证据等级'):
        usable_observation(evidence='none')
    with pytest.raises(ValueError, match='不得输出可用位置'):
        SelfObservation(ts=1., frame_id=1, identity='unknown', seen=False, evidence='none',
                        position='estimated', feet_screen=(1., 2.), feet_world=(1., 2.),
                        error_screen=(0., 0.))
    with pytest.raises(ValueError, match='误差必须非负'):
        usable_observation(error_screen=(-1., 0.))
    with pytest.raises(ValueError, match='只在看见自己时'):
        usable_observation(nametag_box=(1, 2, 3, 4), seen=False, evidence='none',
                           position='unusable', feet_screen=None, feet_world=None,
                           error_screen=None, identity='locked')
    with pytest.raises(ValueError, match='未知的身份状态'):
        usable_observation(identity='confident')
    with pytest.raises(ValueError, match='未知的证据等级'):
        usable_observation(evidence='medium')
    with pytest.raises(ValueError, match='未知的位置状态'):
        usable_observation(position='good')


def test_self_observation_brief_is_json_serializable():
    observation = usable_observation(others=(OtherRegion(10, 20, 5, 'other', True),),
                                     last_seen_ts=1., last_strong_ts=1., reason='tracked_strong',
                                     diag={'clusters': 1})
    data = json.loads(json.dumps(observation.brief(), ensure_ascii=False))
    assert data['others'][0]['trusted'] is True
    assert data['feet_screen'] == [100., 200.] and data['reason'] == 'tracked_strong'
    assert set(data) == {'ts', 'frame_id', 'identity', 'seen', 'evidence', 'position',
                         'feet_screen', 'feet_world', 'error_screen', 'nametag_box', 'body_box',
                         'others', 'last_seen_ts', 'last_strong_ts', 'reason', 'diag'}


def test_other_dot_and_region_validate_values():
    dot = OtherDot('other', (10., 20.), (100., 200.), confidence=.8, confirmed=True)
    assert dot.brief()['world_feet'] == [100., 200.]
    with pytest.raises(ValueError, match='点位类型'):
        OtherDot('enemy', (1., 2.), (1., 2.))
    with pytest.raises(ValueError, match='0~1'):
        OtherDot('other', (1., 2.), (1., 2.), confidence=1.2)
    with pytest.raises(ValueError, match='有限数'):
        OtherDot('other', (float('nan'), 2.), (1., 2.))
    with pytest.raises(ValueError, match='半径'):
        OtherRegion(1., 2., 0., 'party', False)
    with pytest.raises(ValueError, match='trusted'):
        OtherRegion(1., 2., 3., 'other', 'yes')


# ---- 配置 ----

def test_self_params_accept_real_config():
    params = SelfParams.from_cfg(self_cfg())
    assert params.name_strong_score == pytest.approx(.9)
    assert params.scene_self_mask == (200, 175)
    assert params.learn_enabled is True


@pytest.mark.parametrize('key,value,match', [
    ('min_dot_confidence', 1.5, '不能大于'),
    ('cluster_px', -1., '不能小于'),
    ('name_strong_score', float('nan'), '有限数'),
    ('acquire_hits', 0, '不能小于'),
    ('acquire_hits', 1.5, '整数'),
    ('scene_self_mask', [0, 10], '宽高必须为正'),
    ('scene_self_mask', [1], '两个整数'),
    ('learn_enabled', 'true', '布尔值'),
])
def test_self_params_reject_invalid_values(key, value, match):
    cfg = self_cfg()
    cfg[key] = value
    with pytest.raises(ValueError, match=match):
        SelfParams.from_cfg(cfg)


def test_self_params_report_missing_key_with_chinese_message():
    cfg = self_cfg()
    cfg.pop('gate_max_px')
    with pytest.raises(ValueError, match='缺少配置项 perception.self_tracking.gate_max_px'):
        SelfParams.from_cfg(cfg)


def test_others_params_split_hue_wrap_and_validate():
    params = OthersParams.from_cfg(load_config()['minimap']['others'])
    assert len(params.red_hsv) == 2 and len(params.orange_hsv) == 1
    wrapped = OthersParams.from_cfg({'red_hsv': [[170, 100, 100, 10, 255, 255]],
                                     'orange_hsv': [], 'min_pixels': 4, 'max_pixels': 40,
                                     'min_side': 2, 'max_side': 8, 'min_fill': .3,
                                     'self_overlap_px': 3., 'match_px': 8.,
                                     'confirm_frames': 2, 'max_missed': 1})
    assert wrapped.red_hsv == ((170, 100, 100, 179, 255, 255), (0, 100, 100, 10, 255, 255))
    with pytest.raises(ValueError, match='不能大于 max_pixels'):
        OthersParams.from_cfg({**load_config()['minimap']['others'],
                               'min_pixels': 100, 'max_pixels': 10})
    with pytest.raises(ValueError, match='色相'):
        OthersParams.from_cfg({**load_config()['minimap']['others'],
                               'red_hsv': [[200, 1, 1, 10, 255, 255]]})


# ---- 模板与门面 ----

def test_templates_require_nametag_medal_and_meta(tmp_path):
    missing = PlayerTemplates(tmp_path / 'absent', self_cfg())
    assert not missing.ready and 'nametag' in missing.missing
    partial = PlayerTemplates(templates_dir(tmp_path, medal=False, meta=False), self_cfg())
    assert not partial.ready and {'medal', 'meta'} <= set(partial.missing)
    ready = PlayerTemplates(templates_dir(tmp_path), self_cfg())
    assert ready.ready and ready.feet_offset == (-4., -14.)
    assert ready.nametag_center_to_feet((100., 100.)) == (96., 86.)
    assert ready.nametag_center_to_medal((100., 100.)) == (100., 118.)


def test_templates_without_glyph_pixels_are_not_ready(tmp_path):
    templates = PlayerTemplates(templates_dir(tmp_path, glyph=False), self_cfg())
    assert not templates.ready and 'glyph' in templates.missing


def test_polygon_and_foreground_masks_validate_inputs(tmp_path):
    assert int(np.count_nonzero(polygon_mask([[0, 0], [10, 0], [10, 10]], 20, 20))) > 50
    for points, match in (
            ([[0, 0], [10, 0]], '三个有效顶点'),
            ([[0, 0], [10, 0], [500, 10]], '位于全身图片内'),
            ([[0, 0], [10, 10], [10, 0], [0, 10]], '不能交叉'),
            ([[0, 0], [3, 0], [3, 3]], '面积过小')):
        with pytest.raises(ValueError, match=match):
            polygon_mask(points, 20, 20)
    image = np.full((40, 60, 3), 90, np.uint8)
    image[10:30, 20:40] = (10, 200, 10)
    mask = foreground_mask(image, (20, 10, 20, 20))
    assert mask.shape == (20, 20) and mask.dtype == np.uint8
    with pytest.raises(ValueError, match='宽高必须为正'):
        foreground_mask(image, (20, 10, 0, 20))
    with pytest.raises(ValueError, match='位于游戏画面内'):
        foreground_mask(image, (50, 30, 20, 20))


def test_self_tracker_returns_unusable_until_evidence_exists(tmp_path):
    tracker = SelfTracker(templates_dir(tmp_path), self_cfg(), 1.)
    assert tracker.ready
    image = np.zeros((40, 60, 3), np.uint8)
    observation = tracker.update(image, None, TrackingContext('patrol', 1), 1., 1)
    assert observation.position == 'unusable' and observation.identity == 'unknown'
    assert observation.seen is False and observation.evidence == 'none'
    assert observation.reason in ('session_changed', 'no_strong_evidence')
    assert json.dumps(observation.brief(), ensure_ascii=False)
    tracker.reset('map_changed')
    assert tracker.update(image, None, TrackingContext('patrol', 1), 2., 2).reason == 'map_changed'
    paused = tracker.update(image, None, TrackingContext('paused', 1), 3., 3)
    assert paused.reason == 'paused' and paused.position == 'unusable'


def test_self_tracker_without_templates_reports_missing(tmp_path):
    tracker = SelfTracker(tmp_path / 'absent', self_cfg(), 1.)
    assert not tracker.ready
    observation = tracker.update(np.zeros((20, 20, 3), np.uint8), None,
                                 TrackingContext('patrol', 0), 1., 1)
    assert observation.reason == 'templates_missing'
    with pytest.raises(ValueError, match='TrackingContext'):
        tracker.update(np.zeros((20, 20, 3), np.uint8), None, 'patrol', 1., 1)


def test_other_dot_detector_without_minimap_yields_no_evidence():
    cfg = dict(load_config()['minimap']['others'])

    class Geometry:
        step = (1., 1.)

        @staticmethod
        def canvas_to_world(cx, cy):
            return (cx, cy)

    detector = OtherDotDetector(cfg, Geometry(), 40., None, overlay_diff=35.)
    assert detector.update(np.zeros((10, 10, 3), np.uint8), None, 1.) == ()
    assert detector.world_feet((3., 4.)) == (3., 44.)
    detector.reset()
    with pytest.raises(ValueError, match='缺少配置项'):
        OtherDotDetector({}, Geometry(), 0., None, overlay_diff=35.)
