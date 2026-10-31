"""掉台回位期间感知记录附带怪物位置（10-31：被推回 P19 时查不出是哪只怪）。"""
from types import SimpleNamespace as NS

from src.perception.engine import _mob_rows


def test_mob_rows_are_compact_and_mark_fresh_and_in_range():
    mobs = (NS(track_id=3, mob_id='0100101', world=(120.04, -397.0), action='move', last_seen=9.9),
            NS(track_id=4, mob_id='0100101', world=None, action='hit1', last_seen=9.0))
    snapshot = NS(mobs=mobs, attack=NS(in_range=(3,)), fresh_s=.5)
    assert _mob_rows(snapshot, 10.) == [[3, '0100101', 120.0, -397.0, 'move', True, True],
                                       [4, '0100101', None, None, 'hit1', False, False]]
