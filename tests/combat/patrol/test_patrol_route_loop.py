"""指定平台巡逻接入战斗循环、桥接与掉落回归（M5_FIXED_PATROL_SPEC §4.4–§4.6）；离线合成回放，不控制游戏。"""
import time
from email.message import Message
from io import BytesIO
import json
from types import SimpleNamespace

import pytest

from src.combat.loop import CombatLoop
from src.combat.patrol.route import PatrolPlatform, RouteError, new_route, route_to_dict, save_route
from src.topology.model import Edge, Foothold, Platform, TopologyGraph
from src.world.localizer import Pose
from src.minimap.tracker import MinimapResult
from tests.combat.test_combat import mob, perception
from tests.combat.test_combat_integration import TestCore


def three_platforms(edges=None):
    platforms = {i: Platform(i, [Foothold(i, 0, 0, 0, i*100, 1000, i*100, 0, 0)]) for i in (1, 2, 3)}
    edges = edges or [Edge(1, 1, 2, 'jump', 'right', (0, 100), (0, 100), 1),
                      Edge(2, 2, 1, 'down_jump', 'down', (0, 100), (0, 100), 1)]
    return TopologyGraph('test', platforms, [], [], edges)


def route_obj(pids=(2,), mode='single', name='r1'):
    return new_route('103010000', name, mode, 'sig-old',
                     [PatrolPlatform(pid, (500., pid*100-10.)) for pid in pids])


def frame(core, t, mobs=(), pid=2, x=500., grounded=True, rope=None):
    core.snapshot = perception(mobs, pid if pid is not None else 2, x, t)
    core.snapshot['pose'].update(platform=pid, rope=rope, grounded=grounded)
    y = (pid or 2)*100.
    core.navigation_pose = Pose(True, '', t, x, y-40, x, y, pid, rope,
                               MinimapResult(True, confidence=1., timestamp=t))


def finish(loop, ok=True, reason=''):
    loop.worker = SimpleNamespace(is_alive=lambda: False)
    loop._result = {'ok': ok, 'reason': reason}


def scene(tmp_path, route=None, graph=None, start_pid=2, start_x=500., cfg_update=None):
    core = TestCore(tmp_path)
    core.cfg['sweep'].update({'online_costs': False, 'hazard_enabled': False, **(cfg_update or {})})
    core.motion.graph = graph or three_platforms()
    core.map_doc = {'life': [dict(type='m', x=x, cy=200, fh=2, rx0=0, rx1=1000) for x in (100, 900)]}
    frame(core, time.perf_counter(), pid=start_pid, x=start_x)
    core.motion.get_pose = lambda: core.navigation_pose
    loop = CombatLoop(core, core.map_doc)
    loop._grounded = lambda: core.snapshot['pose'].get('grounded') is True
    # These route tests supply the landing verdict explicitly; recovery tests use the real monitor.
    loop.ground.update = lambda pose, now: core.snapshot['pose'].get('grounded') is True
    loop.caster.ground_guard = loop._grounded
    loop.caster.clock = lambda: loop._status_now
    loop.routes_dir = tmp_path/'routes'
    loop.start_session(True, strategy='sweep', route=route if route is not None else route_obj())
    loop.dispatched = []

    def submit(action, owner, now):
        loop.dispatched.append((action, owner))
        loop.worker = SimpleNamespace(is_alive=lambda: True)
        loop._owner, loop._action_kind = owner, action.kind
        loop._action_started, loop._action_timeout = now, action.timeout_s
        loop._action_platform, loop._action_x = action.platform_id, action.x
        loop._action_edge_id = action.edge_id
        loop._cancel_reason = ''
    loop._submit = submit
    return loop, core


def kinds(loop):
    return [e.get('kind') for e in loop.events]


# ---- 启动与路线来源 ----

