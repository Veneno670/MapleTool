"""长平台蛇形扫荡与走着遇怪停步出手；离线回放不控制游戏。"""
import time
from types import SimpleNamespace

import pytest

from src.combat.loop import CombatLoop
from tests.combat.test_combat import mob, perception
from tests.combat.test_combat_integration import TestCore, sweep_cfg


def test_real_map_sweep_route_snakes_the_two_densest_long_platforms():
    from src.combat.sites import load_spawns
    from src.combat.sweep.route import build_sweep_route
    from tests.combat.test_combat_sites import real_map
    doc, g, cfg = real_map()
    route = build_sweep_route(load_spawns(doc, g, sweep_cfg(cfg)), g, cfg)
    assert {p.platform_id for p in route.points} == {50, 39}
    assert [p.platform_id for p in route.points].count(50) == 2
    # 每条平台一次完整横扫，两端都在该平台出生坐标范围附近。
    p50 = sorted(p.x for p in route.points if p.platform_id == 50)
    p39 = sorted(p.x for p in route.points if p.platform_id == 39)
    assert p50[0] < -2500 and p50[1] > -200 and p39[0] < -2500 and p39[1] > -1000
    assert route.static_spawns == 24
    # 端点现在由平台边界和技能范围决定，换台成本包含端点到导航位置的步行。
    assert route.transition_s == pytest.approx(18.924)


def scene(tmp_path, mobs=()):
    core = TestCore(tmp_path)
    sweep_cfg(core.cfg)
    core.map_doc = {'life': [dict(type='m', x=x, cy=100, fh=1, rx0=0, rx1=1000) for x in (100, 900)] +
                            [dict(type='m', x=x, cy=200, fh=2, rx0=0, rx1=1000) for x in (100, 900)]}
    core.snapshot = perception(mobs, 1, 100, time.perf_counter())
    core.snapshot['pose']['grounded'] = True
    # 可信小地图定位（M3）：脱困的 nav_pose 只看它（06B §4）
    minimap = SimpleNamespace(ok=True, ambiguous=False, offset_from_hold=False, confidence=1.)
    core.motion.get_pose = lambda: SimpleNamespace(ok=True, t=time.perf_counter(), x=100., raw_x=100., raw_y=100.,
                                                   feet_y=100., platform_id=1, rope_id=None, minimap=minimap)
    l = CombatLoop(core, core.map_doc)
    l._grounded = lambda: core.snapshot['pose'].get('grounded') is True
    l.caster.ground_guard = l._grounded
    l.caster.clock = lambda: l._status_now  # 合成时间驱动真实冷却门控
    l.start_session(True, strategy='sweep')
    l.dispatched = []

    def submit(action, owner, now):
        l.dispatched.append((action, owner))
        l.worker = SimpleNamespace(is_alive=lambda: True)
        l._owner, l._action_kind = owner, action.kind
        l._action_started, l._action_timeout = now, action.timeout_s
        l._action_platform, l._action_x = action.platform_id, action.x
        l._cancel_reason = ''
    l._submit = submit
    return l, core


def frame(core, t, mobs=(), pid=1, x=100., grounded=True):
    core.snapshot = perception(mobs, pid, x, t)
    core.snapshot['pose']['grounded'] = grounded


def finish(l, ok=True, reason=''):
    l.worker = SimpleNamespace(is_alive=lambda: False)
    l._result = {'ok': ok, 'reason': reason}


def test_sweep_strategy_is_explicit_and_status_reports_route(tmp_path):
    l, c = scene(tmp_path)
    try:
        s = l.status()
        assert s['strategy'] == 'sweep' and s['sweep']['points'] and s['sweep']['laps'] == 0
        assert l.memory is None
    finally:
        l.stop_session()


