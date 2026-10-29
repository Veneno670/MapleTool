"""M5 离线合成回放；不会向真实游戏发送按键。"""
import json
from types import SimpleNamespace

import pytest

from src.common.config import load_config
from src.topology.model import Edge, Foothold, Platform, TopologyGraph


def graph():
    platforms = {i: Platform(i, [Foothold(i, 0, 0, 0, i * 100, 1000, i * 100, 0, 0)])
                 for i in (1, 2, 3)}
    edges = [Edge(1, 1, 2, 'jump', 'right', (0, 100), (0, 100), 1),
             Edge(2, 2, 1, 'down_jump', 'down', (0, 100), (0, 100), 1)]
    return TopologyGraph('test', platforms, [], [], edges)


def mob(i=1, x=100, pid=1, fresh=True, in_range=True, action='stand'):
    return dict(track_id=i, mob_id='0100101', world=(x, pid * 100),
                world_bbox=(x-10, pid*100-30, 20, 30), platform_id=pid,
                fresh=fresh, in_range=in_range, action=action)


def self_state(feet=None, position=None, evidence='strong', world=(100., 100.)):
    """人物识别快照（06A §5.2 的键）。

    默认 position='unusable'（未给出脚底）：与旧夹具“没有玩家脚底 → 没有视野矩形”等价。
    需要视野/遮挡计算的用例显式给出 feet 或 position；world 是与脚底屏幕坐标同一帧的世界坐标。
    """
    if position is None:
        position = 'unusable' if feet is None else 'visual'
    usable = position != 'unusable'
    return dict(identity='locked' if usable else 'unknown', seen=position == 'visual',
                evidence=evidence if position == 'visual' else 'none', position=position,
                feet_screen=list(feet) if usable else None,
                feet_world=list(world) if usable else None,
                error_screen=[0., 0.] if usable else None,
                nametag_box=None, body_box=None, last_seen_ts=None, last_strong_ts=None,
                reason='tracked_strong' if usable else 'no_strong_evidence')


def perception(mobs=(), pid=1, x=100, ts=0, feet=None):
    return dict(timestamp=ts, stale=False, pose=dict(ok=True, x=x, feet_y=pid*100,
                                                  platform=pid, rope=None),
                mobs=list(mobs), self=self_state(feet, world=(x, pid*100)), error='')


def selector():
    from src.combat.targeting import TargetSelector
    return TargetSelector(graph(), load_config())


@pytest.mark.parametrize('case', range(10))
def test_target_selection_ten_mob_scenes(case):
    # 删除范围优先或可达性过滤会使这十组独立场景失败。
    mobs = [mob(i, x=200+i*10, fresh=i != 2, in_range=i == case+20) for i in range(1, 11)]
    mobs[4] = mob(5, x=101, pid=3, in_range=False)
    mobs[5] = mob(6, x=100+case, in_range=True)
    mobs[6] = mob(7, x=100, action='die1')
    chosen = selector().select(perception(mobs), 0)
    assert chosen.track_id == 6


def test_nearest_reachable_outside_target():
    chosen = selector().select(perception([mob(1, 105, 3, in_range=False),
                                          mob(2, 140, in_range=False),
                                          mob(3, 350, 2, in_range=False)]), 0)
    assert chosen.track_id == 2


def test_outside_target_prefers_reachable_dense_group_before_isolated_nearest():
    # 范围内立即施法；必须走位时按计划 §5.4 优先六只密集群。
    mobs = [mob(1, 300, in_range=False)] + [mob(i, 680+i*10, in_range=False) for i in range(2, 9)]
    chosen = selector().select(perception(mobs), 0)
    assert chosen.track_id == 2


def test_no_world_coordinates_cannot_be_selected():
    m = mob(); m['world'] = None
    assert selector().select(perception([m]), 0) is None


def test_invalid_coordinates_cannot_be_selected():
    m = mob(); m['world'] = (float('nan'), 1)
    assert selector().select(perception([m]), 0) is None


