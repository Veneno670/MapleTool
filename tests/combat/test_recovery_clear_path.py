"""11-08 用户：跌落回平台途中只打路线前方的怪，身后的不打。"""
from types import SimpleNamespace

from src.combat.recovery_clear import on_path, path_direction


def edge(lo, hi, direction):
    return SimpleNamespace(takeoff=(lo, hi), direction=direction)


def test_direction_points_to_takeoff_then_follows_edge():
    e = edge(400, 420, 'left')
    assert path_direction(e, 100, 10) == 1           # 还在起跳区左边：往右走过去
    assert path_direction(e, 600, 10) == -1
    assert path_direction(e, 410, 10) == -1          # 在起跳区：按边的方向
    assert path_direction(edge(400, 420, 'up'), 410, 10) is None   # 绳子：不分前后
    assert path_direction(None, 410, 10) is None


def test_only_mobs_ahead_or_touching_are_targets():
    mobs = [{'world': (x, 0)} for x in (80, 95, 105, 200)]
    assert [m['world'][0] for m in on_path(mobs, 100, 1, 10)] == [95, 105, 200]
    assert [m['world'][0] for m in on_path(mobs, 100, -1, 10)] == [80, 95, 105]
    assert len(on_path(mobs, 100, None, 10)) == 4
