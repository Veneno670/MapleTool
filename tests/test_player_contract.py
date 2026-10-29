"""06A §12 #1 契约不变量、#18 配置校验。"""

import json
import math

import pytest

from src.player.contract import OtherDot, OtherRegion, SelfObservation, TrackingContext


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


