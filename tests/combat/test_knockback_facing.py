"""对称群攻（冰咆哮）起手控向策略与 CastController 集成测试（纯 Python 离线测试）。"""
from copy import deepcopy

from src.combat.cast import CastController
from src.combat.facing_policy import (
    PlatformContext,
    choose_knockback_facing,
    effective_facing,
    platform_context_from_graph,
    should_break_hold_for_rear_collision,
)
from src.common.config import load_config
from src.topology.model import Edge, Foothold, Platform, TopologyGraph
from tests.combat.test_combat import Driver, mob, perception


def _ice_cfg():
    cfg = load_config()
    cfg['combat']['skill'] = 'ice_strike'
    cfg['skills']['ice_strike'] = dict(
        deepcopy(cfg['skills']['thunderbolt']),
        skill_id=2211002,
        needs_facing=False,
        range={'lt': [-200.0, -150.0], 'rb': [200.0, 150.0]},
        cast_interval_ms=1150,
        cast_recovery_ms=780,
    )
    cfg['combat']['knockback_facing']['pull_far_skip_prob'] = 0.0
    return cfg


class FacingDriver(Driver):
    def __init__(self, facing='right', hold_remaining=0.0):
        super().__init__()
        self.facing = facing
        self._hold_remaining = hold_remaining

    def key_down(self, key):
        super().key_down(key)
        if key in ('left', 'right'):
            self.facing = key

    def movement_hold_remaining(self):
        return self._hold_remaining


def test_single_far_mob_turns_away_to_pull_into_box():
    cfg = _ice_cfg()
    driver = FacingDriver('right')
    caster = CastController(driver, cfg, wait=lambda _: False)
    p = perception([mob(1, x=285)], x=100)  # rel=+185, facing right
    res = caster.cast(p)
    assert res['ok']
    assert res['facing'] == 'left'
    assert res['kb_turn'] is True
    assert res['kb_reason'] == 'pull_far'
    assert driver.downs == ['left', 'attack']
    assert driver.facing == 'left'


def test_single_close_mob_in_front_keeps_facing():
    cfg = _ice_cfg()
    driver = FacingDriver('right')
    caster = CastController(driver, cfg, wait=lambda _: False)
    p = perception([mob(1, x=190)], x=100)  # rel=+90, facing right
    res = caster.cast(p)
    assert res['ok']
    assert res['facing'] == 'right'
    assert res['kb_turn'] is False
    assert res['kb_reason'] == 'keep'
    assert driver.downs == ['attack']


def test_single_close_mob_behind_turns_to_avoid_collision():
    cfg = _ice_cfg()
    driver = FacingDriver('right')
    caster = CastController(driver, cfg, wait=lambda _: False)
    p = perception([mob(1, x=20)], x=100)  # rel=-80 behind right-facing player
    res = caster.cast(p)
    assert res['ok']
    assert res['facing'] == 'left'
    assert res['kb_turn'] is True
    assert res['kb_reason'] == 'avoid_collision'
    assert driver.downs == ['left', 'attack']


def test_hysteresis_and_center_deadzone_prevent_jitter():
    skill = _ice_cfg()['skills']['ice_strike']
    pose = {'x': 100.0, 'feet_y': 100.0}
    # rel=+175: right penalty=54.0, left penalty=25.0 (pull=125 -> +50, col=2.5*(60-50)=25.0), gain=29.0 < 32.0 -> keep
    d1 = choose_knockback_facing([mob(1, x=275)], pose, skill, 'right')
    assert not d1.should_turn and d1.facing == 'right'
    # rel=+180: right penalty=59.0, left penalty=12.5 (pull=125 -> +55, col=12.5), gain=46.5 >= 32.0 -> turn left
    d2 = choose_knockback_facing([mob(1, x=280)], pose, skill, 'right')
    assert d2.should_turn and d2.facing == 'left'
    # Center deadzone (|rel| <= 15): zero penalty on both sides, keep current
    d3 = choose_knockback_facing([mob(1, x=100), mob(2, x=90)], pose, skill, 'right')
    assert not d3.should_turn and d3.penalties == {'left': 0.0, 'right': 0.0}


def test_two_sided_close_and_far_faces_close_mob_pulls_far():
    skill = _ice_cfg()['skills']['ice_strike']
    pose = {'x': 100.0, 'feet_y': 100.0}
    # Close on left (-75) and far on right (+185) -> face left (mixed benefit)
    d = choose_knockback_facing([mob(1, x=25), mob(2, x=285)], pose, skill, 'right')
    assert d.should_turn and d.facing == 'left' and d.reason == 'mixed'


def test_two_sided_far_picks_majority_pull_and_symmetric_keeps_current():
    skill = _ice_cfg()['skills']['ice_strike']
    pose = {'x': 300.0, 'feet_y': 100.0}
    # 2 far mobs on left (-180, -190), 1 far mob on right (+185) -> face right to pull the 2
    d = choose_knockback_facing(
        [mob(1, x=120), mob(2, x=110), mob(3, x=485)], pose, skill, 'left'
    )
    assert d.should_turn and d.facing == 'right' and d.reason == 'pull_far'
    # 1v1 symmetric far -> equal penalty -> keep current
    d_sym = choose_knockback_facing([mob(1, x=115), mob(2, x=485)], pose, skill, 'left')
    assert not d_sym.should_turn and d_sym.facing == 'left'


def test_same_side_close_and_far_prioritizes_collision_safety():
    skill = _ice_cfg()['skills']['ice_strike']
    pose = {'x': 300.0, 'feet_y': 100.0}
    # Both on left: -70 (close) and -185 (far); turning right would pull -70 into body
    d = choose_knockback_facing([mob(1, x=230), mob(2, x=115)], pose, skill, 'left')
    assert not d.should_turn and d.facing == 'left'
    assert d.penalties['right'] > d.penalties['left']


def test_wall_clamping_avoids_turning_when_wall_stops_push_out():
    skill = _ice_cfg()['skills']['ice_strike']
    pose = {'x': 840.0, 'feet_y': 100.0}
    plat = PlatformContext(x_min=-490.0, x_max=1030.0, cliff_sides=frozenset())
    # Mob at 1005 (+165) is near right wall (1030); wall clamps push-out at 1010 (rel=170 <= 205)
    d = choose_knockback_facing([mob(1, x=1005)], pose, skill, 'right', platform=plat)
    assert not d.should_turn and d.facing == 'right' and d.penalties['right'] == 0.0


