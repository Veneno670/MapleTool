"""路线缓存签名和损坏恢复；只离线构图，不发键。"""
from copy import deepcopy

import pytest

from src.combat.sweep.cache import load_or_build_route, plan_signature
from tests.combat.test_combat_sites import real_map


def test_cache_hit_preserves_plan_but_not_execution_state(tmp_path, monkeypatch):
    doc, graph, cfg = real_map()
    first = load_or_build_route(doc, graph, cfg, directory=tmp_path)
    first.laps = 12
    def forbidden(*args, **kwargs):
        raise AssertionError('缓存命中不可重新规划')
    monkeypatch.setattr('src.combat.sweep.cache.build_sweep_plan', forbidden)
    second = load_or_build_route(doc, graph, cfg, directory=tmp_path)
    assert second.cache_hit and not first.cache_hit
    assert second.main == first.main and second.tower == first.tower
    assert second.laps == 0


@pytest.mark.parametrize('section', ['sweep', 'skills', 'motion', 'physics', 'combat', 'sites', 'costs'])
def test_signature_changes_with_configuration(section):
    doc, graph, cfg = real_map()
    changed = deepcopy(cfg)
    changed[section]['cache_test'] = 1
    assert plan_signature(doc, graph, cfg, '', '') != plan_signature(doc, graph, changed, '', '')


def test_signature_covers_costs_hazards_and_map():
    doc, graph, cfg = real_map()
    sig = plan_signature(doc, graph, cfg, '', '')
    assert sig != plan_signature(doc, graph, cfg, 'learned', '')
    assert sig != plan_signature(doc, graph, cfg, '', 'occlusion')
    assert sig != plan_signature(dict(doc, map_id='other'), graph, cfg, '', '')


@pytest.mark.parametrize('content', ['{broken', '{"version": 1}', 'null'])
def test_corrupted_cache_is_rebuilt(tmp_path, content):
    doc, graph, cfg = real_map()
    first = load_or_build_route(doc, graph, cfg, directory=tmp_path)
    next(tmp_path.glob('*.json')).write_text(content, encoding='utf-8')
    second = load_or_build_route(doc, graph, cfg, directory=tmp_path)
    assert not second.cache_hit and first.main == second.main


def test_respawn_model_invalidates_plan_signature():
    doc, graph, cfg = real_map()
    changed = deepcopy(cfg)
    changed['spawn']['respawn_tau_s'] *= 2
    assert plan_signature(doc, graph, cfg) != plan_signature(doc, graph, changed)


def test_cache_applies_persisted_hazards_and_invalidates_after_new_risk(tmp_path):
    from src.combat.sweep.hazards import HazardStore
    doc, graph, cfg = real_map()
    directory = tmp_path/'sweep_plans'
    cfg['sweep']['hazard_enabled'] = True
    first = load_or_build_route(doc, graph, cfg, directory=directory)
    store = HazardStore(doc['map_id'], tmp_path/'map_hazards')
    p = first.main[0]
    store.record(p.platform_id, p.x, 'player_occlusion_recovery', 1.)
    store.save()
    second = load_or_build_route(doc, graph, cfg, directory=directory)
    assert not second.cache_hit and second.signature != first.signature
    assert second.plan.hazards
    assert second.hazard_store.clusters


@pytest.mark.parametrize('key,value', [('hazards', None), ('unreachable_groups', {}),
    ('dropped', None), ('effective_main', 'bad'), ('main_coverage_met', 'yes'),
    ('e_max_retained', -1), ('static_coverage_met', 'yes'),
    ('required_spawn_ids', None), ('excluded_spawns', {})])
def test_semantically_corrupted_metadata_rebuilds(tmp_path, key, value):
    import json
    doc, graph, cfg = real_map()
    first = load_or_build_route(doc, graph, cfg, directory=tmp_path)
    path = next(tmp_path.glob('*.json'))
    data = json.loads(path.read_text(encoding='utf-8'))
    data['plan'][key] = value
    path.write_text(json.dumps(data), encoding='utf-8')
    second = load_or_build_route(doc, graph, cfg, directory=tmp_path)
    assert not second.cache_hit and second.status()['points'] == first.status()['points']


def test_cache_limit_keeps_current_plan_and_unrelated_files(tmp_path):
    import os
    doc, graph, cfg = real_map()
    cfg['sweep']['cache_max_files'] = 2
    first = load_or_build_route(doc, graph, cfg, directory=tmp_path)
    current = next(tmp_path.glob('*.json'))
    os.utime(current, (1, 1))
    for i in range(4):
        (tmp_path/f'other-{i:012x}.json').write_text('{}', encoding='utf-8')
    unrelated = tmp_path/'notes.json'
    unrelated.write_text('keep', encoding='utf-8')
    nested = tmp_path/'nested'
    nested.mkdir()
    (nested/'other-000000000000.json').write_text('keep', encoding='utf-8')
    second = load_or_build_route(doc, graph, cfg, directory=tmp_path)
    assert second.cache_hit and second.signature == first.signature
    assert current.is_file() and unrelated.read_text(encoding='utf-8') == 'keep'
    assert len(list(tmp_path.glob('*-*.json'))) == 2
    assert (nested/'other-000000000000.json').is_file()
