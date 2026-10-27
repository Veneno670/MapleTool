import copy
import json
import time
import pytest
import yaml
from src.ui.contracts import UiEvent
from src.common.timings import Timings


def test_phase_statistics_expire_and_do_not_repeat_snapshot_samples():
    now=[0.]; stats=Timings(clock=lambda:now[0])
    for value in range(1,101):stats.add('mobs',value)
    result=stats.summary()['mobs']
    assert result=={'latest':100.,'mean':50.5,'p95':95.,'count':100}
    assert stats.summary()['mobs']['count']==100
    now[0]=61
    assert stats.summary()=={}


def test_missing_metrics_display_dash_and_zero_remains_zero(app,paths):
    from src.ui.workspace_records import WorkspaceDiagnostics
    from src.ui.contracts import UiSnapshot
    panel=WorkspaceDiagnostics(paths)
    panel.set_snapshot(UiSnapshot(0,{'capture_fps':None,'vision_fps':0},{'max_tick_ms':None,'last_tick_ms':None},{'fps':None},{}))
    assert panel.metrics['capture'].text()=='— FPS'
    assert panel.metrics['locate'].text()=='0 FPS'
    assert panel.performance.item(6,1).text()=='—'


def test_m6_records_transient_real_recovery_and_restart(tmp_path):
    from src.ui.lie_records import LieRecords
    store=LieRecords(tmp_path/'records.json')
    context={'character':'林皇','map_id':'103010000','route':'路线'}
    def event(t,kind,**data):store.accept([UiEvent(t,kind,data)],context)
    event(1791993599,'lie_detector',state='ACTIVE',message='start')
    event(1791993600,'lie_detector',state='COOLDOWN',message='Trigger aborted (transient pulse of 3 frames)')
    event(1791993600.1,'lie_detector_resume',ok=True,transient=True)
    event(1791993610,'lie_detector',state='COUNTDOWN')
    event(1791993613,'lie_detector',state='ACTIVE')
    event(1791993630,'lie_detector',state='COOLDOWN')
    event(1791993631,'lie_detector',state='IDLE')
    event(1791993633,'lie_detector_resume',ok=False,error='失焦')
    rows=LieRecords(tmp_path/'records.json').list()
    assert len(rows)==2
    transient,real=sorted(rows,key=lambda r:r['started_at'])
    assert transient['kind']=='瞬时误触发' and transient['resume']=='原巡逻继续'
    assert real['kind']=='测谎事件' and real['resume']=='恢复失败'
    assert real['duration_s']==20 and real['character']=='林皇'
    assert all(r['game_result']=='未知' for r in rows)
    from src.ui.workspace_records import beijing
    assert beijing(transient['started_at'])[:10]!=beijing(transient['ended_at'])[:10]


def test_record_reopen_marks_pending_unknown_and_bad_file_is_preserved(tmp_path):
    from src.ui.lie_records import LieRecords
    path=tmp_path/'records.json';store=LieRecords(path)
    store.accept([UiEvent(1000,'lie_detector',{'state':'ACTIVE'})],{})
    assert LieRecords(path).list()[0]['resume']=='程序中断 · 恢复未知'
    path.write_text('corrupt',encoding='utf-8')
    with pytest.raises(ValueError):LieRecords(path)
    assert path.read_text()=='corrupt'


@pytest.mark.parametrize('context,expected', [({},'用户取消恢复'),({'auto_resume':False},'未启用自动恢复'),({'was_patrolling':False},'无待恢复巡逻')])
def test_m6_end_preserves_cancel_and_does_not_promise_disabled_recovery(tmp_path,context,expected):
    from src.ui.lie_records import LieRecords
    store=LieRecords(tmp_path/'records.json')
    store.accept([UiEvent(10,'lie_detector',{'state':'ACTIVE'})],context)
    if not context:store.accept([UiEvent(11,'lie_detector_resume',{'cancelled':True})],context)
    store.accept([UiEvent(12,'lie_detector',{'state':'COOLDOWN'}),UiEvent(13,'lie_detector',{'state':'IDLE'})],context)
    assert store.list()[0]['resume']==expected


def test_record_export_cannot_overwrite_internal_store(app,paths,monkeypatch):
    import src.ui.workspace_records as records
    widget=records.WorkspaceTools(paths,lambda:[])
    internal=paths.logs_dir/'lie-detector-records.json';internal.parent.mkdir(parents=True,exist_ok=True)
    internal.write_text('preserved',encoding='utf-8')
    monkeypatch.setattr(records.QFileDialog,'getSaveFileName',lambda *a,**kw:(str(internal),'JSON'))
    with pytest.raises(ValueError,match='记录源'):records.export_json(widget,{},paths.logs_dir/'export.json')
    assert internal.read_text()=='preserved'


def test_transient_continuation_does_not_depend_on_auto_resume_switch(tmp_path):
    from src.ui.lie_records import LieRecords
    store=LieRecords(tmp_path/'records.json');context={'auto_resume':False,'was_patrolling':True}
    store.accept([UiEvent(1,'lie_detector',{'state':'ACTIVE'}),
                  UiEvent(2,'lie_detector',{'state':'COOLDOWN','transient':True}),
                  UiEvent(2.1,'lie_detector_resume',{'ok':True,'transient':True})],context)
    assert store.list()[0]['resume']=='原巡逻继续'
    assert len(store.list()[0]['events'])==3


def test_formal_config_preserves_other_fields_conflicts_and_startup(tmp_path):
    from src.ui.character_profiles import CharacterProfiles
    from src.ui.live_config import LiveConfigStore
    from src.ui.workspace_settings import WorkspaceSettings
    from src.common.config import load_config
    import numpy as np
    root=tmp_path; (root/'config').mkdir()
    default={'character':{'name':'林皇'},'physics':{'speed_percent':100,'jump_percent':100},'input':{'keys':{'left':'LEFT','right':'RIGHT','up':'UP','down':'DOWN','attack':'A','jump':'ALT'}}}
    (root/'config/default.yaml').write_text(yaml.safe_dump(default,allow_unicode=True),encoding='utf-8')
    local=root/'config/local.yaml';local.write_text('unrelated: {keep: 42}\n',encoding='utf-8')
    profiles=CharacterProfiles(root)
    profiles.capture('林皇',np.zeros((40,80,3),np.uint8),(2,2,20,8),(2,20,24,8),feet=(12,0))
    running=load_config(root/'config');store=LiveConfigStore(root,startup=running)
    # Use the UI's public schema; QWidget fixture is unnecessary for this data test.
    old={'character':'林皇','job':'法师（冰，雷）','skill':'thunderbolt','attack':'A','jump':'ALT','speed':100,'power':100,'enabled':True,'solve':True,'resume':True,'delay':2.}
    new=dict(old,speed=120)
    store.save(new,old)
    assert running['physics']['walk_speed']==125
    assert load_config(root/'config')['physics']['walk_speed']==150
    assert yaml.safe_load(local.read_text(encoding='utf-8'))['unrelated']['keep']==42
    local.write_text('unrelated: external\n',encoding='utf-8')
    with pytest.raises(ValueError,match='外部修改'):store.save(dict(new,speed=130),new)
    assert profiles.read('林皇')['physics']['speed_percent']==120
    # External edits between host configuration loading and UI creation are conflicts too.
    later=LiveConfigStore(root,startup=running)
    with pytest.raises(ValueError,match='外部修改'):later.save(dict(old,speed=135),old)