def test_in_range_mob_during_walk_is_cast_at_once_and_walk_stops(tmp_path):
    """11-08 按手动习惯：走着遇怪立刻按住技能键并停步，打完这框怪才派下一段，期间只按一次技能键。
    （cast_while_walking 模式；11-09 起默认关，默认是先松方向键再出手）"""
    l, c = scene(tmp_path)
    c.cfg['combat']['cast_while_walking'] = True
    try:
        t = time.perf_counter()
        frame(c, t)
        l.tick(t)
        action, owner = l.dispatched[-1]
        assert owner == 'sweep' and action.kind == 'walk'
        c.driver.active.add('right')                      # 行走线程按着方向键
        frame(c, t+.3, [mob(10, x=120)])
        l.tick(t+.3)
        assert l._action_cancel.is_set() and l._cancel_reason == 'sweep_attack'
        assert 'attack' in c.driver.active and l.status()['sweep']['walking_casts'] == 1
        finish(l, False, '急停')
        c.driver.active.discard('right')
        dispatched = len(l.dispatched)
        for i in range(4):
            now = t+.4+i*.1
            frame(c, now, [mob(10, x=120)])
            l.tick(now)
        assert len(l.dispatched) == dispatched, '技能按着、框里还有怪时不起步'
        assert c.driver.downs.count('attack') == 1 and l.fsm.stats.total_casts == 1
    finally:
        l.stop_session()


def test_walking_cast_respects_real_cooldown(tmp_path):
    l, c = scene(tmp_path)
    c.cfg['combat']['attack_mode'] = 'tap'
    c.cfg['combat']['cast_while_walking'] = True
    try:
        t = time.perf_counter()
        frame(c, t); l.tick(t)
        c.driver.active.add('right')
        frame(c, t+1., [mob(1, x=120)]); l.tick(t+1.)
        finish(l, False, '急停')            # 走着出手后停步，之后站着按冷却点按
        c.driver.active.discard('right')
        frame(c, t+1.5, [mob(1, x=120)]); l.tick(t+1.5)
        assert c.driver.downs.count('attack') == 1
        frame(c, t+1.9, [mob(1, x=120)]); l.tick(t+1.9)
        assert c.driver.downs.count('attack') == 2
    finally:
        l.stop_session()


@pytest.mark.parametrize('patch', ['vertical', 'rope', 'navigate'])
def test_no_cast_during_vertical_input_rope_or_m3_navigation(tmp_path, patch):
    l, c = scene(tmp_path)
    try:
        t = time.perf_counter()
        frame(c, t); l.tick(t)
        if patch == 'navigate':
            l._action_kind = 'navigate'
        frame(c, t+1., [mob(1, x=120)])
        if patch == 'vertical':
            c.driver.active.add('jump')
        if patch == 'rope':
            c.snapshot['pose']['rope'] = 3
        l.tick(t+1.)
        assert 'attack' not in c.driver.downs and not l._action_cancel.is_set()
    finally:
        l.stop_session()


def test_slope_walk_stops_then_casts_after_landing_and_resumes(tmp_path):
    l, c = scene(tmp_path)
    try:
        t = time.perf_counter()
        frame(c, t); l.tick(t)
        frame(c, t+1., [mob(1, x=120)], grounded=False)
        l.tick(t+1.)
        assert l._action_cancel.is_set() and l._cancel_reason == 'sweep_stop_cast'
        finish(l, False, 'cancelled')
        frame(c, t+1.2, [mob(1, x=120)], grounded=False)
        l.tick(t+1.2)
        assert l.worker is None and 'attack' not in c.driver.downs  # 停下等待落地，不立即移动
        frame(c, t+1.6, [mob(1, x=120)], grounded=True)
        l.tick(t+1.6)
        assert c.driver.downs.count('attack') == 1 and l.status()['sweep']['stop_casts'] == 1
        frame(c, t+1.8, [mob(1, x=120)], grounded=True)
        l.tick(t+1.8)
        assert l.dispatched[-1][1] == 'sweep'  # 冷却中恢复扫荡
    finally:
        l.stop_session()