def test_route_points_replace_auto_plan(tmp_path):
    loop, core = scene(tmp_path)
    try:
        assert [(p.platform_id, p.x) for p in loop.sweep.main] == [(2, 160.), (2, 840.)]
        assert loop.sweep.tower == [] and loop.sweep.plan is None
        info = loop.status()['sweep']['patrol_route']
        assert info['name'] == 'r1' and info['patrol_mode'] == 'single' and info['platforms'] == [2]
        assert info['remapped'] is True and info['off_route_count'] == 0 and info['returning'] is False
        assert info['loop_seconds'] > 0
    finally:
        loop.stop_session()


def test_route_by_name_loads_from_routes_dir(tmp_path):
    save_route(route_obj(name='固定P2'), tmp_path/'routes')
    loop, core = scene(tmp_path, route='固定P2')
    try:
        assert loop.status()['sweep']['patrol_route']['name'] == '固定P2'
    finally:
        loop.stop_session()


def test_route_as_json_object(tmp_path):
    loop, core = scene(tmp_path, route=route_to_dict(route_obj(name='对象')))
    try:
        assert loop.status()['sweep']['patrol_route']['name'] == '对象'
    finally:
        loop.stop_session()


def test_route_requires_sweep_strategy_and_existing_file(tmp_path):
    core = TestCore(tmp_path)
    loop = CombatLoop(core, core.map_doc)
    loop.routes_dir = tmp_path/'routes'
    with pytest.raises(ValueError, match='sweep'):
        loop.start_session(True, strategy=None, route='x')
    with pytest.raises(RouteError):
        loop.start_session(True, strategy='sweep', route='不存在')
    assert not loop.running and not core.driver.active


def test_multi_platform_route_starts_and_covers_every_platform(tmp_path):
    loop, core = scene(tmp_path, route=route_obj((1, 2), 'multi'))
    try:
        assert sorted({p.platform_id for p in loop.sweep.main}) == [1, 2]
        info = loop.status()['sweep']['patrol_route']
        assert info['patrol_mode'] == 'multi' and info['platforms'] == [1, 2]
        assert info['loop_seconds'] > 0 and len(info['legs']) == 2
        assert [leg['to_platform'] for leg in info['legs']] == [2, 1]
    finally:
        loop.stop_session()


def test_multi_platform_route_refused_when_ring_cannot_close(tmp_path):
    # P1→P2有边、P2→P1没有（只能下跳）→ 环线无法闭合，启动必须被拒绝并指出该段。
    edges = [Edge(1, 1, 2, 'jump', 'right', (0, 100), (0, 100), 1)]
    core = TestCore(tmp_path)
    core.motion.graph = three_platforms(edges)
    loop = CombatLoop(core, core.map_doc)
    with pytest.raises(RouteError, match='P2 → P1'):
        loop.start_session(True, strategy='sweep', route=route_obj((1, 2), 'multi'))


def test_custom_route_disables_auto_plan_rebuild_adaptive_and_hazard_adjust(tmp_path, monkeypatch):
    from src.combat.sweep import cache as sweep_cache, hazards as sweep_hazards
    monkeypatch.setattr(sweep_cache, 'load_or_build_route', lambda *a, **k: pytest.fail('不应调用自动规划'))
    monkeypatch.setattr(sweep_hazards.HazardStore, 'adjust_plan', lambda *a, **k: pytest.fail('不应调整计划'))
    loop, core = scene(tmp_path, cfg_update=dict(tower_trigger='adaptive', hazard_enabled=True))
    try:
        assert loop._sweep_adaptive is None
        assert loop.sweep_hazards is not None          # 运行期风险点提示保留
        loop._sweep_learning = SimpleNamespace(should_rebuild=lambda *a, **k: pytest.fail('不应重建'),
                                               calibrating=lambda laps: False)
        loop.costs = SimpleNamespace(snapshot=lambda: None, save=lambda: None)
        loop._sweep_rebuild_boundary(time.perf_counter())
        assert loop._sweep_rebuild is None
    finally:
        loop.stop_session()


