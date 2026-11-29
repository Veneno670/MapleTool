"""06A §12 #19：引擎接入——估计位置产生投影并带攻击内缩；不可用时没有攻击几何；叠加画面各状态不报错。"""

import pytest

import src.perception.engine as engine_module
from src.player.contract import OtherRegion, SelfObservation
from tests.perception.test_perception_engine import FakeSelfTracker, engine, observation


class StateTracker(FakeSelfTracker):
    def __init__(self, obs):
        super().__init__()
        self.obs = obs

    def update(self, frame, pose, context, ts, frame_id, mob_boxes=(), keys=(), key_facing=None):
        return SelfObservation(**{**self.obs, 'ts': ts, 'frame_id': frame_id})


ESTIMATED = dict(identity='locked', seen=False, evidence='none', position='estimated',
                 feet_screen=(100., 60.), feet_world=(100., 200.), error_screen=(9., 7.),
                 others=(OtherRegion(150., 60., 20., 'other', True),), reason='occluded_estimated')
WEAK = dict(identity='locked', seen=True, evidence='weak', position='visual', feet_screen=(100., 60.),
            feet_world=(100., 200.), error_screen=(6., 6.), nametag_box=(80, 50, 45, 15),
            reason='tracked_weak')
STRONG = dict(WEAK, evidence='strong', error_screen=(3., 3.), reason='tracked_strong')
UNUSABLE = dict(identity='locked', seen=False, evidence='none', position='unusable', reason='scene_unmeasured')


@pytest.mark.parametrize('state,source,inset', [
    # 遮挡估计：出手用的缩量按实测偏差分档（停稳 6/4px），不再直接用人物识别的搜索范围误差 (9, 7)
    (ESTIMATED, 'estimated', (6., 4.)), (WEAK, 'visual', (6., 6.)), (STRONG, 'visual', None),
    (UNUSABLE, None, None)])
def test_projection_and_attack_inset_follow_the_observation(tmp_path, monkeypatch, state, source, inset):
    calls = []
    real = engine_module.evaluate_attack

    def spy(feet, *args, **kwargs):
        calls.append((feet, kwargs.get('error_screen')))
        return real(feet, *args, **kwargs)

    monkeypatch.setattr(engine_module, 'evaluate_attack', spy)
    e = engine(tmp_path, StateTracker(state))
    try:
        snap = e.process(observation(1.))
        brief = snap.brief(now=1.)
        assert brief['projection_source'] == source
        feet, error = calls[-1]
        if source is None:
            assert feet is None and brief['attack']['box_world'] is None
            assert all(m['world'] is None for m in brief['mobs'])
        else:
            assert feet == (100., 200.) and error == inset
            assert all(m['world'] is not None for m in brief['mobs'])
        image = snap.overlay(now=1.)
        assert image.shape == snap.observation.packet.image.shape
    finally:
        e.close()