def test_stop_wait_is_bounded_when_landing_never_confirms(tmp_path):
    l, c = scene(tmp_path)
    try:
        t = time.perf_counter()
        frame(c, t); l.tick(t)
        frame(c, t+1., [mob(1, x=120)], grounded=False); l.tick(t+1.)
        finish(l, False, 'cancelled')
        n = len(l.dispatched)
        frame(c, t+2., [mob(1, x=120)], grounded=False); l.tick(t+2.)
        assert len(l.dispatched) == n
        frame(c, t+3.1, [mob(1, x=120)], grounded=False); l.tick(t+3.1)
        assert len(l.dispatched) == n+1 and 'attack' not in c.driver.downs
    finally:
        l.stop_session()


def test_out_of_range_mobs_never_redirect_the_sweep(tmp_path):
    l, c = scene(tmp_path)
    try:
        t = time.perf_counter()
        frame(c, t); l.tick(t)
        first = l.dispatched[-1][0]
        finish(l, False, 'cancelled')
        frame(c, t+1., [mob(1, x=600, in_range=False), mob(2, x=50, pid=2, in_range=False)])
        l.tick(t+1.)
        action = l.dispatched[-1][0]
        assert (action.platform_id, action.x) == (first.platform_id, first.x)
    finally:
        l.stop_session()


def test_arrival_advances_waypoint_and_counts_laps(tmp_path):
    l, c = scene(tmp_path)
    try:
        t = time.perf_counter()
        points = l.sweep.points
        n = len(points)
        for k in range(n+1):
            p = l.sweep.points[l.sweep.index]
            frame(c, t+k, pid=p.platform_id, x=p.x)
            l.worker = None
            l.tick(t+k)
        assert l.status()['sweep']['laps'] >= 1
    finally:
        l.stop_session()


def test_navigation_failures_report_clue_instead_of_stopping(tmp_path):
    """导航连续失败改为提交 navigation_failed 线索；是否停止由统一脱困决定（06B §9.4）。"""
    l, c = scene(tmp_path)
    clues = []
    l.recovery.report = lambda clue: clues.append(clue)
    try:
        t = time.perf_counter()
        target = next(p for p in l.sweep.points if p.platform_id == 2)
        l.sweep.index = l.sweep.points.index(target)
        for k in range(3):
            frame(c, t+k, pid=1, x=50.)
            l.worker = None
            l.tick(t+k)
            assert l.dispatched[-1][0].kind == 'navigate'
            finish(l, False, 'nav failed')
            l.tick(t+k+0.1)
        assert l.running and not l.stop_reason
        assert [clue.kind for clue in clues] == ['navigation_failed']
        assert clues[0].detail['failures'] == 3
    finally:
        l.stop_session()


def test_long_takeoff_walk_is_split_into_castable_prewalk(tmp_path):
    l, c = scene(tmp_path)
    try:
        t = time.perf_counter()
        target = next(p for p in l.sweep.points if p.platform_id == 2)
        l.sweep.index = l.sweep.points.index(target)
        frame(c, t, pid=1, x=900.)  # 测试图起跳区间0..100，远于200px
        l.worker = None
        l.tick(t)
        action, owner = l.dispatched[-1]
        assert owner == 'sweep' and action.kind == 'walk' and action.platform_id == 1
        assert 100. <= action.x <= 170.
    finally:
        l.stop_session()


def ext_cfg(cfg):
    sweep_cfg(cfg)
    cfg['sweep'].update(spur_max_s_per_spawn=4., tower_every_laps=2, point_span_px=160., tower_max_s_per_spawn=15.,
                        edge_overhead_s={'jump': 3., 'climb_up': 3., 'climb_down': 3., 'down_jump': 1.,
                                         'walk_off': 1., 'default': 2.})
    return cfg


