"""跌落回位重做 阶段 0：动作标注与掉台回位度量（只记录，不参与决策）。"""
import time

import pytest

from src.combat.return_metrics import ReturnMeter
from src.common.activity import Activity, doing


def test_activity_reports_innermost_two_levels_and_swap_stays_in_its_level():
    activity = Activity()
    assert activity.current() is None
    with activity.doing('navigate'):
        with activity.doing('edge:jump'):
            activity.swap('takeoff_align')
            with activity.doing('wait_still'):
                assert activity.current() == 'takeoff_align/wait_still'
            activity.swap('airborne')
            assert activity.current() == 'navigate/airborne'
        assert activity.current() == 'navigate'
    assert activity.current() is None
    with doing(None, 'ignored'):        # 测试替身没有标注对象
        pass


def _run(meter, rows, anchor=18):
    out = []
    for t, platform, keys, label in rows:
        event = meter.update(t, anchor_platform=anchor, platform=platform, x=100., keys=keys, label=label,
                             plan=lambda p, x: 12.4)
        if event:
            out.append(event)
    return out


def test_episode_starts_after_stable_off_anchor_and_splits_time_by_label_and_keys():
    meter = ReturnMeter()
    rows = [(0., 18, False, 'combat'), (.2, None, True, 'combat'),          # 空中读不到平台
            (.4, 28, False, 'combat'), (.6, 28, False, 'combat'), (.8, 28, False, 'recovery_wait')]
    assert _run(meter, rows) == [] and meter.active['first_platform'] == 28
    assert meter.active['planned_s'] == 12.4
    meter.observe_event({'kind': 'recovery_clear_end', 'elapsed_s': 1.5})
    meter.observe_event({'kind': 'action_result', 'motion_steps': [
        {'from': 28, 'to': 24, 'action': 'jump', 'ok': True, 'elapsed': 5.4, 'samples': [1, 2]}]})
    rows = [(1.0, 28, True, 'takeoff_align/walk'), (1.5, None, True, 'navigate/airborne'),
            (2.0, 24, False, 'edge:jump/land_confirm'), (2.5, 24, False, 'recovery_check'),
            (3.0, 18, True, 'walk'), (3.2, 18, False, 'walk'), (3.4, 18, False, 'combat')]
    assert _run(meter, rows) == [] and meter.active is None     # 已站回：等导航动作的结果补全每一跳
    meter.observe_event({'kind': 'action_result', 'motion_steps': [
        {'from': 24, 'to': 18, 'action': 'jump', 'ok': True, 'elapsed': 1.1}]})
    (event,) = _run(meter, [(3.6, 18, False, 'combat')])
    assert event['kind'] == 'return_episode' and event['returned'] and event['end_reason'] == 'returned'
    assert event['path'] == [28, 24, 18] and event['started_at'] == .4
    assert event['duration_s'] == 2.6            # 离开（P28 站稳起点 0.4s）到 P18 站稳起点 3.0s
    assert event['hops'] == [{'from': 28, 'to': 24, 'action': 'jump', 'dir': None, 'ok': True,
                              'landed': None, 'reason': None, 'elapsed': 5.4},
                             {'from': 24, 'to': 18, 'action': 'jump', 'dir': None, 'ok': True,
                              'landed': None, 'reason': None, 'elapsed': 1.1}]
    assert event['clears'] == 1 and event['clear_s'] == 1.5
    by = event['time_by']
    assert by['recovery_check'] == {'active': 0., 'idle': .5}
    assert by['takeoff_align/walk'] == {'active': .2, 'idle': 0.}
    assert event['lost_s'] == .5 and meter.active is None


def test_returned_episode_is_emitted_after_hold_or_on_stop_without_late_result():
    meter = ReturnMeter()
    rows = [(0., 28, False, 'combat'), (.4, 28, False, 'combat'), (1., 18, False, 'walk'), (1.4, 18, False, 'walk')]
    assert _run(meter, rows) == []
    assert _run(meter, [(3., 18, False, 'combat')]) == []
    (event,) = _run(meter, [(4.5, 18, False, 'combat')])        # 等满 3 秒没有动作结果也照常输出
    assert event['returned'] and event['hops'] == []
    _run(meter, [(5., 28, False, 'combat'), (5.4, 28, False, 'combat'), (6., 18, False, 'walk'), (6.4, 18, False, 'walk')])
    (event,) = meter.finish(6.5, 'user_stop')                    # 会话停止：等补全的那条照样输出
    assert event['returned'] and meter.finish(7., 'user_stop') == []


def test_long_gaps_are_not_counted_and_stop_reports_unreturned_episode():
    meter = ReturnMeter()
    _run(meter, [(0., 28, False, 'combat'), (.4, 28, False, 'combat'),
                 (5.4, 28, False, 'combat'),           # 暂停 5 秒：不计
                 (5.6, 28, False, 'combat')])
    assert meter.active['time']['combat'] == pytest.approx([0., .2])
    (event,) = meter.finish(6., 'user_stop')
    assert not event['returned'] and event['end_reason'] == 'user_stop' and event['duration_s'] == 6.
    assert meter.finish(7., 'user_stop') == []


def test_motion_controller_labels_landing_wait():
    import threading
    from types import SimpleNamespace
    from src.common.config import load_config
    from src.motion.controller import MotionController
    from src.motion.base import MotionParams
    clock, seen = [0.], []
    pose = SimpleNamespace(ok=True, t=0., x=0., raw_y=-37., platform_id=3, rope_id=None)

    def get_pose():
        seen.append(controller.activity.current())
        pose.t = clock[0]
        return pose

    def sleep(s):
        clock[0] += s
    controller = MotionController(SimpleNamespace(active=set()), get_pose, None, 100.,
                                  MotionParams.from_cfg(load_config()['motion']), threading.Event(),
                                  clock=lambda: clock[0], sleep=sleep)
    assert controller.wait_landing(timeout=1.) == 3
    assert seen and set(seen) == {'land_confirm'} and controller.activity.current() is None


def test_anchor_loop_records_fall_and_return(tmp_path):
    from tests.combat.patrol.test_single_patrol import anchor_scene
    from tests.combat.patrol.test_patrol_route_loop import fall_to_p1, finish, frame
    loop, core = anchor_scene(tmp_path)
    try:
        t = time.perf_counter()
        end = fall_to_p1(loop, core, t, seconds=.7)
        finish(loop, False, 'patrol_off_route')
        assert loop._return_meter.active['first_platform'] == 1
        for k in range(1, 7):
            frame(core, end+.1*k, pid=2, x=500.); loop.worker = None; loop.tick(end+.1*k)
        loop._record({'timestamp': end+.7, 'kind': 'action_result', 'ok': True, 'motion_steps': [
            {'from': 1, 'to': 2, 'action': 'jump', 'ok': True, 'elapsed': .9}]})
        frame(core, end+.8, pid=2, x=500.); loop.worker = None; loop.tick(end+.8)
        episodes = [e for e in loop.events if e.get('kind') == 'return_episode']
        assert len(episodes) == 1 and episodes[0]['returned'] and episodes[0]['path'] == [1, 2]
        assert [(h['from'], h['to']) for h in episodes[0]['hops']] == [(1, 2)]
        end += 1.
        fall_to_p1(loop, core, end, seconds=.7)
    finally:
        loop.stop_session()
    episodes = [e for e in loop.events if e.get('kind') == 'return_episode']
    assert len(episodes) == 2 and not episodes[1]['returned'] and episodes[1]['end_reason'] == 'user_stop'
