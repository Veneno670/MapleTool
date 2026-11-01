"""06B §10 单元测试 #1–#12：直接驱动 RecoverySupervisor，假输入、假时钟。"""

import copy
import math

import pytest

from src.common.config import load_config
from src.recovery.contract import Clue, RecoveryInputs, RecoveryParams
from src.recovery.supervisor import RecoverySupervisor


def cfg(**over):
    c = copy.deepcopy(load_config())
    c['recovery'].update(over)
    return c


def nav(t, x=100., platform=1, rope=None, grounded=True, feet_y=200.):
    return {'t': t, 'x': x, 'feet_y': feet_y, 'platform': platform, 'rope': rope, 'grounded': grounded}


def inputs(now, *, mode='patrol', fresh=True, pose='auto', moving=False, progress=None, climbing=False,
           anchor=None, on_route=None, facing='right', goal=None, **pose_kw):
    if pose == 'auto':
        pose = nav(now, **pose_kw)
    return RecoveryInputs(now=now, mode=mode, frame_fresh=fresh, nav_pose=pose, moving_action=moving,
                          progress_ts=now if progress is None else progress, climbing_expected=climbing,
                          anchor=anchor, on_route=on_route, facing=facing, goal=goal)


class Clock:
    def __init__(self, sup, dt=.1):
        self.sup, self.t, self.dt = sup, 0., dt

    def run(self, seconds, **kw):
        n = int(round(seconds/self.dt))
        for _ in range(n):
            self.t = round(self.t+self.dt, 6)
            self.sup.observe(inputs(self.t, **{k: (v(self.t) if callable(v) else v) for k, v in kw.items()}))
        return self.sup

    def act(self, ok=True, **kw):
        """取一条指令并立即回报结果。"""
        command = self.sup.next_command(self.t)
        if command is not None:
            self.sup.on_action_result({'ok': ok, 'reason': ''}, self.t)
        return command


def kinds(sup):
    return [e['kind'] for e in sup.events]


def test_no_clues_while_holding_casting_or_waiting():
    s = RecoverySupervisor(cfg())
    clock = Clock(s)
    # 定点守点、施法、等刷怪：不移动（moving=False），即使很久没有“进展”
    clock.run(120, mode='stationary', progress=0., anchor=(1, 100., 8.))
    assert s.state == 'idle' and not s.events
    # 定点模式看不到自己不是线索（这里根本不读人物识别）
    clock.run(60, progress=0.)
    assert s.state == 'idle'


@pytest.mark.parametrize('kind,kw,limit', [
    ('frame_stale', dict(fresh=False), 5.),
    ('pose_lost', dict(pose=None), 8.),
    ('unexpected_rope', dict(rope=3, platform=None, grounded=False), 3.),
])
def test_each_detector_fires_exactly_at_its_threshold(kind, kw, limit):
    s = RecoverySupervisor(cfg())
    clock = Clock(s)
    clock.run(limit-.1, **kw)
    assert s.state == 'idle'
    clock.run(.2, **kw)
    assert s.state == 'active' and s.status().primary == kind


def test_no_progress_fires_only_while_moving():
    s = RecoverySupervisor(cfg())
    clock = Clock(s)
    clock.run(14.8, moving=True, progress=0.)
    assert s.state == 'idle'
    clock.run(.3, moving=True, progress=0.)
    assert s.state == 'active' and s.status().primary == 'no_progress'


def test_climbing_on_purpose_is_not_unexpected_rope():
    s = RecoverySupervisor(cfg())
    Clock(s).run(20, rope=3, platform=None, grounded=False, climbing=True)
    assert s.state == 'idle'


@pytest.mark.parametrize('kw', [dict(fresh=False), dict(pose=None)])
def test_data_clues_only_wait_and_never_press_keys(kw):
    s = RecoverySupervisor(cfg())
    clock = Clock(s)
    clock.run(30, **kw)
    assert s.state == 'active'
    assert s.next_command(clock.t) is None
    assert '等待' in s.status().step_text
    # 数据恢复并连续成立 verify_hold_s → 交回原任务进入观察期
    clock.run(2.5)
    assert s.state == 'probation'
    assert s.status().actions_used == 0


def test_unknown_position_stops_any_ladder_at_level_zero():
    s = RecoverySupervisor(cfg())
    clock = Clock(s)
    s.report(Clue('off_route', 0., {'target': {'platform_id': 2, 'x': 300.}}))
    clock.run(5, pose=None)
    assert s.state == 'active' and s.next_command(clock.t) is None


