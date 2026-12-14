"""新进技能框的怪第一次出手前的反应延迟（11-28）：两档、每次进框抽一次、松键后重新出手不等。"""
import random
import statistics as st

from src.combat.cast import CastController, ReactionDelay
from src.common.config import load_config
from tests.combat.test_combat import Driver, mob, perception


def _scene(since, first_seen, ids=(1,)):
    mobs = []
    for i in ids:
        m = mob(i)
        m['first_seen'] = first_seen
        mobs.append(m)
    p = perception(mobs)
    p['attack'] = {'in_range_since': {i: since for i in ids}}
    return p


def _caster(now, cfg=None, seed=3):
    cfg = cfg or load_config()
    caster = CastController(Driver(), cfg, clock=lambda: now[0])
    if caster.reaction is not None:
        caster.reaction.sampler.rng = random.Random(seed)
    return caster


def test_config_enables_two_tiers():
    c = load_config()['combat']['attack_reaction']
    assert (c['enabled'] and c['sudden_ms'] == [110, 165, 310]
            and c['expected_ms'] == [40, 65, 145] and c['recast_ms'] == [95, 115, 200])


def test_sudden_mob_waits_its_sampled_delay_then_casts():
    now = [10.0]
    caster = _caster(now)
    p = _scene(since=10.0, first_seen=9.9)                     # 进框前只看到 0.1s：突然出现
    plan = caster.reaction_wait(p)
    assert plan is not None and plan['tier'] == 'sudden' and 0.11 <= plan['delay_s'] <= 0.31
    assert caster.reaction_ready_at == plan['ready_at']
    assert caster.cast(p) == {'ok': False, 'reason': 'reaction_wait'}
    assert not caster.driver.active
    now[0] = plan['ready_at'] - 0.001
    assert caster.cast(p)['reason'] == 'reaction_wait'
    now[0] = plan['ready_at']
    result = caster.cast(p)
    assert result['ok'] and result['react_tier'] == 'sudden' and result['react_delay_s'] == plan['delay_s']
    assert caster.reaction_ready_at is None or caster.holding


def test_mob_seen_long_before_entering_is_the_expected_tier():
    now = [10.0]
    caster = _caster(now)
    plan = caster.reaction_wait(_scene(since=10.0, first_seen=7.0))
    assert plan['tier'] == 'expected' and 0.03 <= plan['delay_s'] <= 0.15


def test_delay_is_drawn_once_per_entry_and_redrawn_after_leaving():
    now = [10.0]
    caster = _caster(now)
    p = _scene(since=10.0, first_seen=10.0)
    first = caster.reaction_wait(p)['ready_at']
    for _ in range(20):
        assert caster.reaction_wait(p)['ready_at'] == first          # 每拍都问，不重抽（否则偏向短的）
    caster.reaction_wait(perception([]))                              # 出框
    again = caster.reaction_wait(_scene(since=11.0, first_seen=10.0))
    assert again['ready_at'] != first


def test_earliest_ready_mob_decides_when_several_are_in_range():
    now = [10.0]
    caster = _caster(now)
    p = _scene(since=10.0, first_seen=10.0, ids=(1, 2, 3))
    plans = [caster.reaction.decisive(p)['ready_at']]
    assert caster.reaction_wait(p)['ready_at'] == min(plans + [r[0] + r[1] for r in caster.reaction._plans.values()])


def test_recast_after_release_waits_compact_recast_delay():
    now = [10.0]
    caster = _caster(now)
    p = _scene(since=10.0, first_seen=9.0)
    now[0] = 10.5
    assert caster.cast(p)['ok']
    caster.release('no_target')                                      # 误判空血松了键
    now[0] = 11.1
    p_back = _scene(since=10.0, first_seen=9.0)
    p_back['timestamp'] = 11.1
    plan = caster.reaction_wait(p_back)
    assert plan is not None and plan['tier'] == 'recast' and 0.095 <= plan['delay_s'] <= 0.200
    assert caster.cast(p_back)['reason'] == 'reaction_wait'
    now[0] = plan['ready_at']
    res = caster.cast(p_back)
    assert res['ok'] and res['react_tier'] == 'recast'


def test_holding_the_key_never_waits():
    now = [10.0]
    caster = _caster(now)
    now[0] = 11.0
    assert caster.cast(_scene(since=10.0, first_seen=10.0))['ok'] and caster.holding
    assert caster.reaction_wait(_scene(since=11.0, first_seen=11.0, ids=(1, 2))) is None


def test_without_entry_times_or_when_disabled_casts_immediately():
    now = [10.0]
    caster = _caster(now)
    assert caster.cast(perception([mob()]))['ok']                     # 没有进框时刻（旧数据）：不等
    cfg = load_config()
    cfg['combat']['attack_reaction']['enabled'] = False
    off = _caster([10.0], cfg)
    assert off.reaction is None and off.cast(_scene(since=10.0, first_seen=10.0))['ok']


def test_sampled_delays_follow_the_configured_distribution():
    r = ReactionDelay((90, 170, 350), (30, 60, 150), rng=random.Random(1))
    sudden = [r.sampler.seconds('sudden', 0) * 1000 for _ in range(4000)]
    expected = [r.sampler.seconds('expected', 0) * 1000 for _ in range(4000)]
    assert 90 <= min(sudden) and max(sudden) <= 350 and 160 <= st.median(sudden) <= 180
    assert 30 <= min(expected) and max(expected) <= 150 and 55 <= st.median(expected) <= 65


def test_sweep_loop_waits_for_reaction_before_pressing_attack(tmp_path):
    import time
    from tests.combat.test_combat_sweep import scene, frame
    loop, core = scene(tmp_path)
    loop._submit = lambda *args: None
    t = time.perf_counter()
    gate = {'ready_at': t + 1.0}
    loop.caster.reaction_wait = lambda p, now=None: gate if time.perf_counter() < gate['ready_at'] else None
    frame(core, t, [mob()])
    loop.tick(t)
    assert 'attack' not in core.driver.active                      # 反应时间没到：不按
    gate['ready_at'] = t - 1.0
    frame(core, t + .2, [mob()])
    loop.tick(t + .2)
    assert core.driver.active == {'attack'}
    loop.stop_session()
