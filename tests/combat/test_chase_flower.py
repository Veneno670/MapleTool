"""追怪规划、追击会话、吃花计时与状态栏读取（docs/backlog/MOB_CHASE.md §4.1–§4.5、§4.9）；离线。"""
from pathlib import Path

import cv2
import pytest

from src.combat.chase import ChaseSession, plan_chase
from src.combat.flower import FlowerSchedule, flower_settings
from src.common.config import load_config
from src.perception.buffs import BuffReader, BuffReading
from src.topology.model import Foothold, Platform

FIXTURES = Path(__file__).resolve().parents[1]/'fixtures'/'buffbar'


def platform():
    return Platform(2, [Foothold(2, 0, 0, 0, 200, 1000, 200, 0, 0)])


def mob(i, x, in_range=False, vx=0., age=1., y=200., mob_id='4230108'):
    return dict(track_id=i, mob_id=mob_id, world=(x, y), world_bbox=(x-25, y-60, 50, 60), fresh=True,
                in_range=in_range, action='move', velocity=(vx, 0.), first_seen=10.-age)


def view(mobs, x=500.):
    return {'stale': False, 'pose': {'ok': True, 'x': x, 'feet_y': 200., 'platform': 2}, 'mobs': mobs, 'age_s': .06}


BOUNDS = (160., 840.)


def test_no_chase_when_something_is_in_range():
    plan, reason = plan_chase(view([mob(1, 600., True), mob(2, 800.)]), platform(), BOUNDS, load_config(), now=10.)
    assert plan is None and reason == 'engaged'


def test_mob_seen_dying_does_not_count_as_engaged():
    # 11-04 实测：将死的怪动作被误读成受击（die1 → hit1），算回活怪；见过死亡的轨迹不再算进框
    flicker = dict(mob(1, 600., True), action='hit1')
    plan, reason = plan_chase(view([flicker, mob(2, 800.)]), platform(), BOUNDS, load_config(), now=10., dead={1})
    assert reason == 'ok' and plan.goal_x > 600


def test_picks_stand_that_covers_most_mobs_not_nearest():
    # 左边一只（近），右边两只挨着（远）：去右边一次打两只
    mobs = [mob(1, 260.), mob(2, 780.), mob(3, 830.)]
    plan, reason = plan_chase(view(mobs), platform(), BOUNDS, load_config(), now=10.)
    assert reason == 'ok' and plan.hits == 2 and plan.goal_x > 500
    assert {t.track_id for t in plan.targets} == {2, 3}


def test_goal_stays_inside_clearing_endpoints():
    plan, _ = plan_chase(view([mob(1, 990.)], x=700.), platform(), BOUNDS, load_config(), now=10.)
    assert BOUNDS[0] <= plan.goal_x <= BOUNDS[1]
    cfg = load_config()
    goals = [plan_chase(view([mob(1, 990.)], x=700.), platform(), BOUNDS, cfg, now=10.)[0].goal_x for _ in range(30)]
    assert all(BOUNDS[0] <= g <= BOUNDS[1] for g in goals) and len(set(goals)) > 10
    cfg['combat']['chase']['goal_jitter_px'] = 0
    assert plan_chase(view([mob(1, 990.)], x=700.), platform(), BOUNDS, cfg, now=10.)[0].goal_x == BOUNDS[1]


def test_far_and_out_of_reach_mobs_are_ignored():
    cfg = load_config()
    # 一轮刷新 7s × 走速 131 ≈ 919px；定点开按往返算 ≈ 459px
    assert plan_chase(view([mob(1, 950.)]), platform(), BOUNDS, cfg, now=10.)[1] == 'ok'
    assert plan_chase(view([mob(1, 940.)]), platform(), BOUNDS, cfg, now=10., round_trip=True)[1] == 'ok'
    assert plan_chase(view([mob(1, 990.)]), platform(), BOUNDS, cfg, now=10., round_trip=True)[1] == "no_target"
    assert plan_chase(view([mob(1, 850.)]), platform(), (160., 300.), cfg, now=10.)[1] == 'no_cover'
    upper = mob(1, 800., y=-100.)                     # 上层平台，站在本平台哪里都够不着
    assert plan_chase(view([upper]), platform(), BOUNDS, cfg, now=10.)[1] == 'no_cover'