def test_cliff_safety_doubles_interior_collision_penalty():
    skill = _ice_cfg()['skills']['ice_strike']
    pose = {'x': -400.0, 'feet_y': 100.0}
    plat = PlatformContext(x_min=-580.0, x_max=130.0, cliff_sides=frozenset({'left'}))
    # Symmetrically placed mobs at -80 (mx=-480) and +80 (mx=-320) near left cliff
    # Facing left pulls interior mob (+80) across body toward left cliff -> penalized 2x
    d = choose_knockback_facing([mob(1, x=-480), mob(2, x=-320)], pose, skill, 'left', platform=plat)
    assert d.should_turn and d.facing == 'right'
    assert d.penalties['left'] > d.penalties['right']


def test_different_vertical_layer_skips_collision_and_halves_push_out():
    skill = _ice_cfg()['skills']['ice_strike']
    pose = {'x': 100.0, 'feet_y': 100.0}
    # Mob behind at rel=-80, dy=+90 (> 55px same_layer_y_px): no collision risk, no turn
    far_y_close_x = dict(mob(1, x=20), world=(20, 190), world_bbox=(10, 160, 20, 30))
    d1 = choose_knockback_facing([far_y_close_x], pose, skill, 'right')
    assert not d1.should_turn and d1.penalties == {'left': 0.0, 'right': 0.0}
    # Mob far on right rel=+185, dy=+90: half-weight push-out (0.5 * 64 = 32 >= 18) -> still pulls
    far_y_far_x = dict(mob(1, x=285), world=(285, 190), world_bbox=(275, 160, 20, 30))
    d2 = choose_knockback_facing([far_y_far_x], pose, skill, 'right')
    assert d2.should_turn and d2.facing == 'left' and d2.penalties['right'] == 32.0


def test_low_hp_ratio_scales_predicted_displacement():
    skill = _ice_cfg()['skills']['ice_strike']
    pose = {'x': 100.0, 'feet_y': 100.0}
    # Mob behind at rel=-90 with hp_ratio=0.25 -> 1 hit (21px) -> ends at -69 (>= 60) -> no turn
    low_hp = dict(mob(1, x=10), hp_ratio=0.25)
    d = choose_knockback_facing([low_hp], pose, skill, 'right')
    assert not d.should_turn and d.penalties['right'] == 0.0


def test_effective_facing_uses_visual_fusion_safely():
    # Visual disagrees at startup / swallowed key (snap_key matches driver_facing) -> trust visual fused
    p1 = {'self': {'diag': {'facing': {'fused': 'left', 'key': 'right'}}}}
    assert effective_facing(p1, 'right') == 'left'
    # Snapshot lags behind a recent key press (snap_key != driver_facing) -> trust driver_facing
    p2 = {'self': {'diag': {'facing': {'fused': 'left', 'key': 'left'}}}}
    assert effective_facing(p2, 'right') == 'right'
    # No diag -> fallback to driver_facing
    assert effective_facing({}, 'left') == 'left'
    assert effective_facing({}, None) == 'right'


def test_cast_controller_cooldown_walking_disabled_wait_and_maintain():
    cfg = _ice_cfg()
    now = [10.0]

    # 1) Turn cooldown prevents rapid oscillation
    driver = FacingDriver('right')
    caster = CastController(driver, cfg, clock=lambda: now[0], wait=lambda _: False)
    assert caster.cast(perception([mob(1, x=285)], x=100))['kb_turn'] is True
    caster.release()
    now[0] = 10.3  # < turn_cooldown_s (2.2)
    # Now far mob on left (rel=-185) wants to turn back to right, blocked by cooldown
    res_cd = caster.cast(perception([mob(2, x=-85)], x=100))
    assert res_cd['ok'] and res_cd['kb_turn'] is False and res_cd['kb_reason'] == 'cooldown'
    assert driver.facing == 'left'
    caster.release()
    now[0] = 11.5  # still < turn_cooldown_s (2.2)
    res_cd2 = caster.cast(perception([mob(2, x=-85)], x=100))
    assert res_cd2['kb_turn'] is False and res_cd2['kb_reason'] == 'cooldown'
    caster.release()
    now[0] = 12.5  # >= turn_cooldown_s (2.2) -> turns back
    res_ok = caster.cast(perception([mob(2, x=-85)], x=100))
    assert res_ok['kb_turn'] is True and driver.facing == 'right'
    caster.release()

    # 2) Explicit direction (walking cast) never turns
    driver2 = FacingDriver('right')
    caster2 = CastController(driver2, cfg, wait=lambda _: False)
    res_walk = caster2.cast(perception([mob(1, x=285)], x=100), direction='right')
    assert res_walk['ok'] and 'kb_turn' not in res_walk and driver2.downs == ['attack']

    # 3) Disabled config never turns
    cfg_off = _ice_cfg()
    cfg_off['combat']['knockback_facing']['enabled'] = False
    driver3 = FacingDriver('right')
    res_off = CastController(driver3, cfg_off, wait=lambda _: False).cast(perception([mob(1, x=285)], x=100))
    assert res_off['ok'] and 'kb_turn' not in res_off and driver3.downs == ['attack']

    # 4) Non-blocking wait on movement_hold_remaining; cancel during facing tap aborts cleanly
    waits = []
    driver4 = FacingDriver('right', hold_remaining=0.25)
    caster4 = CastController(driver4, cfg, clock=lambda: now[0], wait=lambda s: waits.append(s) or True)
    res_wait = caster4.cast(perception([mob(1, x=285)], x=100))
    assert res_wait == {'ok': False, 'reason': 'kb_turn_wait'}
    assert waits == [] and driver4.downs == []
    assert caster4.ready() is False
    assert abs(caster4.next_wakeup_at() - (now[0] + 0.25)) < 1e-6

    driver4b = FacingDriver('right', hold_remaining=0.0)
    caster4b = CastController(driver4b, cfg, clock=lambda: now[0], wait=lambda s: waits.append(s) or True)
    res_cancel = caster4b.cast(perception([mob(1, x=285)], x=100))
    assert res_cancel == {'ok': False, 'reason': 'cancelled'}
    assert waits == [cfg['combat']['facing_tap_ms'] / 1000] and driver4b.downs == ['left']

    # 4b) ground_guard returning False right before tapping facing key aborts without burning cooldown
    now[0] = 30.0
    driver4c = FacingDriver('right', hold_remaining=0.0)
    caster4c = CastController(driver4c, cfg, clock=lambda: now[0], wait=lambda _: False, ground_guard=lambda: False)
    res_air = caster4c.cast(perception([mob(1, x=285)], x=100))
    assert res_air == {'ok': False, 'reason': 'player_not_grounded'}
    assert driver4c.downs == [] and caster4c._last_kb_turn_at is None

    # 5) maintain() never turns mid-hold even if a close mob appears behind
    driver5 = FacingDriver('right')
    caster5 = CastController(driver5, cfg, wait=lambda _: False)
    assert caster5.cast(perception([mob(1, x=190)], x=100))['ok']
    driver5.downs.clear()
    caster5.maintain(perception([mob(1, x=190), mob(2, x=20)], x=100))
    assert driver5.downs == [] and driver5.active == {'attack'}