def test_stationary_mode_never_hops():
    for kind in ('no_progress', 'off_route', 'navigation_failed', 'unexpected_rope'):
        s = RecoverySupervisor(cfg(episode_budget_s=1000., wait_cap_s=900.))
        clock = Clock(s)
        detail = {'target': {'platform_id': 1, 'x': 100.}}
        s.report(Clue(kind, 0., detail))
        seen = []
        rope = dict(rope=3, platform=None, grounded=False) if kind == 'unexpected_rope' else dict(platform=5)
        for _ in range(12):
            clock.run(.5, mode='stationary', anchor=(1, 100., 8.), on_route=False, **rope)
            command = s.next_command(clock.t)
            if command is not None:
                seen.append(command.kind)
                s.on_action_result({'ok': True}, clock.t)
            if s.state == 'failed':
                break
        assert seen and 'hop' not in seen, kind


def drive_until_failed(s, clock, limit=400, **kw):
    commands = []
    clock.run(.1, **kw)        # 外部线索在下一拍 observe 时才合并
    while s.state not in ('failed', 'idle', 'probation') and clock.t < limit:
        clock.run(.5, **kw)
        command = s.next_command(clock.t)
        if command is not None:
            commands.append(command)
            s.on_action_result({'ok': True}, clock.t)
    return commands


def test_levels_escalate_after_attempts_and_fail_after_the_last():
    s = RecoverySupervisor(cfg(episode_budget_s=1000., wait_cap_s=900., max_actions=50))
    clock = Clock(s)
    s.report(Clue('off_route', 0., {'target': {'platform_id': 2, 'x': 300.}}))
    s.nearest_route_point = lambda pose: (3, 50.)
    commands = drive_until_failed(s, clock, platform=5, on_route=False)
    assert s.state == 'failed'
    assert [c.level for c in commands] == [1, 1, 1, 2, 2, 2, 3, 3, 3]
    assert [c.kind for c in commands[::3]] == ['navigate', 'descend', 'navigate']
    assert '均未成功' in s.status().failure
    assert kinds(s)[-1] == 'recovery_failed'


def test_action_reported_ok_is_not_success_without_fresh_evidence():
    s = RecoverySupervisor(cfg())
    clock = Clock(s)
    s.report(Clue('off_route', 0., {'target': {'platform_id': 2, 'x': 300.}}))
    clock.run(.5, platform=5, on_route=False)
    assert clock.act(ok=True).kind == 'navigate'
    # 动作“成功”，但新鲜定位仍在路线外：不算成功
    clock.run(4, platform=5, on_route=False)
    assert s.state == 'active'
    # 回到路线上但只持续 1 秒（不足 verify_hold_s）：仍不算
    clock.run(1., platform=2, on_route=True)
    assert s.state == 'active'


def test_repeated_old_pose_does_not_advance_verification():
    s = RecoverySupervisor(cfg())
    clock = Clock(s)
    s.report(Clue('off_route', 0., {'target': {'platform_id': 2, 'x': 300.}}))
    clock.run(.5, platform=5, on_route=False)
    clock.act()
    frozen = nav(clock.t+.4, platform=2)
    clock.run(4, pose=frozen, on_route=True)       # 同一帧定位一直重复
    assert s.state == 'active'


def test_off_route_success_closes_without_probation():
    s = RecoverySupervisor(cfg())
    clock = Clock(s)
    s.report(Clue('off_route', 0., {'target': {'platform_id': 2, 'x': 300.}}))
    clock.run(.5, platform=5, on_route=False)
    clock.act()
    clock.run(3., platform=2, on_route=True)
    assert s.state == 'idle' and 'recovery_succeeded' in kinds(s)
    succeeded = next(e for e in s.events if e['kind'] == 'recovery_succeeded')
    assert succeeded['primary'] == 'off_route'


def test_budget_does_not_refresh_on_merge_escalation_or_recurrence():
    s = RecoverySupervisor(cfg())
    clock = Clock(s)
    clock.run(15.2, moving=True, progress=0.)
    assert s.state == 'active'
    clock.run(.5)
    clock.act()
    used, elapsed = s.status().actions_used, s.status().elapsed_s
    # 低优先级执行中来了更高优先级线索：primary 切换、从第 0 级开始、预算继续累计
    s.report(Clue('off_route', clock.t, {'target': {'platform_id': 2, 'x': 300.}}))
    clock.run(.3, platform=5, on_route=False)
    st = s.status()
    assert st.primary == 'off_route' and st.level <= 1
    assert st.actions_used == used and st.elapsed_s >= elapsed
    # 重复旧帧（时钟不前进）不计时
    before = s.status().elapsed_s
    for _ in range(10):
        s.observe(inputs(clock.t, platform=5, on_route=False))
    assert s.status().elapsed_s == before


