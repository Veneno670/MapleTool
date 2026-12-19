"""画面朝向（src/player/tracking/facing.py）：左右两套头部样本打分、迟滞改判、与按键朝向对比。"""
import json
import logging
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from src.player.tracking.appearance import AppearanceCue
from src.player.tracking.facing import FacingEstimator
from src.player.tracking.tracker import SelfTracker
from tests.player.test_name_text_box import plate
from tests.player.test_tracking import ORIGIN, head, make_scene, render, world_pose

RIGHT = {'left': .1, 'right': .98}
LEFT = {'left': .97, 'right': .12}


class ScriptedCue:
    """按脚本返回两边得分的外貌线索。"""

    def __init__(self, scores=RIGHT):
        self.scores = scores

    def side_scores(self, gray, feet, radius):
        return dict(self.scores)


def seen(estimator, t, scores=None, *, key=None, keys=(), grounded=True, feet=(100., 100.)):
    if scores is not None:
        estimator.cue.scores = scores
    return estimator.update(None, feet, t, keys, grounded, key)


# ---- 外貌线索两边打分 ----

def test_side_scores_tell_the_facing_and_ignore_auto_samples():
    feature = head()
    cue = AppearanceCue(feature, np.full((36, 32), 255, np.uint8), (-14., -60.), 'right')
    gray = np.full((300, 400), 90, np.uint8)
    gray[140:176, 186:218] = cv2.cvtColor(feature, cv2.COLOR_BGR2GRAY)            # 脚点 (200, 200)，朝右
    scores = cue.side_scores(gray, (200., 200.))
    assert scores['right'] > .95 and scores['left'] < .7
    # 自动样本收错了边（朝左的样子进了朝右的列表）：定位不受影响，朝向判断也不能被它带偏
    cue.sides['right']['samples'].append(cv2.flip(cue.sides['right']['samples'][0], 1))
    left = np.full((300, 400), 90, np.uint8)
    left[140:176, 182:214] = cv2.cvtColor(cv2.flip(feature, 1), cv2.COLOR_BGR2GRAY)
    scores = cue.side_scores(left, (200., 200.))
    assert scores['left'] > .95 and scores['right'] < .7
    assert cue.side_scores(gray, (5., 5.)) == {'left': None, 'right': None}      # 超出画面


# ---- 迟滞 ----

def test_needs_two_votes_in_a_row_to_decide_or_change():
    f = FacingEstimator(ScriptedCue())
    assert seen(f, 0., RIGHT)['facing'] is None
    assert seen(f, .1)['facing'] == 'right'
    assert seen(f, .2, LEFT)['facing'] == 'right'         # 一票不改
    assert seen(f, .3, RIGHT)['facing'] == 'right'
    seen(f, .4, LEFT)
    assert seen(f, .5)['facing'] == 'left'
    assert f.counters['flips'] == 1 and f.counters['votes'] == 6


def test_votes_far_apart_do_not_add_up():
    f = FacingEstimator(ScriptedCue())
    seen(f, 0., RIGHT)
    seen(f, .1)
    seen(f, 1., LEFT)
    assert seen(f, 2., LEFT)['facing'] == 'right'          # 两票隔了 1 秒，重新计
    assert seen(f, 2.3)['facing'] == 'left'


@pytest.mark.parametrize('scores, kwargs, why', [
    (RIGHT, dict(feet=None), 'not_seen'),
    (RIGHT, dict(grounded=False), 'not_grounded'),
    ({'left': .5, 'right': .6}, {}, 'unclear'),
    ({'left': .8, 'right': .95}, {}, 'close'),
    ({'left': None, 'right': .99}, {}, 'edge'),
])
def test_abstains_when_it_cannot_tell(scores, kwargs, why):
    f = FacingEstimator(ScriptedCue())
    for t in (0., .1, .2):
        diag = seen(f, t, scores, **kwargs)
    assert (diag['vote'], diag['why'], diag['facing']) == (None, why, None)