def test_platform_context_from_graph_identifies_walls_cliffs_and_merged_steps():
    platforms = {
        1: Platform(1, [Foothold(1, 0, 0, -490, 83, 1030, 83, 0, 0)]),
        2: Platform(2, [Foothold(2, 0, 0, -580, -397, 130, -397, 0, 0)]),
        3: Platform(3, [Foothold(3, 0, 0, 130, -337, 220, -337, 0, 0)]),
        4: Platform(4, [Foothold(4, 0, 0, -800, 200, 800, 200, 0, 0)]),
    }
    edges = [
        Edge(1, 2, 4, 'walk_off', 'left', (-580, -560), (-600, -580), 1.0),
        Edge(2, 2, 3, 'walk_off', 'right', (110, 130), (130, 160), 0.5),
    ]
    g = TopologyGraph('test', platforms, [], [], edges)
    ctx_wall = platform_context_from_graph(g, 1, route_platforms=[1])
    assert ctx_wall == PlatformContext(-490.0, 1030.0, frozenset())
    # Platform 2: left goes to P4 (off-route cliff), right goes to merged step P3 (safe)
    ctx_merged = platform_context_from_graph(g, 2, route_platforms=[2], merged_platforms=[3])
    assert ctx_merged == PlatformContext(-580.0, 130.0, frozenset({'left'}))
    # Without merged_platforms=[3], right side is also off-route walk_off
    ctx_unmerged = platform_context_from_graph(g, 2, route_platforms=[2])
    assert ctx_unmerged.cliff_sides == frozenset({'left', 'right'})


def test_input_driver_records_last_dir_release():
    from src.input.input_driver import InputDriver

    class _Backend:
        def __init__(self):
            self.events = []

        def send(self, physical_key, down):
            self.events.append((physical_key, down))

        def release_all(self):
            pass

    now = [1.0]
    drv = InputDriver(
        {'left': 'left', 'right': 'right', 'up': 'up', 'a': 'a'},
        _Backend(),
        gate=lambda: True,
        exclusive=True,
        sleep=lambda _: None,
        clock=lambda: now[0],
    )
    drv.key_down('left')
    now[0] = 1.25
    drv.key_up('left')
    assert drv.last_dir_key == 'left' and drv.last_dir_up_at == 1.25

    drv.key_down('right')
    now[0] = 2.0
    drv.release_soft()
    assert drv.last_dir_key == 'right' and drv.last_dir_up_at == 2.0

    # Non-horizontal movement key must not overwrite last_dir_*
    drv.key_down('up')
    now[0] = 2.5
    drv.key_up('up')
    assert drv.last_dir_key == 'right' and drv.last_dir_up_at == 2.0

    # Force-release horizontal key updates last_dir_*
    drv.key_down('left')
    now[0] = 3.0
    drv._force_release({'left'}, 'test')
    assert drv.last_dir_key == 'left' and drv.last_dir_up_at == 3.0

    # release_all with single dir vs simultaneous both dirs
    drv.key_down('right')
    now[0] = 3.5
    drv.release_all()
    assert drv.last_dir_key == 'right' and drv.last_dir_up_at == 3.5

    drv_non_excl = InputDriver(
        {'left': 'left', 'right': 'right'},
        _Backend(),
        gate=lambda: True,
        exclusive=False,
        sleep=lambda _: None,
        clock=lambda: now[0],
    )
    drv_non_excl.key_down('left')
    drv_non_excl.key_down('right')
    now[0] = 4.0
    drv_non_excl.release_all()
    assert drv_non_excl.last_dir_key is None and drv_non_excl.last_dir_up_at == 4.0


def test_turn_after_move_and_after_teleport_and_turn_to_cast_waits():
    cfg = _ice_cfg()
    kb = cfg['combat']['knockback_facing']
    kb['turn_after_move_ms'] = 120.0
    kb['turn_after_teleport_ms'] = 170.0
    kb['turn_to_cast_ms'] = 80.0
    cfg['combat']['facing_tap_ms'] = 50.0

    class _TimedDriver(FacingDriver):
        def __init__(self, facing='right'):
            super().__init__(facing)
            self.last_dir_key = None
            self.last_dir_up_at = None
            self.last_teleport_at = None

    now = [10.02]
    timeline = []

    def wait(dt):
        timeline.append(('wait', round(dt, 4)))
        now[0] += dt
        return False

    # 1) Opposite direction just released: non-blocking kb_turn_wait with next_wakeup_at, then facing + turn_to_cast + attack
    drv1 = _TimedDriver('right')
    drv1.last_dir_key = 'right'
    drv1.last_dir_up_at = 10.0
    orig_down = drv1.key_down

    def rec_down(k):
        timeline.append(('down', k, round(now[0], 4)))
        orig_down(k)

    drv1.key_down = rec_down
    caster1 = CastController(drv1, cfg, clock=lambda: now[0], wait=wait)
    res_w1 = caster1.cast(perception([mob(1, x=285)], x=100))
    assert res_w1 == {'ok': False, 'reason': 'kb_turn_wait'}
    assert timeline == [] and drv1.facing == 'right'
    assert abs(caster1.next_wakeup_at() - 10.12) < 1e-6
    assert caster1.ready() is False

    now[0] = 10.12
    assert caster1.ready() is True
    res1 = caster1.cast(perception([mob(1, x=285)], x=100))
    assert res1['kb_turn'] is True and drv1.facing == 'left'
    assert timeline[0][0:2] == ('down', 'left')
    assert timeline[1] == ('wait', 0.05)  # facing tap
    assert timeline[2] == ('wait', 0.08)  # turn_to_cast
    assert timeline[3][0] == 'down'

    # 2) Same direction key released -> no turn_after_move wait, only facing + turn_to_cast
    timeline.clear()
    now[0] = 20.02
    drv2 = _TimedDriver('left')
    drv2.last_dir_key = 'right'
    drv2.last_dir_up_at = 20.0
    drv2.key_down = lambda k: (timeline.append(('down', k)), FacingDriver.key_down(drv2, k))[1]
    caster2 = CastController(drv2, cfg, clock=lambda: now[0], wait=wait)
    res2 = caster2.cast(perception([mob(1, x=-85)], x=100))
    assert res2['kb_turn'] is True and drv2.facing == 'right'
    assert timeline[0] == ('down', 'right')
    assert timeline[1] == ('wait', 0.05)
    assert timeline[2] == ('wait', 0.08)

    # 3) Post-teleport turnaround schedules non-blocking wait until turn_after_teleport_ms elapses
    timeline.clear()
    now[0] = 30.05
    drv3 = _TimedDriver('right')
    drv3.last_teleport_at = 30.0
    drv3.key_down = lambda k: (timeline.append(('down', k)), FacingDriver.key_down(drv3, k))[1]
    caster3 = CastController(drv3, cfg, clock=lambda: now[0], wait=wait)
    res_w3 = caster3.cast(perception([mob(1, x=285)], x=100))
    assert res_w3 == {'ok': False, 'reason': 'kb_turn_wait'}
    assert abs(caster3.next_wakeup_at() - 30.17) < 1e-6
    now[0] = 30.17
    assert caster3.ready() is True
    res3 = caster3.cast(perception([mob(1, x=285)], x=100))
    assert res3['kb_turn'] is True
    assert timeline[0] == ('down', 'left')
    assert timeline[1] == ('wait', 0.05)


