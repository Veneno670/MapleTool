"""攻击盲区：职业分系、选向优先、等穿过 / 退一步、单平台退步与事件；不发键、不读画面。"""
from types import SimpleNamespace

import pytest

from src.combat.blind_zone import approach_eta, blind_zone_enabled, plan_blind
from src.common.config import load_config
from src.common.jobs import character_family, job_family
from tests.combat.test_taper_skill import lucky_skill


@pytest.mark.parametrize('job,family', [
    ('飞侠', 'thief'), ('刺客', 'thief'), ('无影人', 'thief'), ('隐士', 'thief'),
    ('侠客', 'thief'), ('独行客', 'thief'), ('侠盗', 'thief'), (1400, 'thief'), (1411, 'thief'),
    ('弓箭手', 'bowman'), ('猎人', 'bowman'), ('弩弓手', 'bowman'), ('箭神', 'bowman'), (1300, 'bowman'),
    ('魔法师', 'magician'), ('巫师（冰，雷）', 'magician'), ('牧师', 'magician'), (1200, 'magician'),
    ('战士', 'warrior'), ('海盗', 'pirate'), ('新手', 'beginner'), ('不认识', None), (2100, None)])
def test_job_family(job, family):
    assert job_family(job) == family


def rogue_cfg(job='飞侠', speed=140):
    cfg = load_config()
    cfg['skills']['wz_4001344'] = lucky_skill()
    cfg['combat']['skill'] = 'wz_4001344'
    cfg['character']['job'] = job
    cfg['physics'].update(speed_percent=speed)
    from src.common.config import derive_physics
    derive_physics(cfg['physics'])
    return cfg


def test_blind_zone_only_for_thief_and_bowman_ranged_skills():
    assert blind_zone_enabled(rogue_cfg('刺客'))
    assert blind_zone_enabled(rogue_cfg('猎人'))
    # 魔法师即便用了有空档的技能也不启用；飞侠用左右对称的范围技能也不启用
    assert not blind_zone_enabled(rogue_cfg('巫师（冰，雷）'))
    thunder = load_config()
    thunder['character']['job'] = '飞侠'
    assert not blind_zone_enabled(thunder)
    # 职业名没填：按主攻技能所属职业（双飞斩 → 飞侠）
    cfg = rogue_cfg()
    cfg['character'].pop('job')
    assert character_family(cfg, cfg['skills']['wz_4001344']) == 'thief' and blind_zone_enabled(cfg)
    cfg['combat']['blind_zone'] = {'enabled': False}
    assert not blind_zone_enabled(cfg)


def mob(track, x, vx=0., y=500., age=2.):
    return dict(track_id=track, world=(x, y), world_bbox=(x-31, y-51, 62, 51), fresh=True,
                in_range=False, action='move', attack_ready=True, velocity=(vx, 0.), first_seen=10.-age)


def view(*mobs, x=1000.):
    return {'pose': {'ok': True, 'x': x, 'feet_y': 500., 'platform': 18}, 'mobs': list(mobs),
            'stale': False, 'error': '', 'age_s': 0.}


def test_approach_eta_prefers_mobs_walking_in():
    cfg, skill = rogue_cfg(), lucky_skill()
    coming = mob(1, 1200, vx=-100)
    leaving = mob(2, 1200, vx=100)
    assert approach_eta(coming, 1000, 10., cfg, skill) == pytest.approx((200-85)/100)
    assert approach_eta(leaving, 1000, 10., cfg, skill) == float('inf')
    assert approach_eta(mob(3, 1200, vx=-100, age=.1), 1000, 10., cfg, skill) == float('inf')


def test_cast_faces_the_mob_about_to_enter_the_blind_zone():
    from src.combat.cast import CastController
    from tests.combat.test_combat import Driver
    cfg = rogue_cfg()
    near_static = mob(1, 1150)                 # 右边更近，但站着不动
    incoming = mob(2, 800, vx=120)             # 左边更远，正迎面走来
    p = view(near_static, incoming)
    p['pose'].update(rope=None, grounded=True)
    for m in p['mobs']:
        m['in_range'] = True
    driver = Driver()
    caster = CastController(driver, cfg, wait=lambda _: False, clock=lambda: 10.)
    assert caster.blind_zone
    assert caster.cast(p)['track_ids'] == [2] and driver.downs[0] == 'left'
    # 同样的场景换成魔法师职业：照旧按距离，打右边近的
    cfg['character']['job'] = '巫师（冰，雷）'
    driver = Driver()
    assert CastController(driver, cfg, wait=lambda _: False, clock=lambda: 10.).cast(p)['track_ids'] == [1]