def test_stand_is_close_to_mob_and_short_steps_are_skipped():
    cfg = load_config()
    plan, _ = plan_chase(view([mob(1, 800.)]), platform(), BOUNDS, cfg, now=10.)
    assert abs(plan.goal_x - (800. - 80.)) <= cfg['combat']['chase']['goal_jitter_px']
    near, reason = plan_chase(view([mob(1, 790.)], x=690.), platform(), BOUNDS, cfg, now=10.)
    assert near is None or abs(near.goal_x-690.) >= 60.             # 不走不到 60px 的小步


def test_max_distance_follows_respawn_interval():
    from src.combat.chase import max_chase_distance
    cfg = load_config()
    speed = cfg['physics']['walk_speed']
    assert max_chase_distance(cfg, False) == pytest.approx(7.*speed)
    assert max_chase_distance(cfg, True) == pytest.approx(7.*speed/2)
    cfg['combat']['chase']['max_chase_px'] = 300
    assert max_chase_distance(cfg, True) == 300


def test_mob_just_outside_range_waits_then_chases():
    cfg = load_config()
    reach = 170.                                                     # 测试配置技能：雷电术左右 170
    near = mob(1, 500.+reach+30.)
    assert plan_chase(view([near]), platform(), BOUNDS, cfg, now=10., near_ok=False) == (None, 'near')
    assert plan_chase(view([near]), platform(), BOUNDS, cfg, now=10., near_ok=True)[1] == 'ok'
    far = mob(1, 500.+reach+120.)
    assert plan_chase(view([far]), platform(), BOUNDS, cfg, now=10., near_ok=False)[1] == 'ok'
    s = ChaseSession(cfg)
    s.note('near', 0.)
    assert not s.near_allowed(.5) and s.near_allowed(1.8)
    s.note('ok', 1.9)
    assert not s.near_allowed(2.0)                                   # 追出去之后重新计


def test_incoming_mob_is_waited_for():
    cfg = load_config()
    walking_in = mob(1, 760., vx=-130.)               # 离框边约 90px，0.7s 内自己进框
    assert plan_chase(view([walking_in]), platform(), BOUNDS, cfg, now=10.) == (None, 'incoming')
    walking_away = mob(1, 760., vx=130.)
    plan, _ = plan_chase(view([walking_away]), platform(), BOUNDS, cfg, now=10.)
    assert plan is not None and plan.targets[0].x_pred > 760.


def test_incoming_mob_blocks_chasing_another_one():
    # 11-04 实测：近处一只正走进框时去追远处另一只，刚迈步就停下打近处的，接着往往反向
    cfg = load_config()
    walking_in, far = mob(1, 760., vx=-130.), mob(2, 200.)
    assert plan_chase(view([walking_in, far]), platform(), BOUNDS, cfg, now=10.) == (None, 'incoming')
    above = mob(1, 760., vx=-130., y=-100.)           # 上层平台路过的怪进不了框，不算
    assert plan_chase(view([above, far]), platform(), BOUNDS, cfg, now=10.)[1] == 'ok'


def test_prediction_is_limited_and_needs_trusted_velocity():
    cfg = load_config()
    plan, _ = plan_chase(view([mob(1, 700., vx=170.)]), platform(), BOUNDS, cfg, now=10.)
    assert plan.targets[0].x_pred - 700. <= 60.       # 位移限幅
    young, _ = plan_chase(view([mob(1, 700., vx=130., age=.1)]), platform(), BOUNDS, cfg, now=10.)
    assert young.targets[0].vx == 0.                  # 轨迹太新：当作不动
    noisy, _ = plan_chase(view([mob(1, 700., vx=400.)]), platform(), BOUNDS, cfg, now=10.)
    assert noisy.targets[0].vx == 0.


def test_session_commitment_cooldown_and_failures():
    cfg = load_config()
    s = ChaseSession(cfg)
    plan, _ = plan_chase(view([mob(1, 800.)]), platform(), BOUNDS, cfg, now=10.)
    left, _ = plan_chase(view([mob(2, 200.)]), platform(), BOUNDS, cfg, now=10.)
    s.start(plan, 500., 0.)
    assert not s.allows(left, 500., 1.) and s.allows(left, 500., 2.3)     # 方向承诺 [1.25, 1.55, 2.25]s
    s.finish(2.)
    assert not s.allows(plan, 500., 2.5) and s.allows(plan, 500., 3.8)    # 两次追击间隔 [0.75, 1.05, 1.75]s
    for k in range(3):
        s.start(plan, 500., 10.+k*5)
        s.arrived(11.+k*5)
        assert s.check_arrival(12.7+k*5)                                  # 到点宽限 [0.80, 1.05, 1.60]s
    assert 1 in s.unreachable(30.) and 1 not in s.unreachable(100.)