def test_without_route_sweep_uses_auto_plan(tmp_path, monkeypatch):
    from src.combat.sweep import cache as sweep_cache
    called = []
    original = sweep_cache.load_or_build_route
    monkeypatch.setattr(sweep_cache, 'load_or_build_route', lambda *a, **k: called.append(1) or original(*a, **k))
    core = TestCore(tmp_path)
    core.cfg['sweep'].update(online_costs=False, hazard_enabled=False)
    core.map_doc = {'life': [dict(type='m', x=x, cy=100, fh=1, rx0=0, rx1=1000) for x in (100, 900)]}
    loop = CombatLoop(core, core.map_doc)
    loop.start_session(True, strategy='sweep')
    try:
        assert called and 'patrol_route' not in loop.status()['sweep']
    finally:
        loop.stop_session()


# ---- 执行 ----

def test_single_route_walks_back_and_forth_on_platform(tmp_path):
    loop, core = scene(tmp_path)
    try:
        t = time.perf_counter()
        targets = []
        for k in range(5):
            x = 500. if k == 0 else targets[-1]
            frame(core, t+k, x=x)
            loop.worker = None
            loop.tick(t+k)
            action, owner = loop.dispatched[-1]
            assert owner == 'sweep' and action.kind == 'walk' and action.platform_id == 2
            targets.append(action.x)
        assert targets[1:] == [840., 160., 840., 160.] or targets[1:] == [160., 840., 160., 840.]
        assert loop.sweep.laps >= 1
    finally:
        loop.stop_session()


def test_start_from_other_platform_navigates_without_off_route(tmp_path):
    loop, core = scene(tmp_path, start_pid=1, start_x=50.)
    try:
        t = time.perf_counter()
        for k in range(6):
            frame(core, t+.2*k, pid=1, x=50.)
            if k == 0:
                loop.worker = None
            loop.tick(t+.2*k)
        assert loop.dispatched[0][0].kind == 'navigate' and loop.dispatched[0][0].platform_id == 2
        assert 'patrol_off_route' not in kinds(loop)
    finally:
        loop.stop_session()


def test_multi_route_navigates_between_platforms_then_returns_to_first(tmp_path):
    loop, core = scene(tmp_path, route=route_obj((1, 2), 'multi'), start_pid=1, start_x=50.)
    try:
        t, pid, x = time.perf_counter(), 1, 50.
        targets = []
        # 按派发结果驱动Pose：走位到达目标点，导航则按成功完成交回。
        for _ in range(14):
            t += .3
            frame(core, t, pid=pid, x=x)
            loop.worker = None
            loop.tick(t)
            action, owner = loop.dispatched[-1]
            targets.append((action.kind, action.platform_id))
            pid, x = action.platform_id, action.x
            if action.kind == 'navigate':
                finish(loop, True)
        assert ('navigate', 2) in targets          # P1→P2 跨平台导航
        assert ('navigate', 1) in targets          # 环线最后一段 P2→P1
        assert loop.sweep.laps >= 1                 # 回到 A 后圈数增加
    finally:
        loop.stop_session()


# ---- 掉落回归 ----

def fall_to_p1(loop, core, t, seconds=.6):
    # 掉到P1的x=50：位于P1→P2起跳窗口内，回归动作直接是导航（窗口外会先预置走位）。
    frame(core, t, x=500.); loop.worker = None; loop.tick(t)
    k = 1
    while .1*k <= seconds+1e-9:
        frame(core, t+.1*k, pid=1, x=50.)
        loop.tick(t+.1*k)
        k += 1
    return t+.1*(k-1)


