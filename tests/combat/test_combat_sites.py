"""工作点几何离线验收；集合覆盖不作为实际命中或清空证据。"""
import json

import pytest

from src.common.config import load_config
from src.topology.cache import from_dict
from src.topology.model import LadderRope
from tests.combat.test_combat import graph, mob


def api():
    from src.combat.sites import SpawnPoint, WorkSite, load_spawns, build_sites, leash_filter
    return SpawnPoint, WorkSite, load_spawns, build_sites, leash_filter


def test_combat_view_extract_preserves_legacy_and_applies_dynamic_leash():
    from src.combat.loop import combat_view
    from types import SimpleNamespace
    _, Site, _, _, _ = api()
    fsm = SimpleNamespace(range_recovery=False, target=None)
    perception = {'mobs': [mob(1, 500, in_range=False), mob(2, 2000, in_range=False),
                            mob(3, 2000, in_range=True)]}
    cfg = load_config()
    assert [m['track_id'] for m in combat_view(perception, fsm, graph(), cfg, 1)['mobs']] == [1, 2, 3]
    site = Site(0, 1, 500, (100, 900), frozenset({0}))
    assert [m['track_id'] for m in combat_view(perception, fsm, graph(), cfg, site=site)['mobs']] == [1, 3]
    fsm.range_recovery, fsm.target = True, SimpleNamespace(track_id=2)
    assert [m['track_id'] for m in combat_view(perception, fsm, graph(), cfg, site=site)['mobs']] == [1, 2, 3]


def real_map():
    doc = json.loads(open('data/maps/103010000/map.json', encoding='utf-8').read())
    g = from_dict(json.loads(open('data/maps/103010000/topology.json', encoding='utf-8').read())['graph'])
    return doc, g, load_config()


def test_spawn_ids_follow_filtered_life_order_and_keep_world_zones():
    _, _, load, _, _ = api()
    doc = {'life': [dict(type='n', x=0), dict(type='m', fh=2, x=700, cy=200, rx0=0, rx1=1000),
                    dict(type='m', fh=1, x=50, cy=100, rx0=10, rx1=100)]}
    spawns = load(doc, graph(), load_config())
    assert [(s.id, s.platform_id, s.x, s.cy, s.zone) for s in spawns] == [
        (0, 2, 700., 200., (0., 1000.)), (1, 1, 50., 100., (10., 100.))]


def test_spawn_without_foothold_uses_surface_and_never_renumbers():
    _, _, load, _, _ = api()
    assert load({'life': [dict(type='m', x=50, cy=100, rx0=20, rx1=80)]}, graph(), load_config())[0].platform_id == 1
    with pytest.raises(ValueError, match='出生点'):
        load({'life': [dict(type='m', x=1500, cy=100)]}, graph(), load_config())


def test_real_map_fourteen_sites_cover_all_45_spawns_with_safe_anchors():
    _, _, load, build, _ = api()
    doc, g, cfg = real_map()
    spawns = load(doc, g, cfg)
    sites = build(spawns, g, cfg)
    assert [s.id for s in spawns] == list(range(45))
    assert 13 <= len(sites) <= 15
    assert set().union(*(s.hittable for s in sites)) == set(range(45))
    for s in sites:
        p = g.platforms[s.platform_id]
        assert p.x_min + 20 <= s.window[0] <= s.anchor_x <= s.window[1] <= p.x_max - 20
        for rope in g.ropes:
            y = p.surface_y_at(rope.x)
            if y is not None and abs(y-rope.y1) <= cfg['combat']['platform_tolerance_px']:
                assert abs(s.anchor_x-rope.x) >= 40
    assert sites == build(spawns, g, cfg)


def test_cross_layer_site_covers_multiple_platforms():
    _, _, load, build, _ = api()
    doc, g, cfg = real_map()
    spawns = load(doc, g, cfg)
    sites = build(spawns, g, cfg)
    assert any(len({spawns[i].platform_id for i in s.hittable}) >= 4 for s in sites)


@pytest.mark.parametrize('change', ['leash', 'skill', 'graph', 'spawns', 'rope'])
def test_site_cache_invalidates_geometry_inputs(tmp_path, change):
    Spawn, _, _, build, _ = api()
    g, cfg = graph(), load_config()
    spawns = [Spawn(0, 1, 300., 100., (0., 1000.))]
    path = tmp_path / 'sites.json'
    before = build(spawns, g, cfg, path)
    first = json.loads(path.read_text(encoding='utf-8'))['signature']
    assert build(spawns, g, cfg, path) == before
    if change == 'leash': cfg['sites']['leash_px'] = 100
    if change == 'skill': cfg['skills']['thunderbolt']['range']['rb'][0] = 150
    if change == 'graph': g.map_id = 'different'
    if change == 'spawns': spawns = [Spawn(0, 1, 400., 100., (0., 1000.))]
    if change == 'rope': g.ropes.append(LadderRope(1, 200., 100., 500., False, True))
    build(spawns, g, cfg, path)
    assert json.loads(path.read_text(encoding='utf-8'))['signature'] != first