def test_far_target_skips_the_gap_between_chases_but_keeps_direction_commitment():
    """目标离技能框边超过 far_gap_px：不会自己走进来，不必等两次追击的间隔；反向仍受方向承诺约束。"""
    cfg = load_config()
    s = ChaseSession(cfg)
    near, _ = plan_chase(view([mob(1, 800.)]), platform(), BOUNDS, cfg, now=10.)
    far, _ = plan_chase(view([mob(2, 950.)]), platform(), BOUNDS, cfg, now=10.)
    far_left, _ = plan_chase(view([mob(3, 50.)]), platform(), BOUNDS, cfg, now=10.)
    assert near.gap_px < 150 <= far.gap_px and far_left.gap_px >= 150
    assert far.brief(500.)['gap_px'] == round(far.gap_px, 1)
    s.start(near, 500., 0.)
    s.finish(2.)
    assert not s.allows(near, 500., 2.1)        # 近处的怪：照旧等间隔
    assert s.allows(far, 500., 2.1)             # 远处的怪：马上走
    s.start(far, 500., 2.1)
    s.finish(2.2)
    assert not s.allows(far_left, 500., 2.3)    # 承诺期内不反向
    assert s.allows(far_left, 500., 4.4)


# ---- 吃花 ----

def buff(remaining):
    """按真实图标的样子造读数：灰行数随已过时间增加，读出的剩余是格子上沿。"""
    rows = min(32, max(0, int((120.-remaining)/3.75)))
    return BuffReading(True, 120.*(1-rows/32), dark_rows=rows)


def schedule(**opts):
    return FlowerSchedule(flower_settings(load_config(), {'enabled': True, **opts}), 0.)


def test_flower_departs_by_remaining_time_and_waits_for_refresh():
    f = schedule(lead_s=15, lead_jitter={'enabled': False})
    assert f.update(1., buff(60.), at_point=False, travel_s=3.) is False
    assert f.update(44., buff(17.), at_point=False, travel_s=3.) is True       # 约 17 ≤ 15+3
    assert f.events[-1]['kind'] == 'flower_depart'
    assert f.update(48., buff(13.), at_point=True, travel_s=0.) is True
    assert f.update(58., buff(119.), at_point=True, travel_s=0.) is True       # 刷新：等第 2 次确认
    assert f.update(58.5, buff(118.5), at_point=True, travel_s=0.) is False
    assert f.got == 1 and f.events[-1]['kind'] == 'flower_got'
    assert f.events[-1]['before_s'] < 15                             # 记的是刷新前的剩余


def wait_at_point(f, start, seconds, reading=None):
    t = start
    while t < start+seconds:
        result = f.update(t, reading or BuffReading(False, 0.), at_point=True, travel_s=0.)
        t += .5
    return result


def test_flower_at_start_without_buff_waits_then_gives_up_until_icon_appears():
    f = schedule(absent_wait_s=125)
    assert f.update(0., BuffReading(False, 0.), at_point=False, travel_s=2.) is True       # 先去定点等
    assert wait_at_point(f, 1., 100.) is True                                               # 等不到 125s 不放弃
    assert wait_at_point(f, 101., 30.) is False and f.state == 'inactive'
    assert f.events[-1]['reason'] == 'no_buff_at_start' and f.missed == 0
    assert f.update(200., BuffReading(False, 0.), at_point=False, travel_s=2.) is False      # 照常追怪
    f.update(300., buff(119.), at_point=False, travel_s=2.)                                 # 队友回来了
    assert f.state == 'idle' and f.events[-1]['kind'] == 'flower_active'


