"""怪物自动射程识别、长手远程怪追击/靠步、非边缘急停与打空自纠偏单元测试。"""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

from src.bundle_parser.mob_catalog import mob_attack_profile
from src.combat.chase import plan_chase, plan_hurt_step_in
from src.combat.control.route import RouteMixin
from src.combat.sites import is_long_range_mob
from src.common.config import load_config
from src.topology.model import Foothold, Platform
from tests.combat.test_combat import mob as base_mob, perception as base_perception


def _platform(pid=13, x0=3300.0, x1=3900.0, y=200.0):
    return Platform(pid, [Foothold(pid, 0, 0, x0, y, x1, y, 0, 0)])


def _mob(tid, x, y=200.0, *, mob_id='8140500', vx=0.0, age=1.0, hp_ratio=None, action='move',
         in_range=False, w=90.0, h=80.0):
    box = (float(x) - w / 2.0, float(y) - h, w, h)
    return dict(
        base_mob(tid, x=x, in_range=in_range),
        mob_id=mob_id,
        world=(float(x), float(y)),
        bbox=box,
        world_bbox=box,
        velocity=(float(vx), 0.0),
        first_seen=10.0 - age,
        last_seen=10.0,
        action=action,
        hp_ratio=hp_ratio,
    )


def _cfg_ice():
    cfg = load_config()
    cfg['combat']['skill'] = 'wz_2211002'  # 冰咆哮 [-200, -150, 200, 150]
    cfg['skills']['wz_2211002'] = dict(
        deepcopy(cfg['skills']['thunderbolt']),
        skill_id=2211002,
        needs_facing=False,
        range={'lt': [-200.0, -150.0], 'rb': [200.0, 150.0]},
    )
    return cfg


def test_mob_attack_profile_and_long_range_classification():
    nodes = {
        '8140500': {
            'info': {'bodyAttack': 1},
            'attack1': {'info': {'type': 2, 'range': {'lt': {'x': -300, 'y': -100}, 'rb': {'x': 50, 'y': 20}}}},
        },
        '4230108': {'info': {'bodyAttack': 1}},
    }
    hound = mob_attack_profile('8140500', nodes.__getitem__)
    assert hound['ranged'] is True and hound['max_range_px'] == 300.0

    melee = mob_attack_profile('4230108', nodes.__getitem__)
    assert melee['ranged'] is False and melee['max_range_px'] == 0.0

    attacks = {'8140500': hound, '4230108': melee, '5100002': {'ranged': False, 'max_range_px': 110.0}}
    assert is_long_range_mob('8140500', 200.0, attacks) is True
    assert is_long_range_mob('4230108', 200.0, attacks) is False
    assert is_long_range_mob('5100002', 200.0, attacks) is False


def test_plan_chase_does_not_wait_for_long_range_mob_and_insets_deeply():
    """长手远程怪即使在 near_gap_px 内且朝玩家慢走，也绝不进入 near/incoming 等待，且落点把它扣进技能腹地。"""
    cfg = _cfg_ice()
    plat = _platform()
    attacks = {'8140500': {'ranged': True, 'max_range_px': 300.0}}
    # 玩家在 3600，火焰猎犬在 3370（距技能边 200px 仅差 30px < near_gap_px=60px，且正朝玩家走 vx=+40）
    p = base_perception([_mob(1, 3370.0, vx=40.0, mob_id='8140500')], x=3600.0)
    p['pose'].update(feet_y=200.0, platform=13)

    # 近战怪同样条件下会因为 incoming 跳过不追
    melee_attacks = {'8140500': {'ranged': False, 'max_range_px': 0.0}}
    plan_melee, reason_melee = plan_chase(
        p, plat, (3410.0, 3880.0), cfg, now=10.0, mob_attacks=melee_attacks,
    )
    assert plan_melee is None and reason_melee in ('incoming', 'near')

    # 长手远程怪立刻追击，且落点距离怪 <= 200 - 35 = 165px（深度覆盖）
    plan_ranged, reason_ranged = plan_chase(
        p, plat, (3410.0, 3880.0), cfg, now=10.0, mob_attacks=attacks,
    )
    assert plan_ranged is not None and reason_ranged == 'ok'
    assert abs(plan_ranged.goal_x - 3370.0) <= 200.0 - 35.0 + 1.0


