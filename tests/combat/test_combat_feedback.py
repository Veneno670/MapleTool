"""回放真实边缘相交却持续无受击的序列，不改变 M4 判定结果。"""
from src.combat.fsm import CombatFSM
from src.common.config import load_config
from src.topology.model import Foothold, Platform
from tests.combat.test_combat import graph, mob, perception


def edge_scene(t, action='move', inside=True, safe=False):
    m = mob(1, pid=1, action=action)
    m.update(world=(100., 131.), world_bbox=(70., 78., 65., 53.), in_range=inside)
    p = perception([m], pid=1 if safe else 2, ts=t)
    if safe: p['pose']['feet_y'] = 131.
    return p


def feedback_fsm():
    g = graph()
    g.platforms[1] = Platform(1, [Foothold(1, 0, 0, 0, 131, 1000, 131, 0, 0)])
    cfg = load_config()
    cfg['combat']['attack_mode'] = 'tap'
    return CombatFSM(g, cfg)


def three_casts(f, hit=False, sparse=False):
    for i, t in enumerate((0., 1.2, 2.4)):
        f.update(edge_scene(t), t)
        action = f.get_action()
        assert action.kind == 'cast'
        f.complete_action({'ok': True, 'cast_time': t, 'track_ids': [1]}, t+.05)
        for dt in (.2, .4, .6, .8):
            sample_t = t+.2 if sparse else t+dt
            f.update(edge_scene(sample_t, 'hit1' if hit and i == 1 and dt == .4 else 'move'), t+dt)
    f.update(edge_scene(3.6), 3.6)


def test_three_observed_misses_at_range_edge_navigate_to_target_platform():
    f = feedback_fsm(); three_casts(f)
    a = f.get_action()
    assert f.state.value == 'approach' and a.kind == 'navigate' and a.platform_id == 1
    assert f.stats.failed_approaches == 0
    assert any(e.kind == 'attack_no_hit_reposition' for e in f.events)
    # 原始 M4 仍是 in_range；边缘相交不得立即抢占恢复导航。
    f.update(edge_scene(3.8), 3.8)
    assert f.get_action() is None and f.state.value == 'approach'
    f.update(edge_scene(4., safe=True), 4.)
    assert f.get_action().kind == 'cancel'
    f.complete_action({'ok': False, 'reason': 'cancelled'}, 4.1)
    f.update(edge_scene(4.2, safe=True), 4.2)
    assert f.get_action().kind == 'cast'


def test_real_hit_resets_miss_count_and_keeps_normal_range_priority():
    f = feedback_fsm(); three_casts(f, hit=True)
    assert f.get_action().kind == 'cast' and f.state.value == 'attack'


def test_duplicate_frames_are_unknown_feedback_not_three_misses():
    f = feedback_fsm(); three_casts(f, sparse=True)
    assert f.get_action().kind == 'cast'


def test_no_hit_recovery_keeps_original_approach_timeout():
    f = feedback_fsm(); three_casts(f); f.get_action()
    f.update(edge_scene(18.7), 18.7)
    assert f.state.value == 'failed' and f.get_action().kind == 'cancel'


def test_late_real_hit_is_not_reclassified_as_miss_at_window_close():
    from src.combat.feedback import HitFeedback
    feedback = HitFeedback(load_config()); feedback.cast([1], 0.)
    for t in (.2, .4, .6): feedback.observe(edge_scene(t), t)
    feedback.observe(edge_scene(1.2, action='hit1'), 1.2)
    assert feedback.misses.get(1, 0) == 0


def test_feedback_only_counts_actual_cast_candidates_up_to_six():
    from src.combat.feedback import HitFeedback
    feedback = HitFeedback(load_config()); feedback.cast(list(range(1, 11)), 0.)
    for t in (.2, .4, .6, 1.2): feedback.observe(perception([mob(i) for i in range(1, 11)], ts=t), t)
    assert set(feedback.misses) == set(range(1, 7))


