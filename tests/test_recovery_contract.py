"""统一脱困的契约与配置校验（06B §3、§11）。

P1 阶段：``RecoverySupervisor`` 恒定返回 idle（永不接管），线索检测、分级动作与核验在 P3 实装；
这里锁定契约不变量与“配置非法必须失败关闭”。
"""
import json

import pytest

from src.common.config import load_config
from src.recovery.contract import Clue, RecoveryCommand, RecoveryInputs, RecoveryStatus
from src.recovery.supervisor import RecoveryParams, RecoverySupervisor


def recovery_cfg():
    return dict(load_config()['recovery'])


def inputs(**changes):
    values = dict(now=1., mode='patrol', frame_fresh=True, nav_pose={'platform': 1, 'x': 100.,
                                                                     'feet_y': 200.,
                                                                     'grounded': True, 'rope': None,
                                                                     't': 1.})
    values.update(changes)
    return RecoveryInputs(**values)


# ---- 契约 ----

def test_clue_validates_kind_and_detail():
    clue = Clue('off_route', 1., {'platform_id': 1})
    assert clue.brief()['detail'] == {'platform_id': 1}
    with pytest.raises(ValueError, match='未知的线索类型'):
        Clue('teleport', 1.)
    with pytest.raises(ValueError, match='有限数'):
        Clue('off_route', float('inf'))
    with pytest.raises(ValueError, match='必须是字典'):
        Clue('off_route', 1., ('platform_id', 1))


def test_recovery_inputs_validate_mode_and_flags():
    assert inputs().mode == 'patrol'
    assert inputs(mode='stationary', anchor=(1, 100., 8.)).anchor == (1, 100., 8.)
    with pytest.raises(ValueError, match='未知的脱困模式'):
        inputs(mode='camp')
    with pytest.raises(ValueError, match='必须是布尔值'):
        inputs(frame_fresh=1)
    with pytest.raises(ValueError, match='nav_pose'):
        inputs(nav_pose=(1, 2))
    with pytest.raises(ValueError, match='on_route'):
        inputs(on_route='yes')
    with pytest.raises(ValueError, match='定点锚点'):
        inputs(anchor=(1, 2.))


def test_recovery_command_validates_kind_and_timeout():
    command = RecoveryCommand('navigate', 2, 500., timeout_s=20., level=1, note='回定点')
    assert command.brief()['level'] == 1
    assert RecoveryCommand('hop', params=(('direction', 'left'), ('ms', 80))).params[0] == ('direction', 'left')
    with pytest.raises(ValueError, match='未知的脱困动作'):
        RecoveryCommand('fly')
    with pytest.raises(ValueError, match='必须为正数'):
        RecoveryCommand('walk', 1, 10., timeout_s=0.)
    with pytest.raises(ValueError, match='平台编号'):
        RecoveryCommand('walk', '1', 10.)
    with pytest.raises(ValueError, match='非负整数'):
        RecoveryCommand('walk', 1, 10., level=-1)


def test_recovery_status_brief_is_json_serializable():
    status = RecoveryStatus(state='active', episode=2, clues=('off_route',), primary='off_route',
                            level=2, attempts=1, actions_used=3, elapsed_s=12.5, wait_s=0.,
                            budget_s=300., step_text='第 2 级：重新规划回到路线',
                            last_result='navigate ok', failure='')
    data = json.loads(json.dumps(status.brief(), ensure_ascii=False))
    assert data['state'] == 'active' and data['clues'] == ['off_route']
    assert data['budget_s'] == 300.
    with pytest.raises(ValueError, match='未知的脱困状态'):
        RecoveryStatus(state='recovering')
    with pytest.raises(ValueError, match='线索'):
        RecoveryStatus(state='active', clues=('teleport',))


# ---- 配置 ----

def test_recovery_params_accept_real_config():
    params = RecoveryParams.from_cfg(recovery_cfg())
    assert params.episode_budget_s == 300. and params.wait_cap_s == 180.
    assert params.level_attempts == 3 and params.max_actions == 12


@pytest.mark.parametrize('key,value,match', [
    ('frame_stale_s', -1., '必须大于 0'),
    ('pose_lost_s', float('nan'), '有限数'),
    ('episode_budget_s', 0., '必须大于 0'),
    ('level_attempts', 0, '不能小于'),
    ('level_attempts', 2.5, '整数'),
])
def test_recovery_params_reject_invalid_values(key, value, match):
    cfg = recovery_cfg()
    cfg[key] = value
    with pytest.raises(ValueError, match=match):
        RecoveryParams.from_cfg(cfg)


def test_recovery_params_require_wait_cap_not_above_budget():
    cfg = recovery_cfg()
    cfg['wait_cap_s'] = cfg['episode_budget_s'] + 1
    with pytest.raises(ValueError, match='wait_cap_s 不能大于 episode_budget_s'):
        RecoveryParams.from_cfg(cfg)
    cfg = recovery_cfg()
    cfg.pop('max_actions')
    with pytest.raises(ValueError, match='缺少配置项 recovery.max_actions'):
        RecoveryParams.from_cfg(cfg)


# ---- 门面 ----

def test_supervisor_stays_idle_and_never_takes_over():
    supervisor = RecoverySupervisor(load_config())
    assert supervisor.state == 'idle'
    assert supervisor.observe(inputs()) == 'idle'
    assert supervisor.next_command(1.) is None
    supervisor.report(Clue('navigation_failed', 1., {'reason': 'no_path'}))
    supervisor.on_action_result({'ok': True}, 2.)
    assert supervisor.status().state == 'idle'
    assert supervisor.status().brief()['step_text'] == '正常运行'
    assert not supervisor.events


def test_supervisor_freezes_and_resets():
    supervisor = RecoverySupervisor(load_config())
    supervisor.freeze(1.)
    assert supervisor.observe(inputs(now=2.)) == 'idle'
    supervisor.thaw(3.)
    assert supervisor.observe(inputs(now=4.)) == 'idle'
    supervisor.events.append({'kind': 'recovery_started'})
    supervisor.reset('session_stop')
    assert not supervisor.events and supervisor.status().state == 'idle'
    with pytest.raises(ValueError, match='RecoveryInputs'):
        supervisor.observe('idle')
    with pytest.raises(ValueError, match='Clue'):
        supervisor.report('off_route')
    with pytest.raises(ValueError, match='有限数'):
        supervisor.next_command(float('nan'))


def test_supervisor_priority_order_matches_clue_table():
    supervisor = RecoverySupervisor(load_config())
    assert [supervisor.priority(kind) for kind in (
        'frame_stale', 'pose_lost', 'unexpected_rope', 'off_route',
        'navigation_failed', 'no_progress')] == [0, 1, 2, 3, 4, 5]
    assert supervisor.priority('teleport') == 6