def test_stale_snapshot_has_no_targets():
    p = perception([mob()]); p['stale'] = True
    assert selector().select(p, 0) is None


def test_recent_attack_suppression_expires():
    s = selector(); s.mark_attacked([1], 0)
    s.cfg['combat']['attack_mode'] = 'tap'
    assert s.select(perception([mob()]), .499) is None
    assert s.select(perception([mob()]), .5).track_id == 1


def test_three_failures_blacklist_for_sixty_seconds():
    s = selector()
    for _ in range(3): s.mark_failed(1, 0)
    assert s.select(perception([mob()]), 59.99) is None
    assert s.select(perception([mob()]), 60).track_id == 1


def test_same_platform_approach_uses_walk():
    from src.combat.approach import plan_approach
    cfg = load_config(); s = selector(); p = perception([mob(x=400, in_range=False)])
    a = plan_approach(p, s.select(p, 0), s.graph, cfg)
    assert a.kind == 'walk' and a.platform_id == 1
    assert abs(a.x - 400) <= 80


def test_cross_platform_approach_uses_navigation():
    from src.combat.approach import plan_approach
    s = selector(); p = perception([mob(x=400, pid=2, in_range=False)])
    a = plan_approach(p, s.select(p, 0), s.graph, load_config())
    assert a.kind == 'navigate' and a.platform_id == 2


def test_attack_steps_away_from_rope_top_before_stopping_to_cast():
    from src.combat.fsm import CombatFSM
    from src.topology.model import LadderRope
    g = graph(); g.ropes.append(LadderRope(6, 100, 100, 200, False, True))
    fsm = CombatFSM(g, load_config()); p = perception([mob(x=200)])
    fsm.update(p, 0); action = fsm.get_action()
    assert action.kind == 'walk' and action.platform_id == 1
    assert abs(action.x-100) >= 30
    p['pose']['x'] = action.x
    fsm.complete_action({'ok': True}, .5); fsm.update(p, .6)
    assert fsm.get_action().kind == 'cast'


def test_approach_does_not_stop_at_rope_top_when_target_enters_range():
    from src.combat.fsm import CombatFSM, CombatState
    from src.topology.model import LadderRope
    g = graph(); g.ropes.append(LadderRope(6, 100, 100, 200, False, True))
    fsm = CombatFSM(g, load_config()); p = perception([mob(x=400, in_range=False)])
    fsm.update(p, 0); assert fsm.get_action().kind == 'walk'
    p['mobs'][0]['in_range'] = True
    fsm.update(p, .2)
    assert fsm.state == CombatState.APPROACH and fsm.get_action() is None


def test_rope_safety_does_not_add_unrelated_far_away_standpoints():
    from src.combat.approach import rope_safe_positions
    from src.topology.model import LadderRope
    g = graph(); g.ropes.append(LadderRope(6, 100, 100, 200, False, True))
    assert rope_safe_positions([400, 480, 560], g.platforms[1], g, load_config()) == [400, 480, 560]


class Clock:
    def __init__(self): self.t = 0.
    def __call__(self): return self.t


class Driver:
    facing = 'right'
    def __init__(self): self.downs = []; self.active = set()
    def key_down(self, key): self.downs.append(key); self.active.add(key)
    def key_up(self, key): self.active.discard(key)
    def release_all(self): self.active.clear()


@pytest.mark.parametrize('pose_patch', [dict(platform=None, rope=6), dict(platform=1, rope=6),
                                       dict(platform=None, rope=None)])
def test_cast_rejects_rope_and_airborne_pose(pose_patch):
    from src.combat.cast import CastController
    driver = Driver(); p = perception([mob()]); p['pose'].update(pose_patch)
    result = CastController(driver, load_config()).cast(p)
    assert not result['ok'] and result['reason'] == 'player_not_grounded'
    assert driver.downs == []


