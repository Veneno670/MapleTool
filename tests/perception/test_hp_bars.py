"""怪物血条原型：冒险岛怀旧服 1366×768 真实无损截图。"""
from pathlib import Path

import cv2
import numpy as np

from src.perception.hp_bars import find_hp_bars

FIX = Path(__file__).resolve().parents[1] / 'fixtures' / 'hp_bars'


def read(name):
    return cv2.imdecode(np.fromfile(str(FIX / name), np.uint8), cv2.IMREAD_COLOR)


def test_two_empty_mob_bars_after_one_hit_kills():
    # 原图 (440, 330) 起裁剪；整帧坐标 (495,360) 与 (707,361)，52×10 黑框、内部全黑
    bars = find_hp_bars(read('two_empty_mob_bars.png'))
    assert [(b.x+440, b.y+330, b.w, b.h) for b in bars] == [(495, 360, 52, 10), (707, 361, 52, 10)]
    assert all(b.empty and b.border == 1. for b in bars)


def test_roi_returns_frame_coordinates():
    image = read('two_empty_mob_bars.png')
    bars = find_hp_bars(image, roi=(200, 0, 180, 120))
    assert [(b.x, b.y) for b in bars] == [(267, 31)]


def test_other_players_bar_is_not_a_mob_bar():
    # 玩家头顶红蓝条外框高 11（怪物血条恒为 10）：直接不当成怪物血条
    assert find_hp_bars(read('player_full_bar.png')) == []


def test_damage_numbers_names_and_other_bars_are_not_detected():
    assert find_hp_bars(read('no_mob_bar_scene.png')) == []


# ---- 接入：判死、保持、证据 ----
from types import SimpleNamespace

from src.perception.engine import PerceptionEngine
from src.perception.mobs import MobDetection
from src.perception.tracker import DEATH_SUSPECT_ACTION, HP_KILLED_ACTION, MobTracker


def _det(x, y, ts, action='move', w=52, h=50):
    return MobDetection('5120001', (x, y, w, h), .95, action, ts)


def test_tracker_keeps_hp_killed_mob_dead_until_hold_expires():
    tracker = MobTracker({})
    (mob,) = tracker.update([_det(100, 200, 1.)], 1.)
    tracker.mark_killed({mob.track_id}, 1., hold_s=1.5)
    # 清空血条后本体仍被认成 move：只算死亡迹象，当受击的活怪，不撤销、不新建轨迹
    (mob,) = tracker.update([_det(102, 200, 1.5)], 1.5)
    assert mob.action == DEATH_SUSPECT_ACTION and not mob.killed_by_hp
    # 怪消失满 death_vanish_s：确认为血条判死
    (mob,) = tracker.predict(2.0)
    assert mob.action == HP_KILLED_ACTION and mob.killed_by_hp
    # 之后同一位置又是活体：当作新刷出来的怪（first_seen 重置）
    (mob,) = tracker.update([_det(102, 200, 3.1)], 3.1)
    assert mob.action == 'move' and not mob.killed_by_hp and mob.first_seen == 3.1


def _engine(tracker):
    cfg = {'hp_bars': {'enabled': True, 'max_dx': 24, 'gap': [10, 48], 'core_dx': 16, 'core_gap': [10, 32],
                       'kill_hold_s': 1.5,
                       'roi_half_width': 350, 'roi_above': 260, 'roi_below': 60}}
    return SimpleNamespace(cfg=cfg, tracker=tracker, timings=None)


def test_empty_bar_kills_only_the_mob_right_below_it():
    image = read('two_empty_mob_bars.png')        # 裁剪坐标：空血条在 (55,30) 与 (267,31)
    tracker = MobTracker({})
    # 怪物框中心对齐、框顶在血条底下 20px；第三只偏开 60px
    mobs = tracker.update([_det(55, 60, 1.), _det(267, 61, 1.), _det(130, 60, 1.)], 1.)
    observation = SimpleNamespace(packet=SimpleNamespace(image=image, timestamp=1., frame_id=7),
                                  context=SimpleNamespace(mode='stationary'))
    me = SimpleNamespace(position='visual', feet_screen=(190., 110.))
    result = PerceptionEngine._apply_hp_bars(_engine(tracker), observation, me, mobs)
    by_x = {round(m.bbox[0]): m for m in result}
    assert by_x[55].action == DEATH_SUSPECT_ACTION and by_x[267].action == DEATH_SUSPECT_ACTION   # 死亡迹象，等消失确认
    assert by_x[130].action == 'move'