def test_probation_recurrence_in_place_continues_the_same_episode():
    s = RecoverySupervisor(cfg())
    clock = Clock(s)
    clock.run(15.2, moving=True, progress=0.)
    clock.run(.5)
    clock.act()
    clock.run(3.)
    assert s.state == 'probation'
    episode, actions = s.status().episode, s.status().actions_used
    # 观察期内原地复发：同一次脱困继续，动作数累计，下一次尝试
    clock.run(15.2, moving=True, progress=clock.t)
    assert s.state == 'active' and s.status().episode == episode
    assert 'recovery_resumed' in kinds(s)
    assert s.status().actions_used == actions and s.status().attempts == 1


def test_probation_recurrence_elsewhere_or_later_is_a_new_episode():
    s = RecoverySupervisor(cfg(probation_s=5.))
    clock = Clock(s)
    clock.run(15.2, moving=True, progress=0.)
    clock.run(.5)
    clock.act()
    clock.run(3.)
    assert s.state == 'probation'
    clock.run(15.2, moving=True, progress=clock.t, x=900.)      # 换了地方
    assert s.status().episode == 2
    clock.run(.5, x=900.)
    clock.act()
    clock.run(3., x=900.)
    clock.run(6., x=900.)                                         # 观察期结束
    assert s.state == 'idle'
    clock.run(15.2, moving=True, progress=clock.t, x=900.)
    assert s.status().episode == 3


@pytest.mark.parametrize('over,kw,text', [
    (dict(episode_budget_s=20., wait_cap_s=10.), dict(fresh=False), '超过'),
    (dict(wait_cap_s=20.), dict(pose=None), '没有可靠数据'),
])
def test_wait_cap_and_budget_fail_with_chinese_conclusion(over, kw, text):
    s = RecoverySupervisor(cfg(**over))
    Clock(s).run(60, **kw)
    assert s.state == 'failed' and text in s.status().failure


def test_total_budget_fails():
    s = RecoverySupervisor(cfg(episode_budget_s=30., wait_cap_s=20., level_attempts=100, max_actions=100))
    clock = Clock(s)
    s.report(Clue('off_route', 0., {'target': {'platform_id': 2, 'x': 300.}}))
    drive_until_failed(s, clock, platform=5, on_route=False)
    assert s.state == 'failed' and '总预算' in s.status().failure


def test_action_cap_fails():
    s = RecoverySupervisor(cfg(episode_budget_s=1000., wait_cap_s=900., level_attempts=100, max_actions=4))
    clock = Clock(s)
    s.report(Clue('off_route', 0., {'target': {'platform_id': 2, 'x': 300.}}))
    commands = drive_until_failed(s, clock, platform=5, on_route=False)
    assert s.state == 'failed' and len(commands) == 4 and '4 个脱困动作' in s.status().failure


def test_freeze_does_not_count_time_and_thaw_reverifies():
    s = RecoverySupervisor(cfg())
    clock = Clock(s)
    s.report(Clue('off_route', 0., {'target': {'platform_id': 2, 'x': 300.}}))
    clock.run(.5, platform=5, on_route=False)
    command = s.next_command(clock.t)
    assert command is not None
    s.freeze(clock.t)
    elapsed = s.status().elapsed_s
    clock.run(100, platform=5, on_route=False)        # 测谎期间：observe 被忽略
    assert s.status().elapsed_s == elapsed and s.state == 'active'
    assert s.next_command(clock.t) is None
    s.on_action_result({'ok': False, 'reason': 'lie_detector_pause'}, clock.t)   # 被暂停取消
    s.thaw(clock.t)
    clock.run(.3, platform=5, on_route=False)
    assert s.status().actions_used == 0        # 被打断的动作不算尝试
    again = s.next_command(clock.t)
    assert again is not None and again.level == 1


def test_higher_priority_clue_switches_primary():
    s = RecoverySupervisor(cfg())
    clock = Clock(s)
    s.report(Clue('navigation_failed', 0., {'platform_id': 2, 'x': 300.}))
    clock.run(.5, platform=5)
    assert s.status().primary == 'navigation_failed'
    clock.run(8.5, pose=None)
    assert s.status().primary == 'pose_lost' and s.status().level == 0
    assert 'recovery_clue_merged' in kinds(s)


@pytest.mark.parametrize('key,value', [('verify_hold_s', -1), ('level_attempts', 2.5), ('probation_s', math.nan),
                                       ('max_actions', 0), ('verify_hold_s', 10.)])
def test_config_validation(key, value):
    with pytest.raises(ValueError, match='recovery'):
        RecoveryParams.from_cfg(cfg(**{key: value}))
    c = cfg()
    del c['recovery']['hop_ms']
    with pytest.raises(ValueError, match='缺少配置项 recovery.hop_ms'):
        RecoveryParams.from_cfg(c)