def test_approach_does_not_cancel_navigation_when_climbing_through_attack_range():
    from src.combat.fsm import CombatFSM, CombatState
    fsm = CombatFSM(graph(), load_config())
    p = perception([mob(x=400, pid=2, in_range=False)])
    fsm.update(p, 0); assert fsm.get_action().kind == 'navigate'
    p['pose'].update(platform=None, rope=6, feet_y=160)
    p['mobs'][0]['in_range'] = True
    fsm.update(p, 1)
    assert fsm.state == CombatState.APPROACH
    assert fsm.get_action() is None and fsm.stats.failed_approaches == 0
    p['pose'].update(platform=2, rope=None, feet_y=200)
    fsm.update(p, 2)
    assert fsm.state == CombatState.ATTACK and fsm.get_action().kind == 'cancel'


def caster():
    from src.combat.cast import CastController
    clock = Clock(); driver = Driver()
    c = CastController(driver, load_config(), clock=clock, wait=lambda _: False)
    return c, clock, driver


def test_cast_twenty_intervals_obey_cooldown():
    c, clock, driver = caster()
    c.cfg['combat']['attack_mode'] = 'tap'
    for i in range(20):
        clock.t = i * .9
        assert c.cast(perception([mob()]))['ok']
        clock.t += c.interval_s - .001
        assert not c.cast(perception([mob()]))['ok']
    assert driver.downs == ['attack'] * 20


def test_cast_interval_configuration_cannot_weaken_skill_limit():
    from src.combat.cast import CastController
    cfg = load_config(); cfg['combat']['cooldown_ms'] = 100
    cfg['skills']['thunderbolt']['cast_interval_ms'] = 650
    c = CastController(Driver(), cfg)
    assert c.interval_s == .650


def test_cast_caps_candidates_at_six_and_excludes_death():
    c, _, _ = caster()
    result = c.cast(perception([mob(i, 100+i) for i in range(1, 11)] + [mob(99, action='die1')]))
    assert len(result['track_ids']) == 6 and 99 not in result['track_ids']


def test_cast_does_not_press_without_live_in_range_target():
    c, _, d = caster()
    assert not c.cast(perception([mob(in_range=False), mob(2, action='die1')]))['ok']
    assert d.downs == []


def fsm():
    from src.combat.fsm import CombatFSM
    return CombatFSM(graph(), load_config())


def test_fsm_in_range_reacts_within_one_tick():
    f = fsm(); f.update(perception([mob()]), 0)
    assert f.state.value == 'attack'
    assert f.get_action().kind == 'cast'


def test_new_in_range_target_bypasses_empty_retry_delay():
    f = fsm(); f.update(perception(), 0)
    f.update(perception([mob()]), .2)
    assert f.get_action().kind == 'cast'


def test_missing_pursuit_target_yields_to_new_in_range_mob():
    f = fsm(); f.update(perception([mob(x=500, in_range=False)]), 0); f.get_action()
    f.update(perception([mob(2)]), .2)
    assert f.get_action().kind == 'cancel'
    assert f.state.value == 'attack' and f.target.track_id == 2
    f.complete_action({'ok': False, 'reason': 'cancelled'}, .3)
    f.update(perception([mob(2)]), .4)
    assert f.get_action().kind == 'cast'


def test_range_entry_records_one_approach_duration():
    f = fsm(); f.update(perception([mob(x=500, in_range=False)]), 0); f.get_action()
    f.update(perception([mob()]), 1.)
    assert f.get_action().kind == 'cancel'
    f.complete_action({'ok': False, 'reason': 'cancelled'}, 1.1)
    f.update(perception([mob()]), 1.2)
    assert f.stats.avg_approach_time_s == 1.
    assert len(f.approach_times) == 1


def test_fsm_cooldown_does_not_approach_new_target():
    f = fsm(); f.update(perception([mob()]), 0); f.get_action()
    f.complete_action({'ok': True, 'cast_time': 0, 'track_ids': [1]}, 0)
    f.update(perception([mob(2, 500, in_range=False)]), f.interval_s - .001)
    assert f.state.value == 'cooldown' and f.get_action() is None
    f.update(perception([mob(2, 500, in_range=False)]), f.interval_s)
    assert f.get_action().kind == 'walk'


