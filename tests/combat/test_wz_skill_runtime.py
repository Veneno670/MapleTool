"""WZ selection persistence and geometry regressions; no live input."""
from types import SimpleNamespace
import json
import yaml

from src.common.config import load_config
from src.perception.attack import evaluate_attack
from src.combat.cast import CastController
from src.combat.sweep.skills import sweep_cast_view
from tests.combat.test_combat import Driver, perception


def test_default_thunderbolt_wz_box_is_centered_on_feet():
    cfg = load_config()
    skill = cfg['skills']['thunderbolt']
    assert skill['range'] == {'lt': [-170, -70], 'rb': [170, 70]}
    assert skill['range_source'] == 'wz' and not skill['calibrated']
    for facing in ('left', 'right'):
        assert evaluate_attack((1000, 500), [], skill, facing).box_world == (830, 430, 340, 140)
    # Bounds are relative to feet; edge touch fails, any positive overlap passes.
    for box, expected in [((1170, 450, 20, 20), False),
                          ((1169.5, 450, 20, 20), True),
                          ((900, 570, 20, 20), False),
                          ((900, 569.5, 20, 20), True),
                          ((900, 575, 20, 5), False)]:
        target = SimpleNamespace(world=(box[0], box[1]), world_bbox=box, fresh=True, track_id=1)
        assert bool(evaluate_attack((1000, 500), [target], skill).in_range) is expected
        from src.common.skills import attack_bounds, intersects
        assert intersects(box, attack_bounds(skill), 1000, 500) is expected


def test_save_reload_wz_skill_and_expanded_geometry(tmp_path):
    from src.ui.live_config import LiveConfigStore
    root = tmp_path
    (root / 'config').mkdir()
    defaults = load_config()
    defaults['character'] = {'name': 'test'}
    (root / 'config/default.yaml').write_text(yaml.safe_dump(defaults), encoding='utf-8')
    from tests.ui.fakes.templates import write_templates
    write_templates(root / 'data/templates/players/test')
    catalog = root / '.runtime/m7/skills/catalog.json'
    catalog.parent.mkdir(parents=True)
    box = {'lt': [-200, -150], 'rb': [200, 150]}
    row = dict(key='wz_2211002', skill_id=2211002, job='ice', level=30,
               range=box, mob_count=6, mp_cost=50, cooldown_ms=40000,
               cast_interval_ms=48000, cast_interval_source='wz_cooltime_1.2',
               effect_duration_ms=525, effect_source='Skill/221/skill/2211002/effect',
               cooldown_source='Skill/221/skill/2211002/level/30/cooltime',
               source_node='Skill/221/skill/2211002/level/30')
    catalog.write_text(json.dumps({'version': 1, 'skills': [row]}), encoding='utf-8')
    running = load_config(root / 'config')
    values = dict(character='test', job='ice', skill='wz_2211002', attack='A',
                  jump='ALT', speed=100, power=100, enabled=True, solve=True,
                  resume=True, delay=2.)
    LiveConfigStore(root, startup=running).save(values, {})
    cfg = load_config(root / 'config')
    skill = cfg['skills'][cfg['combat']['skill']]
    assert running['combat']['skill'] == 'thunderbolt'
    assert skill['range'] == box and skill['runtime_supported']
    assert not skill['calibrated']
    # Upper-right target is outside Thunderbolt, inside Ice Strike.
    target = SimpleNamespace(world=(185, -120), world_bbox=(180, -130, 10, 10),
                             fresh=True, track_id=1)
    assert not evaluate_attack((0, 0), [target], cfg['skills']['thunderbolt']).in_range
    assert evaluate_attack((0, 0), [target], skill).in_range == (1,)
    scene = perception([])
    scene['pose'].update(x=0, feet_y=0)
    scene['mobs'] = [dict(world=target.world, world_bbox=target.world_bbox,
                          fresh=True, track_id=1, action='stand')]
    view = sweep_cast_view(scene, cfg)
    assert view['mobs'][0]['in_range']
    caster = CastController(Driver(), cfg, wait=lambda _: False)
    assert caster.skill_name == 'wz_2211002'
    assert skill['cooldown_ms'] == 40000
    assert skill['cooldown_source'] == row['cooldown_source']
    assert skill['effect_duration_ms'] == 525
    assert caster.interval_s == 48.
    assert caster.cast(view)['ok']
    # Previously saved profiles work without resaving or live calibration.
    profile = root / 'config/characters/test.yaml'
    data = yaml.safe_load(profile.read_text(encoding='utf-8'))
    old_skill = data['skills']['wz_2211002']
    old_skill.pop('cast_interval_ms')
    old_skill['runtime_supported'] = False
    profile.write_text(yaml.safe_dump(data), encoding='utf-8')
    migrated = load_config(root / 'config')['skills']['wz_2211002']
    assert migrated['runtime_supported'] and migrated['cast_interval_ms'] == 870
    assert migrated['range'] == box