def test_flower_mid_run_miss_retries_then_pauses():
    f = schedule(max_wait_s=30, retry_s=20, absent_wait_s=125)
    f.update(0., buff(100.), at_point=False, travel_s=0.)                                   # 见过加成
    assert f.update(90., BuffReading(False, 0.), at_point=False, travel_s=2.) is True       # 到期没见刷新
    assert wait_at_point(f, 91., 32.) is False and f.missed == 1                            # 等 30s 记错过
    assert f.update(130., BuffReading(False, 0.), at_point=False, travel_s=2.) is False     # 重试间隔内
    assert f.update(145., BuffReading(False, 0.), at_point=False, travel_s=2.) is True
    for start in (146., 200., 260., 320., 380.):
        wait_at_point(f, start, 32.)
        if f.state == 'inactive':
            break
        f.update(start+50., BuffReading(False, 0.), at_point=False, travel_s=2.)
    assert f.state == 'inactive' and f.events[-1]['reason'] == 'no_refresh'


def test_flower_paused_probes_point_until_teammate_returns():
    # 用户 11-04：队友掉线几分钟导致暂停吃花；回来后放花时人在范围外读不到图标，只能靠定期去吃花位探
    f = schedule(probe_interval_s=150, probe_wait_s=30, absent_wait_s=125)
    f.update(0., BuffReading(False, 0.), at_point=False, travel_s=2.)
    wait_at_point(f, 1., 130.)
    assert f.state == 'inactive'
    paused = f.events[-1]['timestamp']
    assert f.update(paused+100., BuffReading(False, 0.), at_point=False, travel_s=2.) is False   # 照常追怪
    assert f.status(paused+100.)['next_probe_s'] is not None
    t = paused+151.
    assert f.update(t, BuffReading(False, 0.), at_point=False, travel_s=2.) is True               # 去吃花位探
    assert f.events[-1]['kind'] == 'flower_probe' and f.status(t)['probing']
    assert wait_at_point(f, t+2., 32.) is False and f.state == 'inactive'                         # 30s 没放：回去追怪
    assert f.events[-1]['kind'] == 'flower_probe_end' and f.missed == 0
    t2 = f.probe_at
    assert t2 == pytest.approx(t+150.)                                                             # 起点到起点 150s
    assert f.update(t2, BuffReading(False, 0.), at_point=True, travel_s=0.) is True
    f.update(t2+5., buff(119.), at_point=True, travel_s=0.)                                       # 队友回来、正好放花
    f.update(t2+5.5, buff(119.), at_point=True, travel_s=0.)
    kinds = [e['kind'] for e in f.events[-3:]]
    assert 'flower_active' in kinds and kinds[-1] == 'flower_got' and f.state == 'idle'


def test_flower_probe_gives_up_when_point_unreachable():
    f = schedule(probe_interval_s=150, probe_wait_s=30, absent_wait_s=125)
    f.update(0., BuffReading(False, 0.), at_point=False, travel_s=2.)
    wait_at_point(f, 1., 130.)
    t = f.probe_at
    f.update(t, BuffReading(False, 0.), at_point=False, travel_s=2.)
    assert f.update(t+95., BuffReading(False, 0.), at_point=False, travel_s=2.) is False and f.state == 'inactive'


def test_flower_counts_down_between_reads():
    f = schedule(lead_s=15, lead_jitter={'enabled': False})
    f.update(0., buff(40.), at_point=False, travel_s=0.)
    assert f.update(20., None, at_point=False, travel_s=0.) is False
    assert f.update(26., None, at_point=False, travel_s=0.) is True                         # 40-26=14


# ---- 状态栏读取（11-03 实机录像截图） ----

@pytest.mark.parametrize('name,remaining,tolerance', [
    ('white_73s', 73., 5.), ('yellow_13s', 13., 5.), ('refreshed_119s', 119., 5.), ('moved_20s', 20., 5.)])
def test_reader_finds_holy_symbol_and_estimates_remaining(name, remaining, tolerance):
    reader = BuffReader({'roi': [0, 0, 506, 44]})
    reading = reader.read(cv2.imread(str(FIXTURES/f'{name}.png')))
    assert reading.found and reading.remaining_s == pytest.approx(remaining, abs=tolerance)


def test_clock_is_monotonic_between_refreshes_and_syncs_on_row_change():
    from src.combat.flower import BuffClock
    clock = BuffClock(120.)
    values = []
    for k in range(0, 200):                 # 每 0.5s 读一次，加成从 100s 往下走
        t = k*.5
        values.append(clock.update(t, buff(100.-t)))
    assert all(b <= a+1e-6 for a, b in zip(values, values[1:]))
    assert values[-1] == pytest.approx(100.-99.5, abs=1.)
    assert clock.update(100., buff(119.)) > 110.                      # 刷新后重新开始


