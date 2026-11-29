"""长测发现的回点基线及取消分类回归；只使用内存输入驱动。"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.combat.loop import CombatLoop
from src.combat.models import CombatAction
from src.combat.sweep.learning import record_sweep_result
from src.input.input_driver import InputBlocked
from tests.combat.test_combat_sweep import scene
from tests.combat.test_combat_costs import model


@pytest.mark.parametrize('retry', [False, True])
def test_same_goal_progress_resets_only_for_independent_action(tmp_path, retry):
    loop, core = scene(tmp_path)
    try:
        loop._submit = CombatLoop._submit.__get__(loop)
        goal = ('sweep', 1, 500.)
        loop._motion_goal, loop._motion_best, loop._motion_pose_t = goal, 1., 90.
        loop._stall_carry = (goal, 80., 99.) if retry else None
        pose = SimpleNamespace(ok=True, t=100., x=100., feet_y=100.)
        loop._get_pose = lambda: pose
        loop._submit(CombatAction('walk', 1, 500.), 'sweep', 100.)
        loop.worker.join(2)
        for t, x in ((100., 100.), (101., 200.), (102., 300.)):
            pose.t, pose.x = t, x
            loop._note_motion_progress(t)
        if retry:
            assert loop._move_progress == 80.
            assert loop._motion_best == 1.
        else:
            assert loop._move_progress == 102.
            assert loop._motion_best == 200.
        loop._poll_worker(103.)
    finally:
        loop.stop_session()


@pytest.mark.parametrize('reason', ['focus_lost', '游戏窗口不在前台或输入已被禁用',
                                   'lie_detector_pause', 'anchor_sweep', 'user_pause'])
@pytest.mark.parametrize('kind', ['walk', 'navigate'])
def test_cancelled_actions_neither_count_failures_nor_learn(tmp_path, reason, kind):
    loop, _ = scene(tmp_path)
    try:
        loop._sweep_kind = loop._action_kind = kind
        loop._sweep_failures = 1  # 暂停不增加，也不清掉之前真实失败。
        loop.recovery.report = Mock()
        costs, _, _ = model()
        costs.record_hop = Mock()
        result = dict(ok=False, reason=reason,
                      timing={'walk_start': 1., 'walk_end': 2.},
                      motion_steps=[dict(edge=1, action='jump', elapsed=1., ok=False)])
        for now in range(3):
            loop._sweep_result(result, now)
        assert loop._sweep_failures == 1
        loop.recovery.report.assert_not_called()
        assert record_sweep_result(costs, result, kind=kind,
                                   start_pid=1, start_x=0., goal_x=200.) == 0
        costs.record_hop.assert_not_called()
    finally:
        loop.stop_session()


def test_input_blocked_is_structured_cancel_even_with_new_message(tmp_path):
    loop, core = scene(tmp_path)
    try:
        loop._submit = CombatLoop._submit.__get__(loop)
        core.motion.walk_to_x = Mock(side_effect=InputBlocked('new localized message'))
        loop._sweep_kind = 'walk'
        loop._submit(CombatAction('walk', 1, 500.), 'sweep', 100.)
        loop.worker.join(2)
        assert loop._result['cancelled'] is True
        loop._poll_worker(101.)
        assert loop._sweep_failures == 0
        assert loop._stall_carry is None
    finally:
        loop.stop_session()


@pytest.mark.parametrize('reason', ['motion_failed', 'action_timeout'])
def test_real_failures_still_reach_recovery_and_learning(tmp_path, reason):
    loop, _ = scene(tmp_path)
    try:
        loop._sweep_kind = loop._action_kind = 'walk'
        loop._action_platform, loop._action_x = 1, 500.
        loop.recovery.report = Mock()
        result = dict(ok=False, reason=reason, timing={'walk_start': 1., 'walk_end': 2.})
        for now in range(3):
            loop._sweep_result(result, now)
        loop.recovery.report.assert_called_once()
        costs, _, _ = model()
        costs.record_hop = Mock()
        assert record_sweep_result(costs, result, kind='walk', start_x=0., goal_x=200.) == 1
        assert costs.record_hop.call_args.args[-1] is False
    finally:
        loop.stop_session()


@pytest.mark.parametrize('walked_s', [0., .2])
def test_walk_that_fails_without_a_step_sets_retry_backoff(tmp_path, walked_s):
    """一步没走就失败才设冷却（防空转重派）；走了一段才失败的照常立即重派。"""
    import time
    loop, core = scene(tmp_path)
    try:
        loop._submit = CombatLoop._submit.__get__(loop)

        def walk(*args, **kwargs):
            time.sleep(walked_s)
            return False
        core.motion.walk_to_x = walk
        before = time.perf_counter()
        loop._submit(CombatAction('walk', 1, 500.), 'sweep', 100.)
        loop.worker.join(2)
        retry_at = getattr(loop, '_walk_retry_at', 0.)
        if walked_s:
            assert retry_at < before
        else:
            assert retry_at > before
        loop._poll_worker(101.)
    finally:
        loop.stop_session()


@pytest.mark.parametrize('result,expect', [
    (dict(ok=True, reason=''), 'done'),
    (dict(ok=False, reason='chase_engage', cancelled=True), 'interrupted'),
    (dict(ok=False, reason='single_switch'), 'interrupted'),
    (dict(ok=False, reason='motion_failed'), 'failed'),
    (dict(ok=False, reason='action_timeout', cancelled=False), 'failed'),
])
def test_action_outcome_separates_interrupts_from_failures(result, expect):
    from src.combat.action_result import action_outcome
    assert action_outcome(result) == expect


def test_action_results_record_outcome_and_session_stop_counts_them(tmp_path):
    """11-28：追到怪停步出手这类主动中断不再和真失败混在一起；ok 不变，巡逻逻辑照旧。"""
    loop, _ = scene(tmp_path)
    try:
        assert loop.start_session(True, strategy='sweep')['running']
        loop._action_kind, loop._action_platform, loop._action_x = 'walk', 1, 500.   # 平时由 _submit 设好
        for owner, reason, result in (('anchor_chase', 'chase_engage', dict(ok=False, reason='')),
                                      ('flower', '', dict(ok=False, reason='motion_failed')),
                                      ('anchor_chase', '', dict(ok=True, reason=''))):
            loop.worker = SimpleNamespace(is_alive=lambda: False)
            loop._result, loop._owner, loop._cancel_reason = result, owner, reason
            loop._poll_worker(100.)
        results = [e for e in loop.events if e['kind'] == 'action_result']
        assert [(e['ok'], e['outcome']) for e in results] == [
            (False, 'interrupted'), (False, 'failed'), (True, 'done')]
    finally:
        loop.stop_session()
    stop = next(e for e in loop.events if e['kind'] == 'session_stop')
    assert stop['actions'] == {'done': 1, 'interrupted': 1, 'failed': 1}