def test_without_a_head_template_there_is_no_visual_facing():
    f = FacingEstimator(None)
    diag = f.update(None, (1., 1.), 0., (), True, 'left')
    assert (f.enabled, diag['facing'], diag['why'], diag['fused']) == (False, None, 'unavailable', 'left')


def test_cast_guard_is_off_by_default_and_skips_votes_when_set():
    f = FacingEstimator(ScriptedCue())
    seen(f, 0., RIGHT, keys={'attack'})
    assert seen(f, .1, keys={'attack'})['facing'] == 'right'
    g = FacingEstimator(ScriptedCue(), {'cast_guard_s': .7})
    seen(g, 0., RIGHT, keys={'attack'})
    assert seen(g, .5)['why'] == 'casting'
    seen(g, .8)
    assert seen(g, .9)['facing'] == 'right'


# ---- 与按键朝向对比 ----

def test_key_turn_is_not_a_mismatch_while_the_picture_catches_up():
    f = FacingEstimator(ScriptedCue())
    seen(f, 0., RIGHT, key='right')
    seen(f, .1, key='right')
    assert f.counters['agree'] == 1             # 第一帧还没判出画面朝向
    seen(f, .2, key='left')                     # 刚按左：采集还是朝右的画面
    seen(f, .3, key='left')
    assert f.counters['disagree'] == 0
    assert f.fused() == 'left'                  # 画面还没确认，信按键
    seen(f, .4, LEFT, key='left')
    seen(f, .5, key='left')
    assert f.facing == 'left' and f.counters['disagree'] == 0


def test_persistent_mismatch_is_logged_once_and_recovery_too(caplog):
    caplog.set_level(logging.INFO, logger='src.player.tracking.facing')
    f = FacingEstimator(ScriptedCue())
    seen(f, 0., RIGHT, key='right')
    seen(f, .1, key='left')                     # 后摇里点了左，游戏没转身
    for t in (.6, .8, 1.0, 1.2):
        seen(f, t, key='left')
    assert f.fused() == 'right'                 # 画面确认晚于按键变化：以画面为准
    assert f.counters['mismatches'] == 1 and f.counters['disagree'] >= 3
    assert [r.getMessage() for r in caplog.records if '不一致已' in r.getMessage()] == \
        ['[朝向] 画面朝向 right 与按键朝向 left 不一致已 0.6s']
    seen(f, 1.4, LEFT, key='left')
    seen(f, 1.5, key='left')
    assert any('恢复一致' in r.getMessage() for r in caplog.records)
    assert f.counters['mismatches'] == 1


def test_stats_for_the_health_log():
    f = FacingEstimator(ScriptedCue())
    seen(f, 0., RIGHT, key='right')
    seen(f, .1, key='right')
    assert f.stats() == {'enabled': True, 'facing': 'right', 'key': 'right', 'votes': 2, 'flips': 0,
                         'agree': 1, 'disagree': 0, 'mismatches': 0}


def test_default_key_facing_at_start_is_checked_right_away(caplog):
    """开工时按键朝向是默认的朝右（还没按过方向键），人物实际朝左：不当作刚转身，直接记不一致。"""
    caplog.set_level(logging.INFO, logger='src.player.tracking.facing')
    f = FacingEstimator(ScriptedCue())
    for t in (0., .1, .4, .7):
        seen(f, t, LEFT, key='right')
    assert f.counters['mismatches'] == 1 and f.fused() == 'left'


# ---- 整体：人物识别每帧输出画面朝向 ----

