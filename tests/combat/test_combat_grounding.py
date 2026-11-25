"""回放跳跃假落台、重复帧及施法线程读取旧感知的实机边界。"""
from types import SimpleNamespace

from src.common.config import load_config
from tests.combat.test_combat import Driver, mob, perception


def pose(t, y=100., platform=1, rope=None):
    return SimpleNamespace(ok=True, t=t, raw_y=y, x=100., feet_y=y,
                           platform_id=platform, rope_id=rope)


def monitor():
    from src.combat.grounding import GroundMonitor
    return GroundMonitor(load_config())


def test_grounding_waits_for_three_hundred_ms_of_new_frames():
    g = monitor()
    assert not g.update(pose(0.), 0.)
    assert not g.update(pose(.2), .2)
    assert g.update(pose(.3), .3)


def test_duplicate_frame_cannot_confirm_landing_by_wall_clock():
    g = monitor(); p = pose(0.)
    assert not g.update(p, 0.)
    assert not g.update(p, .4)


def test_upward_platform_crossing_and_apex_do_not_allow_attack():
    g = monitor()
    for t, y in ((0., 110.), (.1, 100.), (.3, 100.), (.4, 90.), (.6, 100.)):
        assert not g.update(pose(t, y), t)
    assert g.update(pose(.91), .91)


def test_jump_between_decision_ticks_invalidates_grounded_history():
    g = monitor(); g.update(pose(0.), 0.)
    assert g.update(pose(.4), .4)
    g.on_key('jump', True, .45)
    assert not g.update(pose(.5), .5)
    g.on_key('jump', False, .51)
    assert not g.update(pose(.5), .52)  # 释放键前的旧帧也不能复用。
    assert not g.update(pose(.6), .6)
    assert g.update(pose(.91), .91)


def test_rope_missing_platform_and_stale_pose_reset_confirmation():
    for invalid, now in ((pose(.45, rope=1), .45),
                         (pose(.45, platform=None), .45), (pose(.4), 1.)):
        g = monitor(); g.update(pose(0.), 0.)
        assert g.update(pose(.4), .4)
        assert not g.update(invalid, now)
        assert not g.update(pose(now+.1), now+.1)


def test_cast_guard_checks_latest_m3_pose_before_attack_key():
    from src.combat.cast import CastController
    g = monitor(); g.update(pose(0.), 0.)
    assert g.update(pose(.4), .4)
    d = Driver()
    c = CastController(d, load_config(), clock=lambda: .5, wait=lambda _: None,
                       ground_guard=lambda: g.update(pose(.5, platform=None), .5))
    result = c.cast(perception([mob()]))  # M4 还保留落台前的旧平台。
    assert result == {'ok': False, 'reason': 'player_not_grounded'}
    assert d.downs == [] and c.last_cast_time is None


def test_unconfirmed_ground_cannot_interrupt_combat_navigation():
    from src.combat.fsm import CombatFSM
    from tests.combat.test_combat import graph
    f = CombatFSM(graph(), load_config())
    f.update(perception([mob(x=500, in_range=False)]), 0.); f.get_action()
    p = perception([mob()]); p['pose']['grounded'] = False
    f.update(p, .2)
    assert f.state.value == 'approach' and f.get_action() is None


def test_loop_reads_m3_pose_and_input_listener_before_dispatch(tmp_path, monkeypatch):
    from src.combat.loop import CombatLoop
    from src.input.input_driver import InputDriver
    from tests.combat.test_combat_integration import sweep_loop
    _, core = sweep_loop(tmp_path)
    core.driver = InputDriver(core.cfg['input']['keys'], SimpleNamespace(send=lambda *a: None), core._gate)
    current = [pose(10.)]
    core.motion.get_pose = lambda: current[0]
    l = CombatLoop(core, core.map_doc)
    monkeypatch.setattr('src.combat.loop.time.perf_counter', lambda: current[0].t)
    l.start_session(True, strategy='sweep')
    try:
        core.snapshot['timestamp'] = 10.
        l.tick(10.)
        # 首帧落地尚未确认：怪在范围内也不施法。
        assert l.caster.last_cast_time is None
        current[0] = pose(10.31); core.snapshot['timestamp'] = 10.31
        assert l._grounded()
        core.driver.key_down('jump'); core.driver.key_up('jump')
        current[0] = pose(10.4); core.snapshot['timestamp'] = 10.4
        # 输入监听登记了跳跃：已确认的落地失效，本拍仍不施法。
        assert not l._grounded()
        l.tick(10.4)
        assert l.caster.last_cast_time is None
    finally:
        l.stop_session()


def test_visual_pose_confirms_landing_faster():
    """11-18：镜头坐标下脚底贴着平台表面才有平台，落地确认用 visual_land_confirm_ms。"""
    from types import SimpleNamespace
    from src.combat.grounding import GroundMonitor
    from src.common.config import load_config
    ground = GroundMonitor(load_config())
    pose = lambda t: SimpleNamespace(ok=True, platform_id=3, rope_id=None, t=t, raw_y=100., x=10., feet_y=140.,
                                     visual=True)
    assert ground.update(pose(1.0), 1.0) is False
    assert ground.update(pose(1.07), 1.07) is True          # 70ms > 60ms，小地图口径要 300ms