def test_fall_confirmed_then_reports_off_route_clue(tmp_path):
    """掉落确认后只提交 off_route 线索：旧的自派回归动作与“回归失败即停止”已删除（06B §9.6）。"""
    loop, core = scene(tmp_path)
    clues = []
    loop.recovery.report = lambda clue: clues.append(clue)
    try:
        t = time.perf_counter()
        fall_to_p1(loop, core, t, seconds=.3)
        assert 'patrol_off_route' not in kinds(loop)
        fall_to_p1(loop, core, t+10, seconds=.7)
        event = next(e for e in loop.events if e['kind'] == 'patrol_off_route')
        assert event['from_platform'] == 1 and event['to_point']['platform_id'] == 2
        assert loop._cancel_reason == 'patrol_off_route'
        assert [clue.kind for clue in clues] == ['off_route']
        assert clues[0].detail['platform_id'] == 1
        assert clues[0].detail['target']['platform_id'] == 2
        info = loop.status()['sweep']['patrol_route']
        # returning 由脱困模块的 active + primary==off_route 推导；P1 的 supervisor 恒不接管
        assert info['returning'] is False and info['off_route_count'] == 1
        assert info['last_off_route']['platform'] == 1
        assert loop.running
    finally:
        loop.stop_session()


@pytest.mark.parametrize('pid,rope', [(None, None), (None, 3), (1, 3)])
def test_air_and_rope_never_trigger_off_route(tmp_path, pid, rope):
    loop, core = scene(tmp_path)
    try:
        t = time.perf_counter()
        frame(core, t); loop.worker = None; loop.tick(t)
        for k in range(1, 15):
            frame(core, t+.1*k, pid=pid, x=480., rope=rope)
            loop.tick(t+.1*k)
        assert 'patrol_off_route' not in kinds(loop)
    finally:
        loop.stop_session()


def test_transit_platform_on_planned_leg_is_not_off_route(tmp_path):
    # P3→P1→P2：从P3出发去路线平台P2，途经P1不算离开路线。
    edges = [Edge(1, 3, 1, 'jump', 'right', (0, 1000), (0, 1000), 1),
             Edge(2, 1, 2, 'jump', 'right', (0, 1000), (0, 1000), 1),
             Edge(3, 2, 3, 'down_jump', 'down', (0, 1000), (0, 1000), 1)]
    loop, core = scene(tmp_path, graph=three_platforms(edges), start_pid=3, start_x=500.)
    try:
        t = time.perf_counter()
        for k in range(10):
            frame(core, t+.2*k, pid=3 if k < 3 else 1, x=500.)
            loop.tick(t+.2*k)
        assert 'patrol_off_route' not in kinds(loop)
    finally:
        loop.stop_session()


def test_return_failures_do_not_stop_and_keep_single_clue(tmp_path):
    """回归动作失败不再停止会话；同一段跌落在脱困处理前不重复提交线索。"""
    loop, core = scene(tmp_path)
    clues = []
    loop.recovery.report = lambda clue: clues.append(clue)
    try:
        t = time.perf_counter()
        end = fall_to_p1(loop, core, t, seconds=.7)
        finish(loop, False, 'patrol_off_route')
        for k in range(1, 5):
            frame(core, end+k, pid=1, x=50.)
            loop.tick(end+k)
            finish(loop, False, '导航失败')
            loop.tick(end+k+.05)
        assert loop.running and not loop.stop_reason
        # 第一次提交的是掉落线索；后续导航失败可以再补 navigation_failed，但都不停止会话
        assert clues[0].kind == 'off_route'
    finally:
        loop.stop_session()


