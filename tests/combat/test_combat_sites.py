"""地图出生点加载离线验收；集合覆盖不作为实际命中或清空证据。"""
import json

import pytest

from src.common.config import load_config
from src.topology.cache import from_dict
from tests.combat.test_combat import graph


def api():
    from src.combat.sites import SpawnPoint, load_spawns
    return SpawnPoint, load_spawns


def real_map():
    doc = json.loads(open('data/maps/103010000/map.json', encoding='utf-8').read())
    g = from_dict(json.loads(open('data/maps/103010000/topology.json', encoding='utf-8').read())['graph'])
    return doc, g, load_config()


def test_spawn_ids_follow_filtered_life_order_and_keep_world_zones():
    _, load = api()
    doc = {'life': [dict(type='n', x=0), dict(type='m', fh=2, x=700, cy=200, rx0=0, rx1=1000),
                    dict(type='m', fh=1, x=50, cy=100, rx0=10, rx1=100)]}
    spawns = load(doc, graph(), load_config())
    assert [(s.id, s.platform_id, s.x, s.cy, s.zone) for s in spawns] == [
        (0, 2, 700., 200., (0., 1000.)), (1, 1, 50., 100., (10., 100.))]


def test_spawn_without_foothold_uses_surface_and_never_renumbers():
    _, load = api()
    assert load({'life': [dict(type='m', x=50, cy=100, rx0=20, rx1=80)]}, graph(), load_config())[0].platform_id == 1
    with pytest.raises(ValueError, match='出生点'):
        load({'life': [dict(type='m', x=1500, cy=100)]}, graph(), load_config())


def test_spawn_type_keeps_leading_zero_and_legacy_constructor():
    Spawn, load = api()
    old = Spawn(0, 1, 50, 100, (0, 100))
    assert old.mob_id is None
    doc = {'life': [dict(type='n', id='0000001'),
                    dict(type='m', id='0130100', fh=1, x=50, cy=100)]}
    spawn = load(doc, graph(), load_config())[0]
    assert (spawn.id, spawn.mob_id) == (0, '0130100')


@pytest.mark.parametrize('kind', [None, '', 130100, True, 'bad', '0130100 ', '١٣'])
def test_spawn_invalid_type_remains_unknown(kind):
    _, load = api()
    doc = {'life': [dict(type='m', id=kind, fh=1, x=50, cy=100)]}
    assert load(doc, graph(), load_config())[0].mob_id is None