def test_post_multi_hit_hold_skips_pull_far_and_waits_for_avoid_collision():
    cfg = _ice_cfg()
    cfg['combat']['knockback_facing']['turn_cooldown_s'] = 0.0
    now = [10.0]
    waits = []

    def wait(dt):
        waits.append(round(dt, 4))
        now[0] += dt
        return False

    drv = FacingDriver('right')
    caster = CastController(drv, cfg, clock=lambda: now[0], wait=wait)
    # Long multi-hit hold (>= 0.78s recovery_s)
    caster.cast(perception([mob(1, x=150)], x=100))
    now[0] = 11.5
    caster.release()
    assert caster._last_hold_s == 1.5

    # Within default post_hold_turn_safe_s (0.2s < 0.82s): pull_far is skipped cleanly
    now[0] = 11.7
    res_skip = caster.cast(perception([mob(1, x=285)], x=100))
    assert res_skip['ok'] and res_skip['kb_turn'] is False and res_skip['kb_reason'] == 'post_hold_recovery'
    assert drv.facing == 'right'
    caster.release()

    # Another multi-hit hold, then avoid_collision within 0.82s -> schedules non-blocking wait until tail end
    now[0] = 13.0
    caster.cast(perception([mob(1, x=150)], x=100))
    now[0] = 14.5
    caster.release()
    now[0] = 14.7  # post_hold_rem = 14.5 + 0.82 - 14.7 = 0.62s -> tail ends at 15.32
    waits.clear()
    res_wait = caster.cast(perception([mob(1, x=60)], x=100))  # rel=-40 behind right -> avoid_collision
    assert res_wait == {'ok': False, 'reason': 'kb_turn_wait'}
    assert abs(caster.next_wakeup_at() - 15.32) < 1e-6
    assert drv.facing == 'right' and waits == []

    now[0] = 15.1
    assert caster.ready() is False

    now[0] = 15.32
    assert caster.ready() is True
    res_avoid = caster.cast(perception([mob(1, x=60)], x=100))
    assert res_avoid['ok'] and res_avoid['kb_turn'] is True and res_avoid['kb_reason'] == 'avoid_collision'
    assert drv.facing == 'left'
    caster.release()

    # Repeat-window hold (0.60s >= post_hold_min_s=0.30s, < 0.78s) ALSO triggers 0.82s safe tail
    now[0] = 20.0
    caster.cast(perception([mob(1, x=50)], x=100))
    now[0] = 20.6
    caster.release()
    assert abs(caster._last_hold_s - 0.6) < 1e-6
    now[0] = 20.8  # 0.2s after release < 0.82s
    res_repeat_skip = caster.cast(perception([mob(1, x=-85)], x=100))  # pull_far
    assert res_repeat_skip['ok'] and res_repeat_skip['kb_turn'] is False and res_repeat_skip['kb_reason'] == 'post_hold_recovery'
    caster.release()


def test_pull_far_skip_prob_skips_some_pull_far_never_avoid_collision():
    import random

    cfg = _ice_cfg()
    cfg['combat']['knockback_facing']['turn_cooldown_s'] = 0.0
    cfg['combat']['knockback_facing']['pull_far_skip_prob'] = 0.5
    reasons = set()
    for i in range(20):
        drv = FacingDriver('right')
        caster = CastController(drv, cfg, clock=lambda: 10.0 + i * 5.0, wait=lambda _: False, rng=random.Random(i))
        res = caster.cast(perception([mob(1, x=285)], x=100))
        reasons.add(res['kb_reason'])
    assert 'human_skip' in reasons and 'pull_far' in reasons

    # Even with skip_prob=1.0, avoid_collision is never skipped
    cfg['combat']['knockback_facing']['pull_far_skip_prob'] = 1.0
    drv2 = FacingDriver('right')
    caster2 = CastController(drv2, cfg, clock=lambda: 50.0, wait=lambda _: False, rng=random.Random(0))
    res2 = caster2.cast(perception([mob(1, x=60)], x=100))
    assert res2['kb_turn'] is True and res2['kb_reason'] == 'avoid_collision'
    assert drv2.facing == 'left'


def test_pull_hits_5_and_pull_margin_block_mid_range_pull_far():
    skill = _ice_cfg()['skills']['ice_strike']
    pose = {'x': 100.0, 'feet_y': 100.0}
    # Stationary full-HP mob at rel=+165 (x=265): pull=125 -> ends at 40 (< 60), col=50.0 > out=44.0 -> refuse pull
    d_mid = choose_knockback_facing([mob(1, x=265)], pose, skill, 'right')
    assert not d_mid.should_turn and d_mid.facing == 'right'
    assert d_mid.penalties['left'] == 50.0 and d_mid.penalties['right'] == 44.0

    # Stationary full-HP mob at rel=+185 (x=285): pull=125 -> ends at 60 (col=0.0), out=64.0 -> turn left
    d_far = choose_knockback_facing([mob(1, x=285)], pose, skill, 'right')
    assert d_far.should_turn and d_far.facing == 'left' and d_far.reason == 'pull_far'

    # Injured mob (hp_ratio=0.8 < 0.98) at rel=+170 drops pull_margin and scales hits (4.0*21=84 -> 86>=60)
    d_full_170 = choose_knockback_facing([mob(1, x=270)], pose, skill, 'right')
    assert not d_full_170.should_turn
    d_hurt_170 = choose_knockback_facing([dict(mob(1, x=270), hp_ratio=0.8)], pose, skill, 'right')
    assert d_hurt_170.should_turn and d_hurt_170.facing == 'left'
    d_half_165 = choose_knockback_facing([dict(mob(1, x=265), hp_ratio=0.5)], pose, skill, 'right')
    assert d_half_165.penalties['left'] == 0.0