def test_multi_route_fall_reports_nearest_route_point(tmp_path):
    # 从 P3 掉到 P1：回归目标是成本最低的路线点，交给脱困模块执行（06B §9.6）
    edges = [Edge(1, 1, 2, 'jump', 'right', (0, 1000), (0, 1000), 1),
             Edge(2, 2, 1, 'jump', 'left', (0, 1000), (0, 1000), 1),
             Edge(3, 3, 1, 'jump', 'left', (0, 1000), (0, 1000), 1),
             Edge(4, 3, 2, 'jump', 'right', (0, 1000), (0, 1000), 1)]
    loop, core = scene(tmp_path, route=route_obj((1, 2), 'multi'),
                       graph=three_platforms(edges), start_pid=1, start_x=50.)
    clues = []
    loop.recovery.report = lambda clue: clues.append(clue)
    try:
        t = time.perf_counter()
        frame(core, t); loop.worker = None; loop.tick(t)
        for k in range(1, 8):
            frame(core, t+.1*k, pid=3, x=500.)
            loop.tick(t+.1*k)
        event = next(e for e in loop.events if e['kind'] == 'patrol_off_route')
        assert event['from_platform'] == 3
        assert event['to_point']['platform_id'] in (1, 2)
        assert [clue.kind for clue in clues] == ['off_route']
        assert clues[0].detail['target']['platform_id'] in (1, 2)
        info = loop.status()['sweep']['patrol_route']
        assert info['returning'] is False and info['off_route_count'] == 1
        assert info['last_off_route']['platform'] == 3
    finally:
        loop.stop_session()


def test_rejoin_nearest_false_keeps_original_target(tmp_path):
    loop, core = scene(tmp_path, cfg_update={})
    loop.cfg['patrol_route']['rejoin_nearest'] = False
    try:
        before = loop.sweep.current
        fall_to_p1(loop, core, time.perf_counter(), seconds=.7)
        assert loop.sweep.current == before
    finally:
        loop.stop_session()


# ---- 桥接 ----

def handler_for(core, body, path='/combat/start', method='POST'):
    from src.bridge.server import make_handler
    handler = object.__new__(make_handler(core, 'tok'))
    handler.path = path
    handler.headers = Message()
    handler.headers['X-Token'] = 'tok'
    raw = json.dumps(body).encode()
    handler.headers['Content-Length'] = str(len(raw))
    handler.rfile = BytesIO(raw)
    responses = []
    handler._json = lambda code, obj: responses.append((code, obj))
    handler._dispatch(method)
    return responses[0]


def test_bridge_forwards_route_and_validates():
    calls = []
    def start(approved=False, strategy=None, route=None):
        calls.append((strategy, route))
        if route is not None and strategy != 'sweep':
            raise ValueError('route 只能与 strategy=sweep 一起使用')
        if route == '不存在':
            raise RouteError('无法读取路线文件')
        return {'running': True}
    core = SimpleNamespace(allowed=True, start_combat=start)
    assert handler_for(core, {'approved': True, 'strategy': 'sweep', 'route': 'r1'})[0] == 200
    assert calls[-1] == ('sweep', 'r1')
    assert handler_for(core, {'approved': True, 'strategy': 'sweep'})[0] == 200
    assert calls[-1] == ('sweep', None)
    assert handler_for(core, {'strategy': 'sweep', 'route': 'r1'})[0] == 403
    assert handler_for(core, {'approved': True, 'route': 'r1'})[0] == 400
    assert handler_for(core, {'approved': True, 'strategy': 'sweep', 'route': '不存在'})[0] == 400


def test_bridge_lists_patrol_routes():
    core = SimpleNamespace(patrol_routes=lambda: {'map_id': '103010000', 'routes': [{'name': 'r1'}]})
    code, body = handler_for(core, {}, path='/patrol/routes', method='GET')
    assert code == 200 and body['routes'][0]['name'] == 'r1'


def test_list_routes_reports_validity(tmp_path):
    from src.combat.patrol.route import list_routes
    from src.common.config import load_config
    graph = three_platforms()
    save_route(route_obj(name='好'), tmp_path)
    save_route(new_route('103010000', '坏', 'single', 'sig-old', [PatrolPlatform(2, (99999., 0.))]), tmp_path)
    (tmp_path/'损坏.json').write_text('{', encoding='utf-8')
    listed = {r['name']: r for r in list_routes(tmp_path, graph, '103010000', 'sig-new', load_config())}
    assert listed['好']['valid'] is True and listed['好']['platforms'] == [2]
    assert listed['坏']['valid'] is False and listed['坏']['error']
    assert listed['损坏']['valid'] is False