def test_corrupt_cache_is_rebuilt_and_uncoverable_spawn_is_reported(tmp_path):
    Spawn, _, _, build, _ = api()
    path = tmp_path / 'sites.json'
    path.write_text('{invalid', encoding='utf-8')
    assert build([Spawn(0, 1, 300, 100, (0, 1000))], graph(), load_config(), path)
    with pytest.raises(ValueError, match='覆盖'):
        build([Spawn(0, 1, 5000, 100, (0, 1000))], graph(), load_config())


def test_leash_keeps_inside_range_and_rejects_1500px_chase():
    _, Site, _, _, filter_mobs = api()
    site = Site(0, 1, 500., (100., 900.), frozenset({0}))
    mobs = [mob(1, 500, in_range=False), mob(2, 950, in_range=False),
            mob(3, 2000, in_range=False), mob(4, 950, in_range=True)]
    assert [m['track_id'] for m in filter_mobs(mobs, site, graph(), load_config())] == [1, 4]
    assert mobs[2]['world'][0] == 2000


def test_leash_neighbor_must_be_hittable_from_window_using_actual_bbox():
    Spawn, _, _, build, filter_mobs = api()
    cfg = load_config(); cfg['sites']['leash_px'] = 100
    g = graph()
    sites = build([Spawn(0, 1, 500, 100, (400, 600)),
                   Spawn(1, 2, 500, 200, (400, 600))], g, cfg)
    site = next(s for s in sites if s.platform_id == 1 and 1 in s.hittable)
    x = site.anchor_x
    reachable = mob(1, x, pid=2, in_range=False)
    reachable['world_bbox'] = [x-31, 120, 62, 80]
    too_high = dict(reachable, track_id=2, world_bbox=[x-31, -100, 62, 20])
    too_far = dict(reachable, track_id=3, world=[x+1000, 200], world_bbox=[x+969, 120, 62, 80])
    unrelated = mob(4, x, pid=3, in_range=False)
    assert [m['track_id'] for m in filter_mobs([reachable, too_high, too_far, unrelated], site, g, cfg)] == [1]


def test_hittable_own_platform_does_not_bypass_leash_boundary():
    _, Site, _, _, filter_mobs = api()
    site = Site(0, 1, 500., (100., 900.), frozenset({0}), frozenset({1}))
    # 窗口内站位虽能覆盖边外框，同平台追逐仍必须按怪物脚底 x 限制。
    assert not filter_mobs([mob(1, 950, in_range=False)], site, graph(), load_config())


@pytest.mark.parametrize('bad', [dict(fresh=False), dict(action='die1'), dict(world=[float('nan'), 100])])
def test_leash_rejects_non_live_even_if_in_range(bad):
    _, Site, _, _, filter_mobs = api()
    assert not filter_mobs([dict(mob(), **bad)], Site(0, 1, 100, (20, 500), frozenset()), graph(), load_config())


def test_spawn_type_keeps_leading_zero_and_legacy_constructor():
    Spawn, _, load, _, _ = api()
    old = Spawn(0, 1, 50, 100, (0, 100))
    assert old.mob_id is None
    doc = {'life': [dict(type='n', id='0000001'),
                    dict(type='m', id='0130100', fh=1, x=50, cy=100)]}
    spawn = load(doc, graph(), load_config())[0]
    assert (spawn.id, spawn.mob_id) == (0, '0130100')


@pytest.mark.parametrize('kind', [None, '', 130100, True, 'bad', '0130100 ', '١٣'])
def test_spawn_invalid_type_remains_unknown(kind):
    _, _, load, _, _ = api()
    doc = {'life': [dict(type='m', id=kind, fh=1, x=50, cy=100)]}
    assert load(doc, graph(), load_config())[0].mob_id is None


def test_spawn_type_changes_invalidate_site_cache_without_changing_geometry(tmp_path):
    from dataclasses import replace
    Spawn, _, _, build, _ = api()
    cfg, g = load_config(), graph()
    # 使用真实load入口，首次RED验证目前根本没有保留种类。
    spawns = api()[2]({'life': [dict(type='m', id='0130100', fh=1, x=300, cy=100,
                                    rx0=0, rx1=1000)]}, g, cfg)
    assert spawns[0].mob_id == '0130100'
    path = tmp_path / 'sites.json'
    before = build(spawns, g, cfg, path)
    first = json.loads(path.read_text(encoding='utf-8'))
    after = build([replace(spawns[0], mob_id='0100101')], g, cfg, path)
    second = json.loads(path.read_text(encoding='utf-8'))
    assert first['signature'] != second['signature']
    assert second['route_version'] >= 6
    assert after == before


def test_real_map_species_candidates_do_not_resolve_same_species_shared_zones():
    from src.combat.memory import MobMemory
    _, _, load, build, _ = api()
    doc, g, cfg = real_map()
    spawns = load(doc, g, cfg)
    memory = MobMemory(spawns, build(spawns, g, cfg), g, cfg, 0)
    assert memory.spawn_candidates(50, -1900, '1210102') == frozenset({6})
    assert memory.spawn_candidates(12, -1500, '1110100') == frozenset({8})
    assert memory.spawn_candidates(12, -1500, '1120100') == frozenset({24})
    assert memory.spawn_candidates(39, -1900, '0130100') == frozenset({9, 10, 11, 26, 27, 28, 42, 43})