def test_approaching_velocity_prevents_pulling_rushing_mob():
    skill = _ice_cfg()['skills']['ice_strike']
    pose = {'x': 100.0, 'feet_y': 100.0}
    # Mob at rel=+185 walking left toward player (-120 px/s) shrinks effective rel by 54px -> 131px -> unsafe to pull
    rushing = dict(mob(1, x=285), velocity=(-120.0, 0.0), first_seen=5.0)
    d_rush = choose_knockback_facing([rushing], pose, skill, 'right', now=10.0)
    assert not d_rush.should_turn and d_rush.penalties['left'] > d_rush.penalties['right']

    # Walking away (+120 px/s) -> no negative lead -> still pulls
    retreating = dict(mob(1, x=285), velocity=(120.0, 0.0), first_seen=5.0)
    d_retreat = choose_knockback_facing([retreating], pose, skill, 'right', now=10.0)
    assert d_retreat.should_turn and d_retreat.facing == 'left'

    # Excessive velocity (> max_mob_speed=220) or immature track (< 0.2s) is ignored
    noisy = dict(mob(1, x=285), velocity=(-500.0, 0.0), first_seen=5.0)
    assert choose_knockback_facing([noisy], pose, skill, 'right', now=10.0).should_turn is True
    immature = dict(mob(1, x=285), velocity=(-120.0, 0.0), first_seen=9.9)
    assert choose_knockback_facing([immature], pose, skill, 'right', now=10.0).should_turn is True


def test_mid_hold_rear_danger_releases_and_next_cast_flips_cleanly():
    cfg = _ice_cfg()
    skill = cfg['skills']['ice_strike']
    now = [10.0]
    drv = FacingDriver('right')
    caster = CastController(drv, cfg, clock=lambda: now[0], wait=lambda _: False)

    # Opener pull_far turn to left at t=10.0
    res0 = caster.cast(perception([mob(1, x=285)], x=100, ts=10.0))
    assert res0['kb_turn'] is True and res0['kb_reason'] == 'pull_far' and drv.facing == 'left'

    # Held only 0.20s (< mid_hold_break_min_s=0.35s): rear mob on right (x=180) does NOT break yet
    now[0] = 10.2
    caster.maintain(perception([mob(1, x=285), mob(2, x=180)], x=100, ts=10.2))
    assert caster.holding is True

    # Held 0.50s (>= 0.35s, >= post_hold_min_s=0.30s): breaks hold -> next cast waits 0.82s tail then flips cleanly
    now[0] = 10.5
    drv.downs.clear()
    caster.maintain(perception([mob(2, x=180)], x=100, ts=10.5))
    assert caster.holding is False
    assert caster.last_release_reason == 'kb_rear_danger'
    assert drv.downs == []

    # At t=11.0 (0.50s since release < 0.82s), schedules kb_turn_wait until 10.5 + 0.82 = 11.32
    now[0] = 11.0
    res_w = caster.cast(perception([mob(2, x=180)], x=100, ts=11.0))
    assert res_w == {'ok': False, 'reason': 'kb_turn_wait'}
    assert abs(caster.next_wakeup_at() - 11.32) < 1e-6

    # At t=11.32 (1.32s since pull_far < 2.2s, >= avoid_collision_cooldown_s=0.8s) flips right immediately
    now[0] = 11.32
    res1 = caster.cast(perception([mob(2, x=180)], x=100, ts=11.32))
    assert res1['ok'] and res1['kb_turn'] is True and res1['kb_reason'] == 'avoid_collision'
    assert drv.facing == 'right'

    # Sandwiched (+70 front and -80 rear) and low-HP rear (-90, hp=0.2) do NOT trigger break
    pose = {'x': 100.0, 'feet_y': 100.0}
    assert should_break_hold_for_rear_collision([mob(1, x=170), mob(2, x=20)], pose, skill, 'right') is False
    assert should_break_hold_for_rear_collision([dict(mob(2, x=10), hp_ratio=0.2)], pose, skill, 'right') is False

    # Cooldown mid_hold_break_cooldown_s=2.0 prevents rapid consecutive breaks
    now[0] = 11.6  # held=0.6s >= 0.35s, but 11.6 - 10.5 = 1.1s < 2.0s
    caster.maintain(perception([mob(3, x=20)], x=100, ts=11.6))
    assert caster.holding is True
    caster.release()

    # Visual facing mismatch: driver='left' but effective_facing='right' -> mob on left (x=20) triggers break
    drv2 = FacingDriver('left')
    caster2 = CastController(drv2, cfg, clock=lambda: now[0], wait=lambda _: False)
    now[0] = 20.0
    caster2.cast(perception([mob(1, x=20)], x=100, ts=20.0))  # rel=-80 in front of 'left' -> keeps 'left'
    assert caster2.holding is True and drv2.facing == 'left'
    now[0] = 20.5
    p_vis = perception([mob(1, x=20)], x=100, ts=20.5)
    p_vis['self'] = {'diag': {'facing': {'fused': 'right', 'key': 'left'}}}
    caster2.maintain(p_vis)
    assert caster2.holding is False and caster2.last_release_reason == 'kb_rear_danger'