@pytest.fixture
def facing_stage(tmp_path):
    scene = make_scene()
    maps = tmp_path/'maps'
    (maps/'m1').mkdir(parents=True)
    cv2.imwrite(str(maps/'m1'/'scene.png'), scene)
    (maps/'m1'/'map.json').write_text(json.dumps(dict(scene=dict(file='scene.png', world_bounds=[*ORIGIN, 1600, 400]))),
                                      encoding='utf-8')
    templates = tmp_path/'tpl'
    templates.mkdir()
    feature = head()
    (templates/'nametag.png').write_bytes(cv2.imencode('.png', plate())[1].tobytes())
    (templates/'feature.png').write_bytes(cv2.imencode('.png', feature)[1].tobytes())
    (templates/'feature_mask.png').write_bytes(cv2.imencode('.png', np.full((36, 32), 255, np.uint8))[1].tobytes())
    # 全身图里脚点 = body_offset + feet_offset = (50, 100)；特征框左上角 (34, 30) → 相对脚点 (-16, -70)，左右镜像位置相同
    (templates/'meta.json').write_text(json.dumps(dict(
        feet_offset=[0, -12], client_size=[1366, 768], body_offset=[50, 112],
        feature=dict(box=[34, 30, 32, 36], facing='right'))), encoding='utf-8')
    clock = [0.]
    tracker = SelfTracker(templates, {}, 1., [], map_id='m1', maps_root=maps, clock=lambda: clock[0])
    assert tracker.ready and tracker.facing.enabled, tracker.missing

    def step(now, facing, key=None, world_x=280, offset=(600, 200)):
        feet_world = (world_x, 500+ORIGIN[1])
        frame = render(scene, offset)
        fx, fy = int(feet_world[0]-ORIGIN[0]-offset[0]), int(feet_world[1]-ORIGIN[1]-offset[1])
        x, y = int(fx-tracker.name_to_feet[0]), int(fy-tracker.name_to_feet[1])
        frame[y:y+20, x:x+72] = plate()
        frame[fy-70:fy-34, fx-16:fx+16] = feature if facing == 'right' else cv2.flip(feature, 1)
        clock[0] = now
        return tracker.update(frame, world_pose(now, world_x, feet_world[1]), SimpleNamespace(session=1),
                              now, int(now*100), key_facing=key)
    yield tracker, step
    tracker.close()


def test_tracker_reports_the_facing_it_sees(facing_stage):
    tracker, step = facing_stage
    first = step(1., 'right', 'right')
    assert first.seen and first.facing is None and first.diag['facing']['vote'] == 'right'
    assert step(1.25, 'right', 'right').facing == 'right'
    assert step(1.5, 'left', 'right').facing == 'right'           # 一帧不改判
    obs = step(1.75, 'left', 'right')
    assert obs.facing == 'left' and obs.brief()['facing'] == 'left'
    assert obs.diag['facing']['confirmed_at'] == 1.75
    assert tracker.facing.stats()['flips'] == 1


def test_tracker_keeps_visual_facing_enabled_even_when_skill_does_not_need_facing(tmp_path):
    """12-18：非单向技能（如冰咆哮 needs_facing=False）也要保持画面朝向检测开启，以便核对反向瞬移等动作后的真实朝向。"""
    templates = tmp_path / 'tpl'
    templates.mkdir()
    feature = head()
    (templates / 'nametag.png').write_bytes(cv2.imencode('.png', plate())[1].tobytes())
    (templates / 'feature.png').write_bytes(cv2.imencode('.png', feature)[1].tobytes())
    (templates / 'feature_mask.png').write_bytes(cv2.imencode('.png', np.full((36, 32), 255, np.uint8))[1].tobytes())
    (templates / 'meta.json').write_text(json.dumps(dict(
        feet_offset=[0, -12], client_size=[1366, 768], body_offset=[50, 112],
        feature=dict(box=[34, 30, 32, 36], facing='right'))), encoding='utf-8')
    tracker = SelfTracker(templates, {'needs_facing': False, 'facing': {'enabled': True}}, 1., [])
    assert tracker.ready and tracker.facing.enabled
    tracker.close()
    disabled = SelfTracker(templates, {'needs_facing': False, 'facing': {'enabled': False}}, 1., [])
    assert disabled.ready and not disabled.facing.enabled
    disabled.close()
