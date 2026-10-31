"""爬绳卡住判定（10-31 基线：P21→P17 爬梯 3 成功 5/10）：挂在梯子底部被当成站在 P21、
抓住了绳却因第一帧还在腾空被判没抓住、绳上不动要等满总超时。"""
from types import SimpleNamespace as NS

import pytest

from src.motion.controller import MotionAborted
from src.world.localizer import Pose
from tests.motion.test_running_takeoff import scene
from tests.world.test_wall_end_slack import localizer  # noqa: F401  (pytest fixture)

ROPE = NS(id=3, x=438, y1=-515, y2=-165)


def test_hanging_at_ladder_bottom_is_not_kept_on_the_platform(localizer):
    p21 = localizer.graph.platforms[21]            # 表面 -157；梯子 3 在 x=438
    # 基线实测：挂在梯子底部，脚底比 P21 高约 30px（粘滞容差 32 以内）
    assert localizer._sticky(p21, 437, 437, -187) is None
    assert localizer._near_rope(437, -187).id == 3
    # 站在梯子旁的正常量化抖动（≤16）照旧保持在平台上
    assert localizer._sticky(p21, 437, 437, -170) is p21
    # 离绳远的地方，同样高出 30px 仍按原来的粘滞规则保持（斜坡抖动，F13）
    assert localizer._sticky(p21, 700, 700, -187) is p21


def _motion(frames):
    """frames: [(t, raw_y, platform_id, rope_id)]，按时钟取最近一帧。"""
    _, motion, _, _ = scene(20.)
    clock = [0.]
    motion.clock = lambda: clock[0]
    motion.sleep = lambda dt: clock.__setitem__(0, clock[0] + dt)
    events = []
    motion.driver.add_listener(lambda key, down, ts: events.append((key, down, clock[0])))

    def pose():
        t, y, pid, rid = [f for f in frames if f[0] <= clock[0] + 1e-9][-1]
        return Pose(True, '', clock[0], ROPE.x, y, ROPE.x, y + 35, pid, rid)
    motion.get_pose = pose
    return motion, clock, events


def test_grab_counts_when_the_rope_reading_arrives_after_a_lagging_frame():
    # 基线：松方向那一刻还读到源平台（腾空中），0.1s 后才读到绳
    motion, clock, _ = _motion([(0., -224, 21, None), (.1, -240, None, 3)])
    assert motion._on_rope_steady(ROPE, .3)
    assert .38 <= clock[0] <= .5


def test_no_rope_reading_within_the_settle_window_is_a_miss():
    motion, clock, _ = _motion([(0., -192, 21, None)])
    assert not motion._on_rope_steady(ROPE, .3)
    assert clock[0] < .5


def test_climb_without_progress_represses_once_then_aborts():
    motion, clock, events = _motion([(0., -240, None, 3)])
    motion.driver.key_down('up')
    with pytest.raises(MotionAborted, match='没有进展'):
        motion._hold_until_platform('up', ROPE, 17)
    ups = [e for e in events if e[0] == 'up']
    assert [e[1] for e in ups] == [True, False, True, False]    # 按 → 松 → 重按 → 松
    assert 3. <= clock[0] <= 3.5                                # 不必等满总超时（绳长/爬速 + 8s）
    assert not motion.driver.active


def test_steady_climb_is_not_treated_as_stalled():
    frames = [(i * .15, -240 - 16 * i, None, 3) for i in range(18)] + [(2.7, -547, 17, None)]
    motion, clock, events = _motion(frames)
    motion.driver.key_down('up')
    motion._can_walk = lambda: True
    assert motion._hold_until_platform('up', ROPE, 17) == 17
    assert [e[1] for e in events if e[0] == 'up'] == [True, False]