def test_hit_before_action_result_is_retained_as_feedback():
    from src.combat.feedback import HitFeedback
    feedback = HitFeedback(load_config())
    feedback.observe(edge_scene(.1, action='hit1'), .1)
    feedback.cast([1], 0.)  # 异步结果在按键之后发布，受击帧可能先被决策线程看到。
    for t in (.2, .4, .6, 1.2): feedback.observe(edge_scene(t), t)
    assert feedback.misses.get(1, 0) == 0


def test_unknown_window_breaks_consecutive_misses():
    from src.combat.feedback import HitFeedback
    feedback = HitFeedback(load_config())
    for i, t in enumerate((0., 1.2, 2.4, 3.6)):
        feedback.observe(edge_scene(t), t)
        feedback.cast([1], t)
        for dt in (.2, .4, .6, .8):
            feedback.observe(edge_scene(t+.2 if i == 1 else t+dt), t+dt)
    feedback.observe(edge_scene(4.8), 4.8)
    assert feedback.misses[1] == 2


def test_patrol_move_next_keeps_recovery_target_after_it_leaves_range(tmp_path, monkeypatch):
    import threading
    from src.combat.loop import CombatLoop
    from src.combat.patrol.dynamic import PatrolPoint, PatrolState
    from tests.combat.test_combat_integration import TestCore
    core = TestCore(tmp_path)
    f = feedback_fsm(); three_casts(f); action = f.get_action()
    core.motion.graph = f.graph
    loop = CombatLoop(core, core.map_doc)
    clock = [3.6]; monkeypatch.setattr('src.combat.loop.time.perf_counter', lambda: clock[0])
    loop.start_session(True); loop.fsm = f
    loop.patrol.route = [PatrolPoint(2, 500, 1)]; loop.patrol.state = PatrolState.MOVE_NEXT
    entered = threading.Event()
    def navigating(*a):
        entered.set(); loop._action_cancel.wait(1.)
        from types import SimpleNamespace
        return SimpleNamespace(ok=False, reason='cancelled')
    core.navigator.navigate = navigating
    loop._submit(action, 'combat', 3.6); assert entered.wait(1.)
    try:
        for t in (3.8, 5.7):
            clock[0] = t; core.snapshot = edge_scene(t, inside=False)
            loop.tick(t)
        assert f.state.value == 'approach' and not loop._action_cancel.is_set()
        assert f._last_seen == 5.7
    finally:
        loop.stop_session(); loop.worker.join(1.)


def test_recovery_walk_does_not_stop_at_the_same_thin_range_edge(tmp_path, monkeypatch):
    from tests.combat.test_combat_range_stop import approaching
    loop, core, current = approaching(tmp_path, monkeypatch)
    loop.fsm.range_recovery = True
    core.snapshot['mobs'][0].update(world=(100., 32.), world_bbox=(90., 2., 20., 30.))
    try:
        loop.tick(10.)
        assert not loop._action_cancel.is_set() and core.driver.downs == []
    finally:
        loop.stop_session(); loop.worker.join(1.)


def test_loop_overrun_reports_slow_phase_without_misreporting_pass(tmp_path, monkeypatch):
    from src.combat.loop import CombatLoop
    from tests.combat.test_combat_integration import sweep_loop
    clock = [0.]
    monkeypatch.setattr('src.combat.loop.time.perf_counter', lambda: clock[0])
    _, core = sweep_loop(tmp_path); core.snapshot = perception([], ts=0.)
    def slow_perception():
        clock[0] += .35
        return core.snapshot
    loop = CombatLoop(core, core.map_doc)
    loop.start_session(True, strategy='sweep')
    core.perception_status = slow_perception
    try:
        loop.tick(0.)
        event = next(e for e in core.events if e.get('kind') == 'tick_overrun')
        assert event['phases_ms']['perception_and_health'] == 350.
        assert loop.status()['max_tick_phases_ms'] == event['phases_ms']
    finally:
        loop.stop_session()
