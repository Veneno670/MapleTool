"""M5 离线合成回放；不会向真实游戏发送按键。"""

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
                world_bbox=(x - 10, pid * 100 - 30, 20, 30), platform_id=pid,
                fresh=fresh, in_range=in_range, action=action)


def self_state(feet=None, position=None, evidence='strong', world=(100., 100.)):
    """人物识别快照（06A §5.2 的键）。"""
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
    return dict(timestamp=ts, stale=False, pose=dict(ok=True, x=x, feet_y=pid * 100,
                                                     platform=pid, rope=None),
                mobs=list(mobs), self=self_state(feet, world=(x, pid * 100)), error='')


def test_rope_safety_does_not_add_unrelated_far_away_standpoints():
    from src.combat.approach import rope_safe_positions
    from src.topology.model import LadderRope
    g = graph()
    g.ropes.append(LadderRope(6, 100, 100, 200, False, True))
    assert rope_safe_positions([400, 480, 560], g.platforms[1], g, load_config()) == [400, 480, 560]


class Clock:
    def __init__(self):
        self.t = 0.

    def __call__(self):
        return self.t


class Driver:
    facing = 'right'

    def __init__(self):
        self.downs = []
        self.active = set()

    def key_down(self, key):
        self.downs.append(key)
        self.active.add(key)

    def key_up(self, key):
        self.active.discard(key)

    def release_all(self):
        self.active.clear()


@pytest.mark.parametrize('pose_patch', [dict(platform=None, rope=6), dict(platform=1, rope=6),
                                        dict(platform=None, rope=None)])
def test_cast_rejects_rope_and_airborne_pose(pose_patch):
    from src.combat.cast import CastController
    driver = Driver()
    p = perception([mob()])
    p['pose'].update(pose_patch)
    result = CastController(driver, load_config()).cast(p)
    assert not result['ok'] and result['reason'] == 'player_not_grounded'
    assert driver.downs == []


def caster():
    from src.combat.cast import CastController
    clock = Clock()
    driver = Driver()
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
    cfg = load_config()
    cfg['combat']['cooldown_ms'] = 100
    cfg['skills']['thunderbolt']['cast_interval_ms'] = 650
    c = CastController(Driver(), cfg)
    assert c.interval_s == .650


def test_cast_caps_candidates_at_six_and_excludes_death():
    c, _, _ = caster()
    result = c.cast(perception([mob(i, 100 + i) for i in range(1, 11)] + [mob(99, action='die1')]))
    assert len(result['track_ids']) == 6 and 99 not in result['track_ids']


def test_cast_does_not_press_without_live_in_range_target():
    c, _, d = caster()
    assert not c.cast(perception([mob(in_range=False), mob(2, action='die1')]))['ok']
    assert d.downs == []
