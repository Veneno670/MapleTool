"""11-09 清残怪：刷怪节拍估算与快到刷新时放宽追怪等待。"""
import pytest

from src.combat.chase import ChaseSession
from src.combat.waves import WaveClock
from src.common.config import load_config


def births(t, ids):
    return [{'track_id': i, 'first_seen': t} for i in ids]


def test_wave_detected_from_a_batch_of_new_tracks_and_period_learns():
    w = WaveClock(7.0, learn=1.0)
    assert not w.observe(births(10.0, [1]), 10.05)          # 只一条：可能是断轨迹重新起号
    assert w.observe(births(10.1, [2]), 10.2) and w.last_start == 10.0
    assert w.time_to_next(12.0) == pytest.approx(5.0)
    assert not w.observe(births(13.0, [3, 4]), 13.1)        # 离上一轮太近，不算
    assert w.observe(births(17.03, [5, 6]), 17.1)            # 实测 7.03s
    assert w.period == pytest.approx(7.03)
    assert w.observe(births(31.09, [7, 8]), 31.2)            # 中间漏看一轮也能校准
    assert w.period == pytest.approx(7.03)
    assert w.urgent(36.5, 2.0) and not w.urgent(33.0, 2.0)


def test_old_tracks_seen_late_are_not_births():
    w = WaveClock(7.0)
    assert not w.observe(births(1.0, [1, 2, 3]), 5.0)       # 第一次看到时已经出现 4 秒
    assert w.time_to_next(5.0) is None and not w.urgent(5.0, 2.0)


def test_urgent_ignores_cooldown_and_direction_commitment():
    s = ChaseSession(load_config())
    plan = type('P', (), {'goal_x': 100., 'targets': ()})()
    back = type('P', (), {'goal_x': -100., 'targets': ()})()
    s.start(plan, 0., 10.)
    s.finish(10.2)
    assert not s.allows(back, 0., 10.5)                      # 冷却 + 方向承诺
    assert s.allows(back, 0., 10.5, urgent=True)


def test_single_patrol_skips_engage_hold_for_far_target_only():
    """进框停下打完后：下一个目标够远就直接走下一段，近处的仍站满 engage_hold_s 等它自己进框。"""
    from dataclasses import replace
    from tests.combat.patrol.test_single_patrol import machine, chase_plan, step
    m = machine()
    step(m, .1, x=500.)
    step(m, 1., x=500., plan=chase_plan(700.))
    step(m, 1.5, x=650., engaged=True)
    near = replace(chase_plan(800., 650.), gap_px=40.)
    far = replace(chase_plan(800., 650.), gap_px=200.)
    assert m.update(1.8, on_platform=True, x=650., engaged=False, busy=False, chase_plan=near) is None
    assert m.update(1.9, on_platform=True, x=650., engaged=False, busy=False, chase_plan=far) == ('walk', 800., 'anchor_chase')


def test_single_patrol_skips_engage_hold_when_urgent():
    from tests.combat.patrol.test_single_patrol import machine, chase_plan, step
    m = machine()
    step(m, .1, x=500.)
    step(m, 1., x=500., plan=chase_plan(700.))                # 开始追
    step(m, 1.5, x=650., engaged=True)                         # 进框，之后要站满 engage_hold_s
    assert m.update(1.8, on_platform=True, x=650., engaged=False, busy=False, chase_plan=chase_plan(300., 650.)) is None
    cmd = m.update(1.9, on_platform=True, x=650., engaged=False, busy=False, chase_plan=chase_plan(300., 650.),
                   urgent=True)
    assert cmd == ('walk', 300., 'anchor_chase') and m.urgent_chases == 1
