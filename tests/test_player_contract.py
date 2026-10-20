"""06A §12 #1 契约不变量、#18 配置校验。"""

import json
import math

import pytest

from src.common.config import load_config
from src.player.contract import OtherDot, OtherRegion, SelfObservation, TrackingContext
from src.player.others import OthersParams
from src.player.tracker import SelfTrackingParams


def obs(**over):
    base = dict(ts=1., frame_id=1, identity='locked', seen=True, evidence='strong', position='visual',
                feet_screen=(10., 20.), feet_world=(100., 200.), error_screen=(3., 3.),
                nametag_box=(0, 0, 45, 15))
    base.update(over)
    return SelfObservation(**base)


def test_valid_observations_and_brief_is_json():
    o = obs(others=(OtherRegion(5., 6., 10., 'other', True),), diag={'x': 1})
    data = json.loads(json.dumps(o.brief()))
    assert data['position'] == 'visual' and data['others'][0]['trusted'] is True
    assert set(data) >= {'identity', 'seen', 'evidence', 'position', 'feet_screen', 'feet_world',
                         'error_screen', 'nametag_box', 'body_box', 'last_seen_ts', 'last_strong_ts', 'reason'}
    est = obs(seen=False, evidence='none', position='estimated', nametag_box=None)
    assert est.usable
    lost = SelfObservation(ts=1., frame_id=1, identity='lost', seen=False, evidence='none', position='unusable')
    assert json.loads(json.dumps(lost.brief()))['feet_screen'] is None


@pytest.mark.parametrize('over', [
    # 1：不可用 ⇔ 三者全空
    dict(position='unusable'),
    dict(position='unusable', feet_screen=None, feet_world=None),
    # 2：可用时必须有限、误差非负
    dict(feet_screen=(math.nan, 1.)),
    dict(error_screen=(-1., 2.)),
    dict(feet_world=None),
    # 3：visual ⇒ seen
    dict(seen=False, evidence='none', nametag_box=None),
    # 4：seen ⇒ locked/ambiguous 且有证据；未 seen ⇔ none
    dict(identity='acquiring', position='unusable', feet_screen=None, feet_world=None, error_screen=None),
    dict(evidence='none'),
    dict(seen=False, evidence='weak', position='estimated', nametag_box=None),
    # 5：身份未建立 ⇒ 不可用
    dict(identity='lost', seen=False, evidence='none', position='estimated', nametag_box=None),
    # 6：框只在 seen 时
    dict(seen=False, evidence='none', position='estimated'),
    # 非法枚举
    dict(identity='found'), dict(position='continuity'),
])
def test_invariants_reject_inconsistent_states(over):
    with pytest.raises(ValueError):
        obs(**over)


def test_tracking_context_and_dots_validate():
    assert TrackingContext('stationary', 3, (1, 10., 8.)).brief()['anchor'] == [1, 10., 8.]
    for bad in (lambda: TrackingContext('hold', 1), lambda: TrackingContext('patrol', 1, (1, 2., 3.)),
                lambda: TrackingContext('stationary', 1.5), lambda: TrackingContext('stationary', 1, (1, math.nan, 3.))):
        with pytest.raises(ValueError):
            bad()
    with pytest.raises(ValueError):
        OtherDot('enemy', (0, 0), (0, 0), 1., True, False)
    with pytest.raises(ValueError):
        OtherDot('other', (0, 0), (math.inf, 0), 1., True, False)
    with pytest.raises(ValueError):
        OtherRegion(0., 0., 0., 'other', True)


def _cfg():
    return dict(load_config()['perception']['self_tracking'])


@pytest.mark.parametrize('key,value', [
    ('gate_min_px', -1), ('cluster_px', math.nan), ('name_strong_score', 1.5), ('acquire_hits', 2.5),
    ('learn_enabled', 'yes'), ('scene_self_mask', [200]), ('max_error_px', 0), ('coarse_scale', 0.),
    ('gate_max_px', 10),          # 区间颠倒：上限小于 gate_min_px
    ('name_part_score', .95),     # 分段门槛高于强门槛
])
def test_self_tracking_config_rejects_invalid_values(key, value):
    cfg = _cfg()
    cfg[key] = value
    with pytest.raises(ValueError, match=key.split('_')[0]):
        SelfTrackingParams.from_cfg(cfg)


def test_self_tracking_config_requires_every_key():
    cfg = _cfg()
    del cfg['acquire_window_s']
    with pytest.raises(ValueError, match='缺少配置项 perception.self_tracking.acquire_window_s'):
        SelfTrackingParams.from_cfg(cfg)
    SelfTrackingParams.from_cfg(_cfg())


@pytest.mark.parametrize('key,value', [
    ('min_pixels', 40), ('max_side', 1), ('red_hsv', [[0, 300, 0, 10, 255, 255]]), ('red_hsv', []),
    ('orange_hsv', [[9, 200, 140, 22, 100, 255]]), ('match_px', 0), ('min_fill', 2)])
def test_others_config_rejects_invalid_values(key, value):
    cfg = dict(load_config()['minimap']['others'])
    cfg[key] = value
    with pytest.raises(ValueError):
        OthersParams.from_cfg(cfg)
    with pytest.raises(ValueError, match='缺少'):
        OthersParams.from_cfg({k: v for k, v in load_config()['minimap']['others'].items() if k != 'max_missed'})