def test_real_map_main_ring_takes_cheap_spur_and_tower_covers_the_rest():
    from src.combat.sites import load_spawns
    from src.combat.sweep.route import build_sweep_route
    from tests.combat.test_combat_sites import real_map
    doc, g, cfg = real_map()
    route = build_sweep_route(load_spawns(doc, g, ext_cfg(cfg)), g, cfg)
    main = {p.platform_id for p in route.main}
    assert {50, 39, 25} <= main
    tower = {p.platform_id for p in route.tower}
    assert tower and not tower & main
    # P4只有1个出生点且需爬绳往返，单位出生点额外路程超过塔楼上限而剔除。
    assert main | tower == {50, 39, 25, 12, 22, 16, 20, 15, 38, 13, 23}
    assert route.static_spawns >= 27 and route.total_static_spawns == 44


def route_of(cfg, main, tower):
    from src.combat.sweep.route import SweepRoute, SweepPoint
    from tests.combat.test_combat import graph
    return SweepRoute([SweepPoint(*p) for p in main], graph(), cfg, 0., 0,
                      tower=[SweepPoint(*p) for p in tower])


def walk_to_each(route, n):
    seen = []
    for _ in range(n):
        p = route.current
        seen.append((route.phase, p.platform_id, p.x))
        route.next_action({'platform': p.platform_id, 'x': p.x})
    return seen


def test_tower_runs_every_n_main_laps_then_main_resumes():
    from src.common.config import load_config
    r = route_of(ext_cfg(load_config()), [(1, 100.), (1, 900.)], [(2, 500.)])
    seen = walk_to_each(r, 9)
    phases = [s[0] for s in seen]
    # 第2圈完成后插一次塔楼，再回到主环；第4圈后再插一次。
    assert phases == ['main', 'main', 'main', 'main', 'tower', 'main', 'main', 'main', 'main']
    assert r.laps == 4 and r.tower_runs == 1


def test_tower_disabled_when_interval_zero():
    from src.common.config import load_config
    cfg = ext_cfg(load_config()); cfg['sweep']['tower_every_laps'] = 0
    r = route_of(cfg, [(1, 100.), (1, 900.)], [(2, 500.)])
    assert {s[0] for s in walk_to_each(r, 8)} == {'main'}


def test_tower_point_navigation_failures_skip_point_instead_of_stopping(tmp_path):
    l, c = scene(tmp_path)
    try:
        ext_cfg(l.cfg)
        from src.combat.sweep.route import SweepPoint
        l.sweep.tower = [SweepPoint(2, 500.), SweepPoint(2, 900.)]
        l.sweep.phase, l.sweep.tower_index = 'tower', 0
        t = time.perf_counter()
        for k in range(3):
            frame(c, t+k, pid=1, x=50.)
            l.worker = None
            l.tick(t+k)
            assert l.dispatched[-1][0].kind == 'navigate'
            finish(l, False, 'nav failed')
            l.tick(t+k+0.1)
        assert l.running and l.sweep.tower_index == 1 and l.sweep.skipped == 1
    finally:
        l.stop_session()


def test_m3_walk_success_counts_as_arrival_even_when_player_is_occluded(tmp_path):
    # E3：P16 x=-2018 名牌被遮挡，M4失效触发遮挡恢复横移，回到原点又失效，形成250秒循环。
    l, c = scene(tmp_path)
    try:
        t = time.perf_counter()
        frame(c, t); l.tick(t)
        action, owner = l.dispatched[-1]
        assert action.kind == 'walk' and l._sweep_kind == 'walk'
        before = (l.sweep.phase, l.sweep.index, l.sweep.arrivals)
        finish(l, True)
        frame(c, t+1.); c.snapshot['self'] = {'position': 'unusable', 'seen': False}; c.snapshot['pose']['ok'] = False
        l.tick(t+1.)
        assert l.sweep.arrivals == before[2]+1 and l.sweep.index != before[1]
        assert any(e.get('kind') == 'sweep_waypoint' and e.get('source') == 'm3_walk' for e in l.events)
    finally:
        l.stop_session()