import pytest
from copy import deepcopy
from src.common.skills import (wz_runtime_skill, migrate_wz_skill, selected_skill,
                               attack_bounds, horizontal_reach)
from src.combat.targeting import coverage_at


def wz(box, count=6):
    return wz_runtime_skill(dict(skill_id=1, level=30, range=box,
                                 mob_count=count, source_node='Skill/1/skill/1/level/30'))


@pytest.mark.parametrize('raw', [
    {'lt': [-200, -150], 'rb': [200, 150]},
    {'lt': [-150, -70], 'rb': [-16, 0]},
    {'lt': [0, -50], 'rb': [140, 0]},
    {'lt': [-400, -100], 'rb': [25, 20]},
])
def test_wz_orientation_is_normalized_once_and_shared(raw):
    source = deepcopy(raw)
    skill = wz(raw)
    assert raw == source and skill['source_range'] == raw
    # Left-facing runtime coordinates reproduce the original WZ rectangle.
    assert attack_bounds(skill, 'left') == (*raw['lt'], *raw['rb'])
    normalized = deepcopy(skill)
    migrate_wz_skill(skill)
    assert skill == normalized
    for direction in ('left', 'right'):
        left, top, right, bottom = attack_bounds(skill, direction)
        target = SimpleNamespace(track_id=1, fresh=True, world=((left+right)/2, (top+bottom)/2),
                                 world_bbox=((left+right)/2, (top+bottom)/2, 1, 1))
        assert evaluate_attack((0, 0), [target], skill, direction).in_range == (1,)
        assert coverage_at([{'world_bbox':target.world_bbox}], 0, 0, skill, 0, facing=direction) == 1


def test_directional_near_gap_and_rear_overlap_are_preserved():
    skill = wz({'lt': [-200, -80], 'rb': [-50, 10]})
    assert coverage_at([{'world_bbox':(-5, -10, 10, 10)}], 0, 0, skill, 0) == 0
    assert coverage_at([{'world_bbox':(-100, -10, 10, 10)}], 0, 0, skill, 0) == 1
    assert horizontal_reach(skill) == 200
    rear = wz({'lt': [-200, -80], 'rb': [25, 10]})
    assert coverage_at([{'world_bbox':(-20, -10, 5, 10)}], 0, 0, rear, 0, facing='right') == 1


def test_short_skill_margin_does_not_erase_box():
    skill = wz({'lt': [-30, -10], 'rb': [-20, 10]})
    assert coverage_at([{'world_bbox':(24, -2, 2, 4)}], 0, 0, skill, 20, facing='right') == 1


def test_fifteen_targets_are_not_capped_at_six():
    from src.combat.feedback import HitFeedback
    from tests.combat.test_combat import mob
    cfg = load_config()
    cfg['skills']['large'] = wz({'lt': [-400, -350], 'rb': [400, 250]}, count=15)
    cfg['combat']['skill'] = 'large'
    scene = perception([mob(i, x=100+i) for i in range(20)])
    view = sweep_cast_view(scene, cfg)
    assert coverage_at(view['mobs'], 100, 100, selected_skill(cfg), 0) == 15
    result = CastController(Driver(), cfg, wait=lambda _: False).cast(view)
    assert len(result['track_ids']) == 15
    feedback = HitFeedback(cfg)
    feedback.cast(result['track_ids'], 0)
    assert len(feedback.pending[0][1]) == 15


def test_directional_coverage_does_not_combine_two_casts():
    skill = wz({'lt': [-150, -70], 'rb': [-10, 0]})
    mobs = [{'world_bbox':(x, -20, 5, 10)} for x in (-100, -80, 70, 90, 110)]
    assert coverage_at(mobs, 0, 0, skill, 0) == 3


def test_effective_coverage_keeps_directional_blind_spot():
    from tests.combat.test_combat import graph
    from src.combat.sweep.route import SweepPoint
    from src.combat.sweep.plan import effective_coverage
    from src.combat.sites import SpawnPoint
    cfg = load_config()
    cfg['combat']['skill'] = 'gap'
    cfg['skills']['gap'] = wz({'lt': [-200, -70], 'rb': [-50, 0]})
    cfg['combat']['attack_range_margin_px'] = 0
    spawns = [SpawnPoint(0, 1, 100., 100., (100., 100.))]
    assert effective_coverage(spawns, [[SweepPoint(1, 100.)]], graph(), cfg)[0] == 0


def test_unknown_selection_fails_instead_of_using_thunderbolt():
    cfg = load_config()
    cfg['combat']['skill'] = 'missing'
    with pytest.raises(ValueError, match='主攻技能配置不存在'):
        selected_skill(cfg)


@pytest.mark.parametrize('box', [None, {}, {'lt':[0,0], 'rb':[0,10]},
                               {'lt':[float('nan'),0], 'rb':[10,10]}])
def test_invalid_wz_range_rejected(box):
    with pytest.raises(ValueError, match='范围'):
        wz(box)
