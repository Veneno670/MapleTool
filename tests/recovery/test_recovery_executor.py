"""06B §8：脱困执行器只调用现有 motion/driver 接口，结束时一律松键。"""

from types import SimpleNamespace

import pytest

from src.recovery.contract import RecoveryCommand
from src.recovery.executor import run
from src.topology.model import Edge, Foothold, LadderRope, Platform, TopologyGraph
from tests.combat.test_combat import Driver


def graph():
    platforms = {i: Platform(i, [Foothold(i, 0, 0, 0, i*100, 1000, i*100, 0, 0)]) for i in (1, 2, 3)}
    edges = [Edge(1, 1, 2, 'jump', 'right', (0, 100), (0, 100), 1),
             Edge(2, 2, 1, 'down_jump', 'down', (400, 600), (400, 600), 1),
             Edge(3, 2, 3, 'walk_off', 'right', (990, 1000), (990, 1000), 1)]
    ropes = [LadderRope(7, 500., 120., 290., False, True)]
    return TopologyGraph('t', platforms, ropes, [], edges)


class Motion:
    def __init__(self, pose):
        self.graph = graph()
        self.pose = pose
        self.walk_speed = 120.
        self.p = SimpleNamespace(edge_margin=20., settle_ms=0., climb_timeout=2.)
        self.executed = []
        self.landing = 2

    def _pose(self):
        return self.pose

    def wait_landing(self, timeout=None, exclude=None):
        return self.landing

    def execute(self, edge):
        self.executed.append(edge.id)
        return SimpleNamespace(ok=True, landed=edge.target, reason='')


def core(pose):
    driver = Driver()
    navigated = []
    navigator = SimpleNamespace(navigate=lambda pid, x=None: navigated.append((pid, x)) or
                                SimpleNamespace(ok=True, reason='', final_platform=pid))
    return SimpleNamespace(motion=Motion(pose), driver=driver, navigator=navigator, navigated=navigated)


def pose(x=500., platform=2, rope=None, feet=200.):
    return SimpleNamespace(ok=True, t=1., x=x, feet_y=feet, platform_id=platform, rope_id=rope)


def test_step_back_respects_the_platform_edge():
    waits = []
    c = core(pose(x=500.))
    result = run(c, RecoveryCommand('step_back', 2, 500., (('direction', 'left'), ('ms', 400))), waits.append)
    assert result['ok'] and c.driver.downs == ['left'] and waits[0] == pytest.approx(.4)
    assert not c.driver.active
    near_edge = core(pose(x=15.))
    result = run(near_edge, RecoveryCommand('step_back', 2, 15., (('direction', 'left'),)), lambda s: None)
    assert not result['ok'] and result['reason'] == 'no_room' and near_edge.driver.downs == []


def test_hop_taps_jump_and_waits_for_landing():
    c = core(pose())
    result = run(c, RecoveryCommand('hop', 2, 500., (('direction', 'right'), ('ms', 80))), lambda s: None)
    assert result == {'ok': True, 'reason': '', 'landed': 2}
    assert c.driver.downs == ['right', 'jump'] and not c.driver.active


def test_descend_picks_a_descent_edge_that_reaches_the_goal_then_navigates():
    c = core(pose(x=500.))
    result = run(c, RecoveryCommand('descend', 1, 300., (('then', 'navigate'),)), lambda s: None)
    assert result['ok'] and c.motion.executed == [2] and c.navigated == [(1, 300.)]
    none = core(pose(platform=1))
    result = run(none, RecoveryCommand('descend', 2, 300.), lambda s: None)
    assert not result['ok'] and result['reason'] == 'no_descent_edge'


def test_rope_exit_climbs_towards_an_exit_and_slide_holds_down():
    c = core(pose(platform=None, rope=7, feet=200.))
    result = run(c, RecoveryCommand('rope_exit', None, None), lambda s: None)
    assert result['ok'] and c.driver.downs == ['up'] and not c.driver.active
    c = core(pose(platform=None, rope=7))
    assert run(c, RecoveryCommand('rope_slide', None, None), lambda s: None)['ok']
    assert c.driver.downs == ['down'] and not c.driver.active


def test_driver_is_released_even_when_the_action_is_interrupted():
    c = core(pose())

    def abort(seconds):
        raise RuntimeError('急停')

    with pytest.raises(RuntimeError):
        run(c, RecoveryCommand('step_back', 2, 500., (('direction', 'right'),)), abort)
    assert not c.driver.active


def test_hop_and_rope_side_jump_respect_humanize_lead_timers():
    import random
    from src.input.humanize import HoldSampler
    c = core(pose())
    c.driver.holds = HoldSampler({'pre_run': [20, 32, 55], 'recovery_hop': [60, 85, 145]}, rng=random.Random(1))
    waits = []
    res = run(c, RecoveryCommand('hop', 2, 500., (('direction', 'right'), ('ms', 80))), waits.append)
    assert res['ok'] and len(waits) == 2
    assert 0.020 <= waits[0] <= 0.055 and 0.060 <= waits[1] <= 0.145

    c2 = core(pose(platform=None, rope=7, feet=200.))
    c2.driver.holds = HoldSampler({'teleport_lead': [15, 25, 45], 'rope_side_jump': [65, 88, 145]}, rng=random.Random(2))
    waits2 = []
    res2 = run(c2, RecoveryCommand('rope_side_jump', 2, 500.), waits2.append)
    assert res2['ok'] and len(waits2) == 2
    assert 0.015 <= waits2[0] <= 0.045 and 0.065 <= waits2[1] <= 0.145