def test_kb_rear_danger_with_real_ground_monitor_never_aborts_on_stale_timeout():
    from types import SimpleNamespace
    from src.combat.grounding import GroundMonitor

    cfg = _ice_cfg()
    cfg['combat']['knockback_facing']['turn_to_cast_ms'] = 80.0
    cfg['combat']['facing_tap_ms'] = 50.0
    now = [10.0]

    gm = GroundMonitor(cfg)

    def pose_at(t):
        return SimpleNamespace(ok=True, platform_id=15, rope_id=None, t=t, raw_y=0.0, x=100.0, feet_y=81.0, visual=True)

    # Settle GroundMonitor on platform 15 (visual_land_confirm_ms = 60ms)
    assert gm.update(pose_at(10.0), 10.0) is False
    now[0] = 10.10
    assert gm.update(pose_at(10.10), 10.10) is True

    def wait(dt):
        now[0] += dt
        return False

    drv = FacingDriver('right')
    caster = CastController(
        drv, cfg, clock=lambda: now[0], wait=wait,
        ground_guard=lambda: gm.update(pose_at(now[0]), now[0]),
    )

    # Start multi-hit hold at t=10.10
    assert caster.cast(perception([mob(1, x=180)], x=100, ts=10.10))['ok'] is True

    # Simulate 30Hz ticks until t=11.60 (held=1.50s >= 0.78s), then rear mob enters at x=20
    t = 10.10
    while t < 11.60:
        t += 1.0 / 30.0
        now[0] = t
        assert gm.update(pose_at(now[0]), now[0]) is True
        caster.maintain(perception([mob(1, x=180)], x=100, ts=now[0]))

    now[0] = 11.65
    gm.update(pose_at(now[0]), now[0])
    caster.maintain(perception([mob(2, x=20)], x=100, ts=now[0]))
    assert caster.holding is False and caster.last_release_reason == 'kb_rear_danger'

    # Keep ticking at 30Hz over 0.82s >> 0.50s stale_s; non-blocking wait keeps GroundMonitor fed and flips cleanly
    flipped = None
    for _ in range(50):
        now[0] += 1.0 / 30.0
        assert gm.update(pose_at(now[0]), now[0]) is True
        if not caster.ready(now[0]):
            continue
        res = caster.cast(perception([mob(2, x=20)], x=100, ts=now[0]))
        assert res.get('reason') != 'player_not_grounded'
        if res.get('ok'):
            flipped = res
            break
    assert flipped is not None
    assert flipped['kb_turn'] is True and flipped['kb_reason'] == 'avoid_collision'
    assert drv.facing == 'left'


def test_teleport_after_release_cancels_post_hold_recovery_tail():
    cfg = _ice_cfg()
    cfg['combat']['knockback_facing']['turn_cooldown_s'] = 0.0
    cfg['combat']['knockback_facing']['turn_after_teleport_ms'] = 165.0
    now = [10.0]

    class _TpDriver(FacingDriver):
        def __init__(self, facing='right'):
            super().__init__(facing)
            self.last_teleport_at = None

    def wait(dt):
        now[0] += dt
        return False

    drv = _TpDriver('right')
    caster = CastController(drv, cfg, clock=lambda: now[0], wait=wait)

    # Hold 1.5s then release at t=11.5 (would normally block until 12.32)
    caster.cast(perception([mob(1, x=150)], x=100))
    now[0] = 11.5
    caster.release()

    # Teleport at 11.85 >= 11.5 cancels cast recovery; at 11.95 pull_far is NOT skipped as post_hold_recovery
    drv.last_teleport_at = 11.85
    now[0] = 11.95
    res_w = caster.cast(perception([mob(1, x=285)], x=100))
    assert res_w == {'ok': False, 'reason': 'kb_turn_wait'}
    # Only waits until 11.85 + 0.165 = 12.015 (NOT 11.5 + 0.82 = 12.32)
    assert abs(caster.next_wakeup_at() - 12.015) < 1e-6

    now[0] = 12.02
    assert caster.ready() is True
    res = caster.cast(perception([mob(1, x=285)], x=100))
    assert res['ok'] and res['kb_turn'] is True and res['kb_reason'] == 'pull_far'
    assert drv.facing == 'left'
    caster.release()

    # Teleport strictly BEFORE release (13.0 < 14.5) must NOT clear post_hold_rem
    drv2 = _TpDriver('right')
    drv2.last_teleport_at = 13.0
    caster2 = CastController(drv2, cfg, clock=lambda: now[0], wait=wait)
    now[0] = 13.5
    caster2.cast(perception([mob(1, x=150)], x=100))
    now[0] = 14.5
    caster2.release()
    now[0] = 14.7
    res2 = caster2.cast(perception([mob(1, x=285)], x=100))
    assert res2['ok'] and res2['kb_turn'] is False and res2['kb_reason'] == 'post_hold_recovery'


def test_chained_short_hold_after_recovery_or_teleport_enforces_post_hold_tail():
    cfg = _ice_cfg()
    cfg['combat']['knockback_facing']['turn_cooldown_s'] = 0.0
    cfg['combat']['knockback_facing']['avoid_collision_cooldown_s'] = 0.0
    cfg['combat']['knockback_facing']['turn_after_teleport_ms'] = 100.0
    now = [10.0]

    class _TpDriver(FacingDriver):
        def __init__(self, facing='right'):
            super().__init__(facing)
            self.last_teleport_at = None

    def wait(dt):
        now[0] += dt
        return False

    # Case A: chained short hold (0.25s < 0.30s) pressed inside prior cast's 0.78s recovery
    drv = _TpDriver('right')
    caster = CastController(drv, cfg, clock=lambda: now[0], wait=wait)
    caster.cast(perception([mob(1, x=150)], x=100))
    now[0] = 11.5
    caster.release()
    now[0] = 11.65  # 0.15s < 0.78s recovery_s -> chained!
    caster.cast(perception([mob(1, x=150)], x=100))
    now[0] = 11.90  # _last_hold_s = 0.25s < 0.30s
    caster.release()
    now[0] = 12.10
    res_w = caster.cast(perception([mob(1, x=60)], x=100))
    assert res_w == {'ok': False, 'reason': 'kb_turn_wait'}
    assert abs(caster.next_wakeup_at() - 12.72) < 1e-6  # 11.90 + 0.82
    caster._repress_ready_at = 0.0
    caster.repress_ready_at = None
    assert caster.cast(perception([mob(1, x=285)], x=100))['kb_reason'] == 'post_hold_recovery'

    # Case B: short hold (0.22s < 0.30s) pressed right after teleport (< 0.35s)
    drv2 = _TpDriver('right')
    caster2 = CastController(drv2, cfg, clock=lambda: now[0], wait=wait)
    drv2.last_teleport_at = 20.0
    now[0] = 20.22  # 0.22s < 0.35s
    caster2.cast(perception([mob(1, x=150)], x=100))
    now[0] = 20.44  # _last_hold_s = 0.22s < 0.30s
    caster2.release()
    now[0] = 20.65
    res_w2 = caster2.cast(perception([mob(1, x=60)], x=100))
    assert res_w2 == {'ok': False, 'reason': 'kb_turn_wait'}
    assert abs(caster2.next_wakeup_at() - 21.26) < 1e-6  # 20.44 + 0.82

    # Case C: clean idle short hold (0.20s < 0.30s) without recent release or teleport does NOT wait 0.82s
    drv3 = _TpDriver('right')
    caster3 = CastController(drv3, cfg, clock=lambda: now[0], wait=wait)
    now[0] = 30.0
    caster3.cast(perception([mob(1, x=150)], x=100))
    now[0] = 30.20
    caster3.release()
    now[0] = 30.30
    res3 = caster3.cast(perception([mob(1, x=60)], x=100))
    assert res3['ok'] and res3['kb_turn'] is True and res3['kb_reason'] == 'avoid_collision'

    # Case D: 0.375s hold (>= post_hold_min_s=0.30s, just past mid_hold_break_min_s=0.35s) enforces 0.82s tail
    drv4 = _TpDriver('right')
    caster4 = CastController(drv4, cfg, clock=lambda: now[0], wait=wait)
    now[0] = 40.0
    caster4.cast(perception([mob(1, x=150)], x=100))
    now[0] = 40.375
    caster4.release()
    now[0] = 40.80
    res_w4 = caster4.cast(perception([mob(1, x=60)], x=100))
    assert res_w4 == {'ok': False, 'reason': 'kb_turn_wait'}
    assert abs(caster4.next_wakeup_at() - 41.195) < 1e-6  # 40.375 + 0.82