BOUNDS = (600., 1400.)


def test_mob_passing_through_is_waited_for():
    cfg = rogue_cfg()
    decision = plan_blind(view(mob(1, 1010, vx=-150)), BOUNDS, cfg, now=10.)
    # 往左走、已到身前 10px：中心走到左侧 85px 还要 (85+10)/150 ≈ 0.63s，比退步快
    assert decision['action'] == 'wait' and decision['wait_eta_s'] == pytest.approx(.63, abs=.01)
    assert decision['goal_x'] is None


def test_standing_mob_makes_us_step_away():
    cfg = rogue_cfg()
    decision = plan_blind(view(mob(1, 1020)), BOUNDS, cfg, now=10.)
    assert decision['action'] == 'step' and decision['step_kind'] == 'away'
    assert decision['goal_x'] == pytest.approx(1000-(85-20+10))
    # 背后就是平台边缘：穿过怪走到另一边
    edge = plan_blind(view(mob(1, 1020)), (990., 1400.), cfg, now=10.)
    assert edge['step_kind'] == 'through' and edge['goal_x'] == pytest.approx(1020+95)


def test_faster_character_steps_more_often():
    slow, fast = rogue_cfg(speed=50), rogue_cfg(speed=140)
    walking = view(mob(1, 1030, vx=-100))      # 往左穿过：等它走出去要 1.15s
    assert plan_blind(walking, BOUNDS, slow, now=10.)['action'] == 'wait'
    assert plan_blind(walking, BOUNDS, fast, now=10.)['action'] == 'step'


def test_no_blind_decision_when_something_is_hittable_or_off_level():
    cfg = rogue_cfg()
    assert plan_blind(view(mob(1, 1020), mob(2, 1200)), BOUNDS, cfg, now=10.) is None
    assert plan_blind(view(mob(1, 1020, y=380)), BOUNDS, cfg, now=10.) is None   # 上一层
    assert plan_blind(view(mob(1, 1020)), BOUNDS, cfg, now=10., dead={1}) is None


def single_patrol(cfg, chase=False):
    from src.combat.patrol.single import SinglePlatformPatrol
    plan = SimpleNamespace(point=SimpleNamespace(x=1000.), anchor=True, chase=chase, tolerance_px=30.,
                           chase_bounds=BOUNDS, merged_steps=(), flower_point=None, flower_tolerance_px=20.,
                           summary=lambda: {})
    patrol = SinglePlatformPatrol(plan, cfg, 0.)
    patrol.state = 'hold'
    return patrol


def test_single_platform_steps_and_does_not_snap_back():
    cfg = rogue_cfg()
    patrol = single_patrol(cfg)
    command = patrol.update(10., on_platform=True, x=1000., engaged=False, busy=False, blind_step=925.)
    assert command == ('walk', 925., 'blind_step') and patrol.blind_steps == 1
    # 退完站在站点容差外：盲区保持时间内不走回站点（追怪关时原本会立刻回去）
    assert patrol.update(10.8, on_platform=True, x=925., engaged=True, busy=False) is None
    assert patrol.state == 'hold'
    # 11-09：离站点 75px 没超过回站点触发线（80px），盲区保持结束后也原地接着打；再被撞远才走回去
    assert patrol.update(12.5, on_platform=True, x=925., engaged=False, busy=False) is None
    assert patrol.state == 'hold'
    assert patrol.update(14., on_platform=True, x=900., engaged=False, busy=False) is None
    assert patrol.state == 'recenter'


def test_blind_tick_records_episode_events():
    from src.combat.control.route import RouteMixin
    cfg = rogue_cfg()
    records = []
    host = SimpleNamespace(cfg=cfg, caster=SimpleNamespace(blind_zone=True), _record=records.append)
    patrol = single_patrol(cfg)
    stuck = mob(1, 1020)
    decision = RouteMixin._blind_tick(host, view(stuck), 10., patrol, True, {})
    assert decision['action'] == 'step'
    RouteMixin._blind_tick(host, view(stuck), 10.2, patrol, True, {})
    hit = dict(mob(1, 925+85), in_range=True)
    RouteMixin._blind_tick(host, view(hit, x=925.), 10.9, patrol, True, {})
    kinds = [(r['kind'], r.get('action'), r.get('result')) for r in records]
    assert kinds == [('blind_zone', 'step', None), ('blind_zone_end', 'step', 'in_range')]
    assert records[-1]['seconds'] == pytest.approx(.9)
    # 魔法师：不启用盲区，什么都不判
    host.caster.blind_zone = False
    assert RouteMixin._blind_tick(host, view(stuck), 20., patrol, True, {}) is None