def test_no_player_position_means_no_full_screen_scan():
    tracker = MobTracker({})
    mobs = tracker.update([_det(55, 60, 1.)], 1.)
    observation = SimpleNamespace(packet=SimpleNamespace(image=read('two_empty_mob_bars.png'), timestamp=1., frame_id=1),
                                  context=SimpleNamespace(mode='stationary'))
    me = SimpleNamespace(position='unusable', feet_screen=None)
    assert PerceptionEngine._apply_hp_bars(_engine(tracker), observation, me, mobs) == mobs


def test_ice_glow_over_an_empty_bar_still_reads_empty():
    """10-31 长测：冰咆哮的冰蓝光效盖住空血条左端，按「非黑」算读成 0.06 → 漏判 track 295。"""
    (bar,) = find_hp_bars(read('glow_over_empty_bar.png'))
    assert bar.fill == 0. and bar.dark > .9 and bar.empty


def test_red_player_bar_is_never_empty_even_without_green():
    # 万一高度判断放过了玩家条（红色、没有绿色），黑色占比也不让它算清空
    from src.perception.hp_bars import HpBar
    assert not HpBar(0, 0, 52, 10, fill=0., border=.9, dark=.092).empty


def test_unlinked_bar_does_not_kill_offset_mob():
    image = read('two_empty_mob_bars.png')
    tracker = MobTracker({})
    # 左边怪对齐（关联判死）；右边血条下的怪横向偏 30px（超出 24，不关联）
    mobs = tracker.update([_det(55, 60, 1.), _det(297, 61, 1.)], 1.)
    observation = SimpleNamespace(packet=SimpleNamespace(image=image, timestamp=1., frame_id=7),
                                  context=SimpleNamespace(mode='stationary'))
    me = SimpleNamespace(position='visual', feet_screen=(190., 110.))
    result = PerceptionEngine._apply_hp_bars(_engine(tracker), observation, me, mobs)
    assert {round(m.bbox[0]): m.action for m in result} == {55: DEATH_SUSPECT_ACTION, 297: 'move'}


def _apply(mobs, tracker):
    observation = SimpleNamespace(packet=SimpleNamespace(image=read('two_empty_mob_bars.png'), timestamp=1., frame_id=7),
                                  context=SimpleNamespace(mode='stationary'))
    me = SimpleNamespace(position='visual', feet_screen=(190., 110.))
    result = PerceptionEngine._apply_hp_bars(_engine(tracker), observation, me, mobs)
    return {round(m.bbox[0]): m.action for m in result}


def test_widened_window_links_a_lone_offset_mob():
    """10-31 长测：尾巴/移动滞后让框中心偏 16–25px、框顶偏低到 48px，其实就是血条下的那只。"""
    tracker = MobTracker({})
    # 左边血条 (55,30)：框横向偏 21px；右边血条 (267,31)：框顶在血条底下 42px
    mobs = tracker.update([_det(76, 60, 1.), _det(267, 83, 1.)], 1.)
    assert _apply(mobs, tracker) == {76: DEATH_SUSPECT_ACTION, 267: DEATH_SUSPECT_ACTION}


def test_widened_window_does_not_guess_between_two_mobs():
    tracker = MobTracker({})
    # 两只怪都在放宽窗口里、都不在核心范围：分不清是谁死了，都不判
    mobs = tracker.update([_det(35, 60, 1.), _det(76, 60, 1.)], 1.)
    assert _apply(mobs, tracker) == {35: 'move', 76: 'move'}
    # 有一只在核心范围里：照常判它，旁边那只不动
    tracker = MobTracker({})
    mobs = tracker.update([_det(57, 60, 1.), _det(78, 60, 1.)], 1.)
    assert _apply(mobs, tracker) == {57: DEATH_SUSPECT_ACTION, 78: 'move'}
