"""补环收益、拥挤和清空债务的离线判定。"""
from types import SimpleNamespace

from src.common.config import load_config


def policy(start=0., cold=False):
    from src.combat.sweep_adaptive import SweepAdaptive
    cfg = load_config()
    cfg['sweep'].update(rate_window_laps=2, tower_crowd_trigger=5, tower_max_age_s=300,
                        calibration_laps=1)
    return SweepAdaptive(cfg, {1, 2}, start, cold)


def memory(age):
    return SimpleNamespace(debt_age=lambda sid, now: age)


def test_gain_compares_expected_tower_mobs_to_recent_main_rate():
    p = policy()
    p.main_lap(20., 1)
    assert p.decide(memory(100), 20., 10., 1)['trigger']
    p = policy()
    p.main_lap(20., 20)
    assert not p.decide(memory(.1), 20., 10., 1)['trigger']


def test_crowd_and_age_override_negative_gain():
    p = policy()
    p.main_lap(10., 100)
    p.observe_crowd(5, 10.)
    assert p.decide(memory(.1), 10., 100., 1)['reason'] == 'crowd'
    p.observe_crowd(0, 10.)
    assert p.decide(memory(300), 10., 100., 1)['reason'] == 'age'


def test_calibration_lap_blocks_all_triggers():
    p = policy(cold=True)
    p.observe_crowd(9, 30.)
    assert not p.decide(memory(400), 30., 1., 0)['trigger']
    assert p.decide(memory(400), 60., 1., 1)['trigger']


def test_rate_excludes_tower_time_and_effect_waits_for_two_main_laps():
    p = policy()
    p.main_lap(10., 2)
    p.main_lap(20., 4)
    p.begin_tower(20., 4)
    p.end_tower(120., 9)
    assert p.main_lap(130., 11) is None
    event = p.main_lap(140., 13)
    assert event['kind'] == 'tower_effect'
    assert event['before_rate'] == event['after_rate'] == .2
    assert event['tower_kills'] == 5


def test_only_cast_associated_deaths_contribute_to_rate():
    from src.combat.sweep_adaptive import attributed_death
    assert attributed_death(10., 7.5)
    assert not attributed_death(10., 7.49)
    assert not attributed_death(10., None)
    assert not attributed_death(10., 11.)


def test_crowd_expires_after_one_completed_main_lap_and_can_refresh():
    p = policy()
    p.main_lap(10., 100)
    p.crowd, p.crowd_observed_at = 5, 9.
    assert p.decide(memory(.1), 10., 100., 1)['reason'] == 'crowd'
    p.main_lap(20., 200)
    decision = p.decide(memory(.1), 20., 100., 2)
    assert not decision['trigger']
    assert decision['crowd'] == 0 and decision['crowd_observed'] == 5
    p.observe_crowd(5, 20.)
    assert p.decide(memory(.1), 20., 100., 2)['reason'] == 'crowd'


def test_expired_crowd_does_not_disable_age_fallback():
    p = policy()
    p.main_lap(20., 100)
    p.crowd, p.crowd_observed_at = 8, 0.
    assert p.decide(memory(300.), 21., 100., 1)['reason'] == 'age'