def test_prewalk_success_is_not_an_arrival(tmp_path):
    l, c = scene(tmp_path)
    try:
        t = time.perf_counter()
        target = next(p for p in l.sweep.points if p.platform_id == 2)
        l.sweep.index = l.sweep.points.index(target)
        frame(c, t, pid=1, x=900.); l.worker = None; l.tick(t)
        assert l._sweep_kind == 'prewalk'
        finish(l, True)
        frame(c, t+1., pid=1, x=160.); l.tick(t+1.)
        assert l.sweep.arrivals == 0 and l.sweep.current == target
    finally:
        l.stop_session()


def test_blocked_walk_taps_jump_once_per_cooldown(tmp_path):
    # E4：从P22走出、在P39上方小台阶，按住方向约21px墙挡住约40秒无进展。
    l, c = scene(tmp_path)
    try:
        t = time.perf_counter()
        frame(c, t); l.tick(t)
        c.driver.active.add('left')
        for i in range(11):
            frame(c, t+0.2*i)
            l.tick(t+0.2*i)
        assert c.driver.downs.count('jump') == 1
        assert any(e.get('kind') == 'sweep_unstick_jump' for e in l.events)
        for i in range(11, 16):
            frame(c, t+0.2*i); l.tick(t+0.2*i)
        assert c.driver.downs.count('jump') == 1  # 冷却内不重复
    finally:
        l.stop_session()


def test_moving_walk_or_released_keys_never_jump(tmp_path):
    l, c = scene(tmp_path)
    try:
        t = time.perf_counter()
        frame(c, t); l.tick(t)
        for i in range(15):  # 方向键未按住：M3点按/刹车阶段不算受阻
            frame(c, t+0.2*i); l.tick(t+0.2*i)
        c.driver.active.add('left')
        xs = iter(range(100, 0, -5))
        c.motion.get_pose = lambda: SimpleNamespace(ok=True, t=time.perf_counter(), x=float(next(xs)), raw_y=100.,
                                                    feet_y=100., platform_id=1, rope_id=None)
        l._get_pose = c.motion.get_pose
        for i in range(15, 30):
            frame(c, t+0.2*i); l.tick(t+0.2*i)
        assert 'jump' not in c.driver.downs
    finally:
        l.stop_session()


def test_short_walk_retries_keep_no_progress_clock(tmp_path):
    # 同一目标失败后立刻重派：无进展计时继承，短重试不能把脱困一直拖住。
    from src.combat.models import CombatAction
    from src.combat.loop import CombatLoop
    l, c = scene(tmp_path)
    try:
        l._submit = CombatLoop._submit.__get__(l)
        c.motion.walk_to_x = lambda *a, **k: False
        action = CombatAction(kind='walk', platform_id=1, x=160.)
        t = 100.
        l._submit(action, 'sweep', t)
        first = l._move_progress
        l.worker.join(2); l._poll_worker(t+5)
        assert l._stall_carry is not None
        l._submit(action, 'sweep', t+5.2)
        assert l._move_progress == first
        l.worker.join(2); l._poll_worker(t+10)
        l._submit(action, 'sweep', t+20)   # 间隔超过继承窗口：视为新动作
        assert l._move_progress == t+20
        l.worker.join(2); l._poll_worker(t+21)
    finally:
        l.stop_session()


def test_mob_in_range_between_brake_taps_stops_first_then_casts(tmp_path):
    """11-08 实测 1 次兜底：追到目标附近点按的间隙方向键没按着，这时走着出手会和下一下点按撞上。
    方向键没按着就先停步（取消行走），下一拍站着出手。"""
    l, c = scene(tmp_path)
    try:
        t = time.perf_counter()
        frame(c, t); l.tick(t)
        assert not {'left', 'right'} & c.driver.active
        frame(c, t+.3, [mob(10, x=120)]); l.tick(t+.3)
        assert l._cancel_reason == 'sweep_stop_cast' and 'attack' not in c.driver.downs
        finish(l, False, '急停')
        frame(c, t+.4, [mob(10, x=120)]); l.tick(t+.4)
        assert c.driver.downs == ['attack']
    finally:
        l.stop_session()