def test_list_routes_marks_multi_route_executable_with_legs(tmp_path):
    from src.combat.patrol.route import list_routes
    from src.common.config import load_config
    graph = three_platforms()
    save_route(route_obj((1, 2), 'multi', name='环'), tmp_path)
    listed = {r['name']: r for r in list_routes(tmp_path, graph, '103010000', 'sig-new', load_config())}
    entry = listed['环']
    assert entry['valid'] is True and entry['executable'] is True
    assert entry['patrol_mode'] == 'multi' and entry['platforms'] == [1, 2]
    assert [leg['to_platform'] for leg in entry['legs']] == [2, 1]
    assert entry['loop_seconds'] > 0


def test_cli_route_argument_sends_name_or_file(tmp_path, monkeypatch):
    import scripts.bridge as cli
    sent = []
    monkeypatch.setattr(cli, 'call', lambda method, path, body=None, timeout=60.: sent.append(body) or (200, b'{}', ''))
    cli.main(['combat-start', '--approved', '--strategy', 'sweep', '--route', 'r1'])
    assert sent[-1] == {'approved': True, 'strategy': 'sweep', 'route': 'r1'}
    path = save_route(route_obj(name='文件'), tmp_path)
    cli.main(['combat-start', '--approved', '--strategy', 'sweep', '--route', str(path)])
    assert sent[-1]['route']['name'] == '文件'



def test_session_remembers_route_source_for_lie_detector_resume(tmp_path):
    # 测谎打断后 core 按 route_source 恢复同一条路线（见 test_m6_lie_detector）。
    route = route_obj()
    loop, core = scene(tmp_path, route=route)
    try:
        assert loop.route_source is route
    finally:
        loop.stop_session()


# ---- 圈数：用户路线按覆盖计圈 ----

def coverage_route(points=4):
    from src.combat.sweep.route import SweepPoint, SweepRoute
    from src.common.config import load_config
    route = SweepRoute([SweepPoint(1, 100*i) for i in range(points)], None, load_config(), 0., 0)
    route.lap_by_coverage = True
    return route


def test_custom_route_counts_a_lap_from_a_mid_ring_entry():
    """从环中间接入（L4 从 P13 接入）：走完所有点就算一圈，不必等回到圈首。"""
    route = coverage_route()
    route.index = 2
    for _ in range(3):
        route.advance()
    assert route.laps == 0
    route.advance()
    assert route.laps == 1


def test_custom_route_lap_survives_rejoin_to_another_point():
    """掉落回归改到别的路线点不清空本圈已到达的点（L4 第二圈误上 P16）。"""
    route = coverage_route()
    route.advance(); route.advance()           # 已到达 0、1
    route.index = 3                            # 回归改到点 3（start() 的效果）
    route._main_progress = 0
    route.advance()                            # 到达 3，index 回到 0
    assert route.laps == 0
    route.advance(); route.advance()           # 0、1 再到一次，仍缺 2
    assert route.laps == 0
    route.advance()                            # 2 补齐
    assert route.laps == 1


def test_custom_route_rejoin_does_not_clear_progress_via_start(tmp_path):
    loop, core = scene(tmp_path, route=route_obj((1, 2), 'multi'), start_pid=1, start_x=50.)
    try:
        route = loop.sweep
        assert route.lap_by_coverage
        route.advance()
        reached = set(route._lap_reached)
        route.start({'platform': 2, 'x': 500.})
        assert route._lap_reached == reached
    finally:
        loop.stop_session()