def _steps_after_result(s, clock, ok, **kw):
    s.report(Clue('off_route', 0., {'target': {'platform_id': 2, 'x': 300.}}))
    clock.run(.5, platform=5, on_route=False)
    command = s.next_command(clock.t)
    assert command.kind == 'navigate'
    s.on_action_result({'ok': ok, 'reason': '' if ok else 'action_timeout'}, clock.t)
    started = clock.t
    while clock.t-started < 6 and s.next_command(clock.t) is None:
        clock.run(.1, **kw)
    return clock.t-started


def test_failed_action_off_target_retries_after_fail_fast_not_full_timeout():
    # 10-31：导航超时停在 P22，原地空等 5.4s 才重试
    s = RecoverySupervisor(cfg())
    waited = _steps_after_result(s, Clock(s), False, platform=5, on_route=False)
    assert waited <= .3+1.+.3     # verify_settle_s + verify_fail_fast_s + 余量
    failed = [e for e in s.events if e['kind'] == 'recovery_step_result' and e.get('verified') is False]
    assert failed


def test_failed_action_that_landed_on_target_still_gets_full_verification():
    s = RecoverySupervisor(cfg())
    clock = Clock(s)
    _steps_after_result(s, clock, False, platform=2, on_route=True)
    assert s.state == 'idle' and 'recovery_succeeded' in kinds(s)


def test_ok_action_keeps_full_verify_timeout():
    s = RecoverySupervisor(cfg())
    waited = _steps_after_result(s, Clock(s), True, platform=5, on_route=False)
    assert waited >= 5.


@pytest.mark.parametrize('ok,quick', [(True, True), (False, False)])
def test_anchor_return_hands_back_quickly_after_successful_navigation(ok, quick):
    """10-31：回到 P18 边缘后原地不攻击核验 2s，被身边的怪打飞。导航已报成功、已站在定点平台：只核验 0.3s。"""
    s = RecoverySupervisor(cfg())
    clock = Clock(s)
    s.report(Clue('off_route', 0., {'target': {'platform_id': 1, 'x': 100.}}))
    clock.run(.5, mode='stationary', anchor=(1, 100., 8.), platform=5)
    assert clock.act(ok=ok).kind == 'navigate'
    clock.run(1., mode='stationary', anchor=(1, 100., 8.), platform=1)
    assert (s.state != 'active') is quick           # 已交还（定点掉台没有观察期，直接 idle）
    clock.run(2., mode='stationary', anchor=(1, 100., 8.), platform=1)
    assert s.state != 'active'


@pytest.mark.parametrize('platform,quick', [(1, True), (5, False)])
def test_navigation_failed_on_the_anchor_platform_hands_back_quickly(platform, quick):
    """11-01：在定点平台上走不动被判导航失败，导航立刻报成功，却要连续站稳 2s 才交还（被怪推、每轮 5s）。"""
    s = RecoverySupervisor(cfg())
    clock = Clock(s, dt=.04)
    s.report(Clue('navigation_failed', 0., {'platform_id': 1, 'x': 100.}))
    clock.run(.2, mode='stationary', anchor=(1, 100., 8.), platform=platform)
    assert clock.act(ok=True).kind == 'navigate'
    started = clock.t
    while s.state == 'active' and clock.t - started < 2.5:
        clock.run(.04, mode='stationary', anchor=(1, 100., 8.), platform=platform)
    assert (clock.t - started <= .2) is quick


def test_anchor_return_hands_back_within_a_few_frames():
    """10-31：P11 下跳落在 5 只怪中间，settle 0.3s + 核验 0.3s 站着不出手，被推到离 P18 右端 42px。
    导航自己已确认落地站稳：只要两三帧新画面确认站在定点平台上就交还。"""
    s = RecoverySupervisor(cfg())
    clock = Clock(s, dt=.04)                      # 定位约 25 帧/秒
    s.report(Clue('off_route', 0., {'target': {'platform_id': 1, 'x': 100.}}))
    clock.run(.5, mode='stationary', anchor=(1, 100., 8.), platform=5)
    assert clock.act(ok=True).kind == 'navigate'
    started = clock.t
    while s.state == 'active' and clock.t - started < 2:
        clock.run(.04, mode='stationary', anchor=(1, 100., 8.), platform=1)
    assert s.state != 'active' and clock.t - started <= .2
    # 还在别的平台上（导航报成功但读数不对）仍不交还
    s2 = RecoverySupervisor(cfg())
    clock2 = Clock(s2, dt=.04)
    s2.report(Clue('off_route', 0., {'target': {'platform_id': 1, 'x': 100.}}))
    clock2.run(.5, mode='stationary', anchor=(1, 100., 8.), platform=5)
    clock2.act(ok=True)
    clock2.run(1., mode='stationary', anchor=(1, 100., 8.), platform=5)
    assert s2.state == 'active'