def test_humanize_right_skewed_samplers_for_post_hold_and_cooldowns():
    import random
    from src.input.humanize import HoldSampler

    cfg = _ice_cfg()
    cfg['combat']['knockback_facing']['turn_cooldown_s'] = 2.2
    cfg['combat']['knockback_facing']['avoid_collision_cooldown_s'] = 0.8
    now = [10.0]

    def wait(dt):
        now[0] += dt
        return False

    drv = FacingDriver('right')
    drv.holds = HoldSampler.from_cfg(cfg['input']['humanize'], rng=random.Random(42))
    caster = CastController(drv, cfg, clock=lambda: now[0], wait=wait)

    # 1) post_hold_turn_extra varies in [0.82, 1.00] across holds and stays cached for same released_at
    waits_until = []
    for idx in range(6):
        t_start = 10.0 + idx * 10.0
        now[0] = t_start
        caster.cast(perception([mob(1, x=150)], x=100))
        t_rel = t_start + 1.5
        now[0] = t_rel
        caster.release()
        now[0] = t_rel + 0.2
        assert caster.cast(perception([mob(1, x=60 if drv.facing == 'right' else 140)], x=100)) == {'ok': False, 'reason': 'kb_turn_wait'}
        w1 = caster.next_wakeup_at()
        caster.repress_ready_at = None
        caster._repress_ready_at = 0.0
        now[0] = t_rel + 0.3
        caster.cast(perception([mob(1, x=60 if drv.facing == 'right' else 140)], x=100))
        w2 = caster.next_wakeup_at()
        assert abs(w1 - w2) < 1e-9  # cached for same released_at
        waits_until.append(w1 - t_rel)
        assert 0.82 <= (w1 - t_rel) <= 1.00
        now[0] = w1 + 0.01
        assert caster.ready() is True
        caster.cast(perception([mob(1, x=60 if drv.facing == 'right' else 140)], x=100))
        caster.release()
    assert len({round(x, 4) for x in waits_until}) > 1

    # 2) Cooldowns sample from driver.holds and cache per anchor
    assert len(drv.holds.samples['post_hold_turn_extra']) == 6
    drv2 = FacingDriver('right')
    drv2.holds = HoldSampler.from_cfg(cfg['input']['humanize'], rng=random.Random(7))
    caster2 = CastController(drv2, cfg, clock=lambda: now[0], wait=wait)

    # Trigger pull_far turns to populate kb_turn_cooldown; trigger avoid_collision for kb_collision_cooldown
    for i in range(4):
        now[0] = 100.0 + i * 10.0
        caster2.cast(perception([mob(1, x=285 if drv2.facing == 'right' else -85)], x=100))
        # While in cooldown right after turn, anchor stays same -> single sample per turn anchor
        now[0] += 0.3
        caster2.cast(perception([mob(1, x=285 if drv2.facing == 'right' else -85)], x=100))
        caster2.cast(perception([mob(1, x=285 if drv2.facing == 'right' else -85)], x=100))
        caster2.release()
    assert 'kb_turn_cooldown' in drv2.holds.samples
    assert all(1900.0 <= v <= 3200.0 for v in drv2.holds.samples['kb_turn_cooldown'])

    now[0] = 200.0
    caster2.cast(perception([mob(1, x=60 if drv2.facing == 'right' else 140)], x=100))
    now[0] += 0.2
    caster2.cast(perception([mob(1, x=60 if drv2.facing == 'right' else 140)], x=100))
    caster2.cast(perception([mob(1, x=60 if drv2.facing == 'right' else 140)], x=100))
    assert 'kb_collision_cooldown' in drv2.holds.samples
    assert all(680.0 <= v <= 1250.0 for v in drv2.holds.samples['kb_collision_cooldown'])

    # Trigger two rear-collision breaks to verify mid_hold_break_cooldown
    now[0] = 300.0
    caster2.cast(perception([mob(1, x=150)], x=100))
    now[0] = 300.5
    caster2.maintain(perception([mob(2, x=60)], x=100))
    assert caster2.last_release_reason == 'kb_rear_danger'
    now[0] = 301.0
    caster2.cast(perception([mob(1, x=150)], x=100))
    now[0] = 301.5
    caster2.maintain(perception([mob(2, x=60)], x=100))  # blocked by mid_hold_break_cooldown
    caster2.maintain(perception([mob(2, x=60)], x=100))
    assert len(drv2.holds.samples['mid_hold_break_cooldown']) == 1
    assert 1800.0 <= drv2.holds.samples['mid_hold_break_cooldown'][0] <= 2900.0


