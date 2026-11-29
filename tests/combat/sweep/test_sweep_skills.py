"""方向技能离线门控回归，不调用真实按键。"""
from copy import deepcopy

from src.combat.cast import CastController
from src.combat.sweep.skills import sweep_cast_view
from src.common.config import load_config
from tests.combat.test_combat import Driver, mob, perception


def config():
    cfg = load_config()
    cfg['combat']['skill'] = 'front'
    cfg['skills']['front'] = dict(deepcopy(cfg['skills']['thunderbolt']),
        key='custom', needs_facing=True, range={'lt': [0, -70], 'rb': [100, 84]})
    return cfg


def scene():
    p = perception([mob(1, x=50), mob(2, x=150), mob(3, x=500)])
    p['pose']['x'] = 100
    return p


def test_moving_view_recomputes_selected_skill_and_rejects_rear():
    p = scene()
    view = sweep_cast_view(p, config(), direction='right')
    assert [m['track_id'] for m in view['mobs'] if m['in_range']] == [2]
    assert p['mobs'][0]['in_range']


def test_standing_view_keeps_both_sides_for_facing_controller():
    view = sweep_cast_view(scene(), config())
    assert [m['track_id'] for m in view['mobs'] if m['in_range']] == [1, 2]


def test_symmetric_skill_ignores_movement_direction():
    cfg = config(); cfg['skills']['front']['needs_facing'] = False
    cfg['skills']['front']['range']['lt'][0] = -100
    view = sweep_cast_view(scene(), cfg, direction='right')
    assert [m['track_id'] for m in view['mobs'] if m['in_range']] == [1, 2]


def test_custom_skill_cast_preserves_held_direction_and_filters_candidates():
    driver = Driver(); driver.active.add('right')
    caster = CastController(driver, config(), wait=lambda _: False, skill_name='front')
    result = caster.cast(sweep_cast_view(scene(), config(), direction='right'), direction='right')
    assert result['ok'] and result['track_ids'] == [2]
    assert driver.downs == ['custom'] and driver.active == {'right', 'custom'}


def test_stationary_cast_turns_to_rear_and_only_reports_facing_candidates():
    driver = Driver()
    caster = CastController(driver, config(), wait=lambda _: False, skill_name='front')
    result = caster.cast(sweep_cast_view(scene(), config()))
    assert result['ok'] and result['track_ids'] == [1]
    assert driver.downs == ['left', 'custom']


def test_moving_cast_rejects_rear_without_turning():
    p = scene(); p['mobs'] = p['mobs'][:1]
    driver = Driver(); driver.active.add('right')
    caster = CastController(driver, config(), wait=lambda _: False, skill_name='front')
    assert not caster.cast(p, direction='right')['ok']
    assert driver.downs == []


def test_front_only_range_mirrors_when_moving_left_and_stationary():
    cfg = config()
    cfg['skills']['front']['range']['lt'][0] = 0
    p = scene(); p['mobs'] = p['mobs'][:1]
    assert sweep_cast_view(p, cfg, 'left')['mobs'][0]['in_range']
    assert sweep_cast_view(p, cfg)['mobs'][0]['in_range']
    assert not sweep_cast_view(p, cfg, 'right')['mobs'][0]['in_range']


def test_static_bidirectional_coverage_includes_mirrored_front_box():
    from src.combat.sweep.route import SweepPoint
    from src.combat.sweep.plan import effective_coverage
    from src.combat.sites import SpawnPoint
    from tests.combat.test_combat import graph
    cfg = config()
    cfg['skills']['front']['range'] = {'lt': [0, -70], 'rb': [200, 84]}
    cfg['combat']['attack_range_margin_px'] = 0
    spawns = [SpawnPoint(0, 1, 50., 100., (50., 50.))]
    unit = [SweepPoint(1, 100.)]
    assert effective_coverage(spawns, [unit], graph(), cfg)[0] == 1.
