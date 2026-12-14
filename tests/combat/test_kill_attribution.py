"""只读击杀统计双保险单测：独立 death_conf + 框内挨打后视野内原地消失归因（不改变任何按键决策）。"""
from collections import deque
from types import SimpleNamespace

from src.combat.models import CombatStats
from src.combat.loop import CombatLoop


def _dummy_loop():
    loop = object.__new__(CombatLoop)
    loop.caster = SimpleNamespace(holding=True, last_cast_time=10.0)
    loop.stats = CombatStats(session_start=10.0)
    loop._kills = set()
    loop._hurt = {}
    loop._vanish_candidates = {}
    loop._recent_kill_spots = deque(maxlen=32)
    loop._hold_kills = 0
    loop._hold_progress_at = None
    loop._single = None
    loop._sweep_attributed_kills = 0
    loop.recorded = []
    loop._record = loop.recorded.append
    return loop


def _view(mobs, x=300.0, y=83.0):
    return {'stale': False, 'error': '', 'pose': {'ok': True, 'x': x, 'feet_y': y}, 'mobs': list(mobs)}


def test_vanish_in_range_while_holding_counts_once_after_grace():
    loop = _dummy_loop()
    mob = {'track_id': 10, 'mob_id': '7130000', 'action': 'stand', 'fresh': True,
           'in_range': True, 'world': (360.0, 83.0)}
    loop._observe_kills(_view([mob]), 10.0)
    loop._observe_kills(_view([mob]), 12.5)
    # 怪死在 4361 伤害数字与冰晶底下：先变 stale（fresh=False, in_range=False），随后从轨迹表删除
    stale_mob = dict(mob, fresh=False, in_range=False)
    loop._observe_kills(_view([stale_mob]), 13.05)
    loop.caster.holding = False
    loop._observe_kills(_view([]), 13.3)
    assert loop.stats.total_kills == 0  # 未满 1.0s 消失确认期（防爆炸闪烁重接新 ID）
    loop._observe_kills(_view([]), 13.6)
    assert loop.stats.total_kills == 1
    assert loop.recorded[-1]['killed_by_vanish'] is True and loop.recorded[-1]['track_id'] == 10


def test_flicker_reappearing_under_new_track_id_does_not_false_count():
    loop = _dummy_loop()
    mob1 = {'track_id': 10, 'mob_id': '7130000', 'action': 'stand', 'fresh': True,
            'in_range': True, 'world': (360.0, 83.0)}
    loop._observe_kills(_view([mob1]), 10.0)
    # 特效遮挡断检 0.7s 后原位出现新 track_id=11（残怪仍活着）：绝不能算击杀
    mob2 = {'track_id': 11, 'mob_id': '7130000', 'action': 'stand', 'fresh': True,
            'in_range': True, 'world': (372.0, 83.0)}
    loop._observe_kills(_view([mob2]), 11.1)
    assert loop.stats.total_kills == 0


def test_knocked_out_of_range_or_camera_scrolled_away_does_not_count():
    loop = _dummy_loop()
    mob = {'track_id': 20, 'mob_id': '7130000', 'action': 'stand', 'fresh': True,
           'in_range': True, 'world': (360.0, 83.0)}
    loop._observe_kills(_view([mob]), 10.0)
    # 被推到技能框外（仍 fresh，但 in_range=False）后走丢：不算击杀
    outside = dict(mob, in_range=False, world=(530.0, 83.0))
    loop._observe_kills(_view([outside]), 10.4)
    loop._observe_kills(_view([]), 11.6)
    assert loop.stats.total_kills == 0

    # 玩家瞬移跑远（>360px 离开原视野）导致旧怪出画面：也不算击杀
    mob3 = {'track_id': 30, 'mob_id': '7130000', 'action': 'stand', 'fresh': True,
            'in_range': True, 'world': (360.0, 83.0)}
    loop._observe_kills(_view([mob3], x=300.0), 20.0)
    loop._observe_kills(_view([], x=750.0), 21.2)
    assert loop.stats.total_kills == 0


def test_visual_die_prevents_duplicate_vanish_count():
    loop = _dummy_loop()
    mob = {'track_id': 40, 'mob_id': '7130000', 'action': 'stand', 'fresh': True,
           'in_range': True, 'world': (360.0, 83.0)}
    loop._observe_kills(_view([mob]), 10.0)
    # 即使死亡框换了新 track_id=41，同位置 1.8s 内已有视觉击杀也不重复计入
    die_mob = {'track_id': 41, 'mob_id': '7130000', 'action': 'die1', 'fresh': False,
               'in_range': False, 'world': (365.0, 83.0)}
    loop._observe_kills(_view([die_mob]), 10.5)
    assert loop.stats.total_kills == 1
    loop._observe_kills(_view([]), 11.2)
    assert loop.stats.total_kills == 1