def test_auto_route_keeps_ring_head_lap_boundary(tmp_path):
    """自动规划路线不变：从环尾接入的半圈不计（补环插在圈首前）。"""
    from src.combat.sweep.route import SweepPoint, SweepRoute
    from src.common.config import load_config
    route = SweepRoute([SweepPoint(1, 100*i) for i in range(4)], None, load_config(), 0., 0)
    assert not route.lap_by_coverage
    route.index = 2
    for _ in range(4):
        route.advance()
    assert route.laps == 0


# ---- 测谎暂停：会话保留，进度不丢 ----

def test_pause_releases_keys_stops_dispatch_and_resume_keeps_progress(tmp_path):
    loop, core = scene(tmp_path, route=route_obj((1, 2), 'multi'), start_pid=1, start_x=50.)
    try:
        t = time.perf_counter()
        frame(core, t, pid=1, x=50.)
        loop.worker = None
        loop.tick(t)
        route = loop.sweep
        route.advance()
        reached, laps, log_path = set(route._lap_reached), route.laps, loop._log_path
        before = len(loop.dispatched)
        released = []
        core.driver.release_all = lambda: released.append(True)
        assert loop.pause('lie_detector_pause')
        assert loop.status()['state'] == 'paused' and released
        assert not loop.pause('lie_detector_pause')        # 重复暂停无效
        loop.worker = None
        for k in range(1, 30):                              # 暂停 3 秒：不派发，也不因感知期限停止
            frame(core, t+.1*k, pid=1, x=50.)
            loop.tick(t+.1*k)
        assert len(loop.dispatched) == before and loop.running
        assert loop.resume()
        assert loop.status()['state'] == 'running' and loop.paused is None
        assert loop.sweep is route and route._lap_reached == reached and route.laps == laps
        assert loop._log_path == log_path                   # 同一事件文件，不是新会话
        assert [k for k in kinds(loop) if k in ('session_pause', 'session_resume')] == ['session_pause', 'session_resume']
        frame(core, t+3.1, pid=1, x=50.)
        loop.tick(t+3.1)
        assert len(loop.dispatched) > before                # 继续派发
    finally:
        loop.stop_session()


def test_paused_action_cancel_is_not_a_navigation_failure(tmp_path):
    loop, core = scene(tmp_path, route=route_obj((1, 2), 'multi'), start_pid=1, start_x=50.)
    try:
        loop._sweep_kind = 'navigate'
        assert loop._sweep_result({'ok': False, 'reason': 'lie_detector_pause'}, time.perf_counter())
        assert loop._sweep_failures == 0
    finally:
        loop.stop_session()


def test_stop_while_paused_clears_pause(tmp_path):
    loop, core = scene(tmp_path)
    loop.pause('lie_detector_pause')
    loop.stop_session('user_stop')
    assert loop.paused is None and not loop.resume()


def test_tick_grounds_with_fresh_localization_not_navigation_view(tmp_path, monkeypatch):
    """落地状态每拍只由 _grounded() 这一条路径更新（06B §9.9）：导航视图与施法门控用同一份结果。

    旧问题：导航视图在小地图不可信时自己清零落地计时，紧接着 _grounded() 用同一帧重新起算，
    指定路线模式会永远“未落地”。这里断言导航视图只读 _grounded() 的结果，施法门控也拿到同一个值。
    """
    loop, core = scene(tmp_path)
    seen, calls = [], []
    monkeypatch.setattr(loop, '_grounded', lambda: calls.append(1) or False)
    monkeypatch.setattr(loop.caster, 'maintain',
                        lambda perception, allowed=True: seen.append(perception))
    try:
        t = time.perf_counter()
        frame(core, t)
        assert loop._patrol_navigation_view(t)['pose']['grounded'] is False
        calls.clear()
        loop.tick(t)
        assert seen, '本拍必须走到施法门控'
        assert seen[-1]['pose']['grounded'] is False
        assert len(calls) == 1          # 一拍只更新一次落地状态
    finally:
        loop.stop_session()