def test_plan_hurt_step_in_accepts_ranged_threats_to_freeze_sniper():
    """框内有怪时，框外 50px 处的长手远程怪（射程 300px 正打人）纳入 ranged_threats 后会主动靠步一起冻住。"""
    cfg = _cfg_ice()
    plat = _platform()
    # 玩家 3600：怪 1 在 3620（框内），火焰猎犬 2 在 3350（框外 50px，在其 300px 射程内）
    p = base_perception([
        _mob(1, 3620.0, mob_id='4230108', in_range=True),
        _mob(2, 3350.0, mob_id='8140500', in_range=False),
    ], x=3600.0)
    p['pose'].update(feet_y=200.0, platform=13)

    # 不带 ranged_threats 且无残怪时，不靠步
    assert plan_hurt_step_in(
        p, plat, (3410.0, 3880.0), cfg, now=10.0,
        hurt=frozenset(), hurt_out_since={2: 8.0}, hurt_out_need={2: 0.7},
    ) is None

    # 纳入 ranged_threats 后，向左靠步把 3350 扣进框内，同时不丢 3620
    step = plan_hurt_step_in(
        p, plat, (3410.0, 3880.0), cfg, now=10.0,
        hurt=frozenset(), hurt_out_since={2: 8.0}, hurt_out_need={2: 0.7},
        ranged_threats=frozenset({2}),
    )
    assert step is not None
    assert step.goal_x < 3600.0
    assert abs(step.goal_x - 3350.0) <= 200.0 - 35.0 + 1.0


def test_whiff_step_in_nudges_toward_edge_mob_after_zero_progress_hold():
    """持续按住技能满 whiff_step_s 且 0 击杀/0 掉血/0 受击反馈时，自动朝边缘目标补迈一小步。"""
    cfg = _cfg_ice()
    plat = _platform()
    events = []
    submitted = []

    class DummySingle:
        def __init__(self):
            self.plan = SimpleNamespace(
                platform_id=13, platform_ids={13}, chase=True, chase_bounds=(3490.0, 3710.0),
                effective_chase_bounds=(3410.0, 3880.0), flower=None, flower_tolerance_px=None,
            )
            self.state = 'hold'
            self.anchor_on = True
            self.anchor_x = 3573.5
            self.chase_goal = None
            self.flower_point = None
            self.flower_stay_px = 100.0
            self.waves = SimpleNamespace(observe=lambda *a, **k: None, urgent=lambda *a, **k: False)
            self.session = SimpleNamespace(unreachable=lambda *a, **k: set(), note=lambda *a, **k: None)
            self.events = []
            self.moves = False

        def flower_waiting(self, x):
            return False

        def pushed_out(self, x):
            return False

        def update(self, *a, **k):
            return None

    host = SimpleNamespace(
        cfg=cfg,
        _single=DummySingle(),
        _flower=None,
        _flower_urgent=False,
        _mob_attacks={'8140500': {'ranged': True, 'max_range_px': 300.0}},
        _dead_tracks={},
        _hurt={},
        _hurt_out_since={},
        _hurt_out_need={},
        _hurt_skip_last_reason=None,
        _hurt_skip_log_at=-1e9,
        _hold_progress_at=10.0,
        _hold_kills=0,
        _hold_hp_drop_seen=False,
        _whiff_step_at=-1e9,
        _hurt_step_at=-1e9,
        _hurt_step_cd_s=2.8,
        _sweep_hold_until=None,
        _sweep_kind=None,
        _chase_zone=None,
        worker=None,
        _owner=None,
        _action_kind=None,
        caster=SimpleNamespace(holding=True, held_since=10.0, should_wait_min_hold=lambda now: False),
        core=SimpleNamespace(motion=SimpleNamespace(graph=SimpleNamespace(platforms={13: plat}))),
        recovery=SimpleNamespace(state='idle'),
        _record=events.append,
        _submit=lambda act, owner, now: submitted.append((act, owner, now)),
        _merged_step_watch=lambda *a, **k: None,
        _hurt_mobs=lambda *a, **k: (frozenset(), False),
        _chase_zone_view=lambda *a, **k: None,
        _spawn_contact_tick=lambda *a, **k: None,
        _patrol_on_route=lambda *a, **k: True,
        _flower_tick=lambda *a, **k: False,
        _wave_tick=lambda *a, **k: False,
    )
    edge_mob = _mob(7, 3415.0, mob_id='8140500', hp_ratio=None, action='stand', in_range=True)
    p = base_perception([edge_mob], x=3600.0)
    p['pose'].update(feet_y=200.0, platform=13, rope=None)

    res = RouteMixin._anchor_tick(host, p, now=12.5, in_range=[edge_mob])
    assert res is False
    assert len(submitted) == 1
    act, owner, _ = submitted[0]
    assert owner == 'whiff_step_in'
    assert act.kind == 'walk' and act.x == 3550.0
    assert any(e.get('kind') == 'whiff_step_in' for e in events)