def test_directional_needs_facing_skill_uses_unified_humanized_turn_path():
    import random
    from src.input.humanize import HoldSampler

    cfg = _ice_cfg()
    cfg['combat']['skill'] = 'front'
    cfg['skills']['front'] = dict(
        deepcopy(cfg['skills']['ice_strike']),
        key='attack',
        needs_facing=True,
        range={'lt': [0, -70], 'rb': [150, 84]},
        cast_recovery_ms=780,
    )
    now = [10.0]
    timeline = []

    class _DirDriver(FacingDriver):
        def __init__(self, facing='right'):
            super().__init__(facing)
            self.last_dir_key = None
            self.last_dir_up_at = None
            self.last_teleport_at = None

    def wait(dt):
        timeline.append(('wait', round(dt, 4)))
        now[0] += dt
        return False

    drv = _DirDriver('right')
    drv.holds = HoldSampler.from_cfg(cfg['input']['humanize'], rng=random.Random(11))
    drv.last_dir_key = 'right'
    drv.last_dir_up_at = 9.98  # opposite key released 20ms ago

    caster = CastController(drv, cfg, clock=lambda: now[0], wait=wait, skill_name='front')
    # Mob on left at x=40 -> needs_facing chooses 'left'
    res_w1 = caster.cast(perception([mob(1, x=40)], x=100))
    assert res_w1 == {'ok': False, 'reason': 'turn_wait'}
    assert 'turn_after_move' in drv.holds.samples
    assert now[0] < caster.next_wakeup_at()

    now[0] = caster.next_wakeup_at() + 0.001
    assert caster.ready() is True
    res1 = caster.cast(perception([mob(1, x=40)], x=100))
    assert res1['ok'] and drv.facing == 'left'
    assert len(drv.holds.samples['facing']) == 1
    assert len(drv.holds.samples['turn_to_cast']) == 1

    # Hold 1.5s then release at +1.5s, then teleport at +0.2s clears post_hold_rem and uses turn_after_teleport
    t_rel = now[0] + 1.5
    now[0] = t_rel
    caster.release()
    drv.last_teleport_at = t_rel + 0.2
    now[0] = t_rel + 0.25
    # Need to turn right for mob at x=160
    res_w2 = caster.cast(perception([mob(1, x=160)], x=100))
    assert res_w2 == {'ok': False, 'reason': 'turn_wait'}
    assert 'turn_after_teleport' in drv.holds.samples
    assert 'post_hold_turn_extra' not in drv.holds.samples  # cleared by teleport!
    assert caster.next_wakeup_at() < t_rel + 0.82

    # Without teleport after long hold, post_hold_turn_extra tail is enforced
    now[0] = caster.next_wakeup_at() + 0.001
    assert caster.cast(perception([mob(1, x=160)], x=100))['ok']
    t_rel2 = now[0] + 1.5
    now[0] = t_rel2
    caster.release()
    now[0] = t_rel2 + 0.2
    res_w3 = caster.cast(perception([mob(1, x=40)], x=100))
    assert res_w3 == {'ok': False, 'reason': 'turn_wait'}
    assert 'post_hold_turn_extra' in drv.holds.samples
    assert caster.next_wakeup_at() >= t_rel2 + 0.82


def test_kb_rear_danger_respects_collision_cooldown_and_queues_turn_wait():
    cfg = _ice_cfg()
    now = [10.0]

    # 1) Without post-hold tail (safe_s=0.0): maintain() must not break when turn_at < avoid_collision_cooldown_s
    cfg_no_tail = deepcopy(cfg)
    cfg_no_tail['combat']['knockback_facing']['post_hold_turn_safe_s'] = 0.0
    cfg_no_tail['combat']['knockback_facing']['avoid_collision_cooldown_s'] = 0.8
    drv1 = FacingDriver('right')
    caster1 = CastController(drv1, cfg_no_tail, clock=lambda: now[0], wait=lambda _: False)
    assert caster1.cast(perception([mob(1, x=285)], x=100, ts=10.0))['kb_turn'] is True  # _last_kb_turn_at = 10.0
    now[0] = 10.5  # held=0.50s >= 0.35s, but 10.5 - 10.0 = 0.50s < 0.8s -> do NOT break
    caster1.maintain(perception([mob(2, x=180)], x=100, ts=10.5))
    assert caster1.holding is True
    now[0] = 10.81  # 10.81 - 10.0 >= 0.8s -> now break succeeds
    caster1.maintain(perception([mob(2, x=180)], x=100, ts=10.81))
    assert caster1.holding is False and caster1.last_release_reason == 'kb_rear_danger'

    # 2) With 0.82s tail and 2.0s avoid_collision_cooldown_s: hold breaks only once (now + 0.82 - turn_at) >= 2.0s
    cfg_long_cd = deepcopy(cfg)
    cfg_long_cd['combat']['knockback_facing']['avoid_collision_cooldown_s'] = 2.0
    drv2 = FacingDriver('right')
    caster2 = CastController(drv2, cfg_long_cd, clock=lambda: now[0], wait=lambda _: False)
    now[0] = 20.0
    assert caster2.cast(perception([mob(1, x=285)], x=100, ts=20.0))['kb_turn'] is True  # _last_kb_turn_at = 20.0
    now[0] = 21.0  # turn_at = 21.0 + 0.82 = 21.82 (< 22.0) -> still blocked
    caster2.maintain(perception([mob(2, x=180)], x=100, ts=21.0))
    assert caster2.holding is True
    now[0] = 21.2  # turn_at = 21.2 + 0.82 = 22.02 (>= 22.0) -> breaks cleanly
    caster2.maintain(perception([mob(2, x=180)], x=100, ts=21.2))
    assert caster2.holding is False and caster2.last_release_reason == 'kb_rear_danger'

    # 3) 30Hz recast right after kb_rear_danger while raw now < cooldown, but post_hold tail passes cooldown:
    #    must queue kb_turn_wait (NOT reject with kb_reason='cooldown') and flip cleanly at 31.32.
    import random
    from src.input.humanize import HoldSampler
    cfg_hz = deepcopy(cfg)
    cfg_hz['input']['humanize']['holds_ms']['kb_collision_cooldown'] = [1050, 1050, 1050]
    cfg_hz['input']['humanize']['holds_ms']['post_hold_turn_extra'] = [40, 40, 40]
    drv3 = FacingDriver('right')
    drv3.holds = HoldSampler.from_cfg(cfg_hz['input']['humanize'], rng=random.Random(1))
    caster3 = CastController(drv3, cfg_hz, clock=lambda: now[0], wait=lambda _: False)
    now[0] = 30.0
    assert caster3.cast(perception([mob(1, x=285)], x=100, ts=30.0))['kb_turn'] is True  # _last_kb_turn_at = 30.0
    now[0] = 30.5  # held=0.50s, turn_at >= 30.5 + 0.82 = 31.32 >= 31.05 -> breaks
    caster3.maintain(perception([mob(2, x=180)], x=100, ts=30.5))
    assert caster3.holding is False and caster3.last_release_reason == 'kb_rear_danger'
    # Immediately next tick at 30.62 (< 31.05 cooldown): must return kb_turn_wait with wakeup at 31.32
    now[0] = 30.62
    res_w = caster3.cast(perception([mob(2, x=180)], x=100, ts=30.62))
    assert res_w == {'ok': False, 'reason': 'kb_turn_wait'}
    assert abs(caster3.next_wakeup_at() - 31.32) < 1e-6
    now[0] = 31.32
    assert caster3.ready() is True
    res_flip = caster3.cast(perception([mob(2, x=180)], x=100, ts=31.32))
    assert res_flip['ok'] and res_flip['kb_turn'] is True and res_flip['kb_reason'] == 'avoid_collision'
    assert drv3.facing == 'right'