def test_reader_reports_absent_icon():
    reader = BuffReader({'roi': [0, 0, 506, 44]})
    assert not reader.read(cv2.imread(str(FIXTURES/'absent.png'))).found


def test_reader_icon_moves_between_slots():
    reader = BuffReader({'roi': [0, 0, 506, 44]})
    a = reader.read(cv2.imread(str(FIXTURES/'white_73s.png')))
    b = reader.read(cv2.imread(str(FIXTURES/'moved_20s.png')))
    assert a.x != b.x


def test_hurt_mob_beats_more_fresh_mobs():
    """11-25 打不死一击：残怪（挨过打还没死）优先，别丢下它去一次打两只新怪。"""
    mobs = [mob(1, 260.), mob(2, 780.), mob(3, 830.)]
    plan, reason = plan_chase(view(mobs), platform(), BOUNDS, load_config(), now=10., hurt=frozenset({1}))
    assert reason == 'ok' and plan.hurt == 1 and plan.goal_x < 500
    assert {t.track_id for t in plan.targets} == {1}
    assert plan.brief(500.)['hurt'] == 1


def test_flower_lead_right_skewed_around_configured_median():
    import random
    import statistics as st
    opts = flower_settings(load_config(), {'enabled': True, 'lead_s': 6.0})
    f = FlowerSchedule(opts, 0., rng=random.Random(17))
    leads = [f._sample_lead() for _ in range(300)]
    assert min(leads) >= 3.72 and max(leads) <= 13.5
    assert 5.5 <= st.median(leads) <= 6.6          # 中位数贴近用户填写的 6.0s
    assert max(leads) - 6.0 > 6.0 - min(leads)     # 明显偏右长尾


def test_flower_probe_and_miss_timings_are_randomized():
    import random
    opts = flower_settings(load_config(), {'enabled': True})
    f = FlowerSchedule(opts, 0., rng=random.Random(23))
    p_ivs = [f._sample_timing('probe_interval', 150.) for _ in range(40)]
    p_waits = [f._sample_timing('probe_wait', 30.) for _ in range(40)]
    m_waits = [f._sample_timing('max_wait', 30.) for _ in range(40)]
    retries = [f._sample_timing('retry', 20.) for _ in range(40)]
    absents = [f._sample_timing('absent_wait', 125.) for _ in range(40)]
    assert 115. <= min(p_ivs) < max(p_ivs) <= 235. and len({round(v, 1) for v in p_ivs}) > 15
    assert 20. <= min(p_waits) < max(p_waits) <= 44. and len({round(v, 1) for v in p_waits}) > 15
    assert 22. <= min(m_waits) < max(m_waits) <= 42. and len({round(v, 1) for v in m_waits}) > 15
    assert 14. <= min(retries) < max(retries) <= 36. and len({round(v, 1) for v in retries}) > 15
    assert 115. <= min(absents) < max(absents) <= 150. and len({round(v, 1) for v in absents}) > 15


def test_chase_boundary_goal_scatters_inward_without_wall_piling():
    """12-18：追怪落点贴右边界时把撒点中心内收，不死堆在最右 3.5px 细缝里，同时保证命中数不减。"""
    cfg = load_config()
    goals = [plan_chase(view([mob(1, 975.)], x=600.), platform(), BOUNDS, cfg, now=10.)[0].goal_x
             for _ in range(120)]
    assert all(BOUNDS[0] <= g <= BOUNDS[1] for g in goals)
    tight_wall = sum(1 for g in goals if g >= BOUNDS[1] - 3.5)
    assert tight_wall / len(goals) < 0.25          # 不再有 35%~68% 死堆在右墙 3.5px 细缝
    assert max(goals) - min(goals) >= 15.0         # 在可行内缩区间自然铺开



def test_chase_session_cooldown_and_near_wait_vary_within_ranges():
    cfg = load_config()
    cds = []
    nears = []
    for k in range(30):
        s = ChaseSession(cfg)
        s.finish(100.0)
        cds.append(s.cooldown_until - 100.0)
        s.note('near', float(k))
        assert s._sampler is not None
        s.near_allowed(float(k) + 0.1)
        nears.append(s._near_need[1])
    assert all(0.75 <= c <= 1.75 for c in cds) and len({round(c, 3) for c in cds}) > 10
    assert all(0.75 <= n <= 1.75 for n in nears) and len({round(n, 3) for n in nears}) > 10
