"""审计与动作阶段埋点回归；不访问真实桥接。"""
import json
import time
from pathlib import Path
from types import SimpleNamespace

from tests.combat.test_combat_integration import TestCore, sweep_loop
from src.combat.loop import CombatLoop
from src.combat.models import CombatAction


def test_motion_action_timing_records_dispatch_execution_and_poll(tmp_path):
    l,c=sweep_loop(tmp_path)
    c.navigator.navigate=lambda *a:SimpleNamespace(ok=True,reason='',steps=[{'edge':1,'elapsed':.4}])
    l.start_session(True,strategy='sweep')
    try:
        # 跨平台导航：巡逻导航只到平台，终点走位另派 walk。
        l._submit(CombatAction('navigate',1,200,timeout_s=15),'sweep',time.perf_counter())
        l.worker.join(1);l._poll_worker(time.perf_counter())
        stages=[e for e in c.events if e.get('kind')=='action_timing'][-1]['stages']
        assert stages['dispatch']<=stages['worker_start']<=stages['navigate_start']
        assert stages['navigate_start']<=stages['navigate_end']<=stages['worker_end']<=stages['poll']
        result=[e for e in c.events if e.get('kind')=='action_result'][-1]
        assert result['motion_steps'][0]['elapsed']==.4
        l._submit(CombatAction('walk',1,200,timeout_s=15),'sweep',time.perf_counter())
        l.worker.join(1);l._poll_worker(time.perf_counter())
        stages=[e for e in c.events if e.get('kind')=='action_timing'][-1]['stages']
        assert stages['dispatch']<=stages['worker_start']<=stages['walk_start']
        assert stages['walk_start']<=stages['walk_end']<=stages['worker_end']<=stages['poll']
    finally:l.stop_session()


def test_audit_uses_observed_minutes_and_reports_debt_and_driveby(tmp_path):
    from scripts.diagnostics.combat_audit import audit
    events=tmp_path/'events.jsonl'
    events.write_text('\n'.join(json.dumps(e) for e in [
        {'timestamp':10,'kind':'session_start'},
        {'timestamp':11,'kind':'estimated_kill'},
        {'timestamp':12,'kind':'driveby_cast'},
        {'timestamp':70,'kind':'session_stop'}]),encoding='utf-8')
    rows=[{'timestamp':10,'elapsed_s':0,'status':{'combat_state':'idle','patrol_state':'combat',
        'debt':{'0':3},'max_debt_age_s':3},'perception':{}},
        {'timestamp':70,'elapsed_s':60,'status':{'combat_state':'idle','patrol_state':'move_next',
        'debt':{'0':63},'max_debt_age_s':63},'perception':{}}]
    (tmp_path/'snapshots.jsonl').write_text('\n'.join(json.dumps(r) for r in rows),encoding='utf-8')
    (tmp_path/'summary.json').write_text(json.dumps({'elapsed_s':60,'final':{'route':[],
        'event_log':str(events)},'errors':[]}),encoding='utf-8')
    out=audit(tmp_path)
    assert out['kills_per_minute']==[1]
    assert out['state_seconds']['idle/combat']==60
    assert out['max_spawn_uncleared_s']=={'0':63}
    assert out['driveby_casts']==1


def test_audit_uses_final_historical_peak_between_samples_for_b6(tmp_path):
    from scripts.diagnostics.combat_audit import audit
    events = tmp_path/'events.jsonl'
    events.write_text(json.dumps(dict(timestamp=0, kind='session_start')), encoding='utf8')
    rows = [dict(timestamp=t, status=dict(combat_state='idle', patrol_state='combat',
              debt={'0': dict(debt_age=age, max_interval_s=peak)}), perception={})
            for t, age, peak in [(0, 179., 179.), (1, 0., 180.1)]]
    (tmp_path/'snapshots.jsonl').write_text('\n'.join(json.dumps(r) for r in rows), encoding='utf8')
    (tmp_path/'summary.json').write_text(json.dumps(dict(elapsed_s=1, errors=[],
        final=dict(route=[], event_log=str(events), debt={'0': dict(debt_age=0., max_interval_s=181.)}))), encoding='utf8')
    result = audit(tmp_path)
    assert result['max_spawn_uncleared_s'] == {'0': 181.}
    assert result['uncleared_interval_basis'] == 'historical_max'