def test_fsm_stale_death_aborts_approach():
    f = fsm(); f.update(perception([mob(x=500, in_range=False)]), 0); f.get_action()
    f.update(perception([mob(x=500, action='die1')]), .2)
    assert f.state.value == 'failed' and f.get_action().kind == 'cancel'


def test_fsm_lost_target_timeout():
    f = fsm(); f.update(perception([mob(x=500, in_range=False)]), 0); f.get_action()
    f.update(perception(), 1.9)
    assert f.state.value == 'approach'
    f.update(perception(), 2.)
    assert f.state.value == 'failed'


def test_fsm_approach_timeout():
    f = fsm(); p = perception([mob(x=500, in_range=False)])
    f.update(p, 0); f.get_action(); f.update(p, 15.)
    assert f.state.value == 'failed'


def test_fsm_tracks_platform_change_and_replans():
    f = fsm(); f.update(perception([mob(x=500, in_range=False)]), 0); f.get_action()
    f.update(perception([mob(x=500, pid=2, in_range=False)]), .2)
    assert f.get_action().kind == 'cancel'
    f.complete_action({'ok': False, 'reason': 'cancelled'}, .3)
    f.update(perception([mob(x=500, pid=2, in_range=False)]), .4)
    assert f.get_action().kind == 'navigate'


def test_patrol_density_route_and_cache(tmp_path):
    from src.combat.patrol.dynamic import build_route
    doc = dict(life=[dict(type='m', x=200, cy=100, fh=1),
                     dict(type='m', x=200, cy=200, fh=2),
                     dict(type='m', x=300, cy=200, fh=2),
                     dict(type='n', x=300, cy=300, fh=3)])
    r = build_route(doc, graph(), load_config(), tmp_path/'patrol_routes.json')
    assert [p.platform_id for p in r] == [2, 1]
    assert json.loads((tmp_path/'patrol_routes.json').read_text())['map_id'] == 'test'


def patrol():
    from src.combat.patrol.dynamic import PatrolPoint, PlatformPatrolFSM
    return PlatformPatrolFSM([PatrolPoint(1, 200, 2), PatrolPoint(2, 200, 1)], load_config())


def test_patrol_clears_at_five_seconds():
    p = patrol(); p.update(perception(), 0)
    p.update(perception(), 4.999); assert p.state.value == 'combat'
    p.update(perception(), 5.); assert p.state.value == 'move_next'
    assert p.get_action().platform_id == 2


def test_patrol_fresh_mob_resets_empty_timer():
    p = patrol(); p.update(perception(), 0); p.update(perception([mob()]), 4.)
    p.update(perception(), 8.99); assert p.state.value == 'combat'
    p.update(perception(), 9.); assert p.state.value == 'move_next'


def test_patrol_death_does_not_extend_dwell():
    p = patrol(); p.update(perception(), 0)
    p.update(perception([mob(action='die1')]), 5.)
    assert p.state.value == 'move_next'


def test_empty_lap_waits_for_spawn():
    p = patrol(); p.update(perception(), 0); p.update(perception(), 5.); p.get_action()
    p.complete_action({'ok': True}, 5.)
    p.update(perception(pid=2), 10.); p.get_action()
    p.complete_action({'ok': True}, 10.)
    assert p.state.value == 'wait_spawn'
    p.update(perception(), 19.99); assert p.state.value == 'wait_spawn'
    p.update(perception(), 20.); assert p.state.value == 'combat'


def test_patrol_skips_three_failed_navigation_attempts():
    p = patrol(); p.update(perception(), 0); p.update(perception(), 5.)
    for i in range(3):
        p.get_action(); p.complete_action({'ok': False}, 5.+i)
    assert 2 in p.skipped
