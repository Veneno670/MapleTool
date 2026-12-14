from concurrent.futures import CancelledError
import json
from threading import Event

import pytest

from src.review.archive import Archive
from src.review.quality import analyze, context


def make_archive(root, corrupt=False):
    root.mkdir(parents=True, exist_ok=True)
    (root/'manifest.json').write_text(json.dumps({'source_sha256': {'a': 'xyz'}}))
    events = [(0, 'session_start'), (1, 'session_pause'), (12, 'session_resume'),
              (30, 'action_result'), (40, 'return_episode'), (400, 'session_stop')]
    rows = [dict(kind='event', wall_time=t, data=dict(kind=k, outcome='failed', reason='stop',
            returned=True, duration_s=3)) for t, k in events]
    rows += [dict(kind='perception', wall_time=t, data=dict(processing_ms=t, published={'visual':True}))
             for t in (4, 15, 23)]
    rows.sort(key=lambda row: row['wall_time'])
    rows.append(dict(kind='run_end', wall_time=402, data=dict(accepted=len(rows), written=len(rows))))
    for i, chunk in enumerate([rows[:4], rows[4:]]):
        (root/f'records-{i:06d}.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in chunk))
    if corrupt:
        (root/'records-000002.jsonl').write_bytes(b'{')
    return Archive(root)


def test_two_segments_and_selected_context(tmp_path):
    a = make_archive(tmp_path)
    s, = a.sessions
    r = analyze(a, s)
    assert not r['issues'] and r['samples']['visual'] == 2
    assert r['metrics']['active_s'] == 389 and r['metrics']['perception_p95_ms'] == 23
    assert r['metrics']['failed'] == 1 and r['metrics']['return_mean_s'] == 3
    assert r['metrics']['cpu_mean_pct'] is None
    assert r['checks'][0]['verdict'] == '通过' and r['checks'][1]['verdict'] == '跳过'
    assert [row[0] for row in context(a, s, 30)] == [-7, 0, 10]
    assert any(m['event'] == 'action_failed' for m in r['timeline'])


def test_corrupt_and_cancel(tmp_path):
    a = make_archive(tmp_path, True)
    result = analyze(a, a.sessions[0])
    assert result['issues'] and all(c['verdict'] == '跳过' for c in result['checks'])
    cancel = Event()
    cancel.set()
    with pytest.raises(CancelledError):
        Archive(tmp_path, cancel)
    with pytest.raises(CancelledError):
        analyze(a, a.sessions[0], cancel)


def test_compare_and_export_do_not_invent_missing_deltas(tmp_path):
    from src.review.report import compare, export_report
    a = make_archive(tmp_path)
    report = analyze(a, a.sessions[0])
    base = dict(report, route='<script>', metrics=dict(report['metrics'], failed=3))
    diff = compare(report, base)
    assert diff['warnings']
    assert next(r for r in diff['rows'] if r['label']=='动作失败')['delta'] == -2
    assert diff['rows'][-1]['delta'] is None
    export_report(tmp_path/'report.html', report, base)
    assert '&lt;script&gt;' in (tmp_path/'report.html').read_text(encoding='utf8')
    export_report(tmp_path/'report.json', report, base)
    assert json.loads((tmp_path/'report.json').read_text(encoding='utf8'))['comparison'] == diff


def test_same_timestamp_restart_keeps_events_separate(tmp_path):
    (tmp_path/'manifest.json').write_text('{}')
    rows = [(0,'session_start',{}), (300,'action_result',{'outcome':'interrupted'}),
            (300,'session_stop',{}), (300,'session_start',{}),
            (300,'action_result',{'outcome':'done'}), (350,'action_result',{'outcome':'failed'}),
            (400,'return_episode',{'returned':False,'end_reason':'user_stop'}), (700,'session_stop',{})]
    data = [dict(kind='event', wall_time=t, data=dict(kind=k, **v)) for t,k,v in rows]
    data.append(dict(kind='run_end', wall_time=700, data=dict(accepted=len(rows), written=len(rows))))
    (tmp_path/'records-000001.jsonl').write_text(''.join(json.dumps(row)+'\n' for row in data))
    archive = Archive(tmp_path)
    a, b = [analyze(archive, s) for s in archive.sessions]
    assert a['metrics']['interrupted'] == 1 and b['metrics']['interrupted'] == 0
    assert a['metrics']['failed_pct'] is None and b['metrics']['failed_pct'] == 50.
    assert b['checks'][2]['verdict'] == '跳过'
    assert [r[1] for r in context(archive, archive.sessions[1], 300)] == ['session_start','action_result']


def test_cli_same_quality_as_ui(tmp_path, capsys, monkeypatch):
    import sys
    from scripts.diagnostics import review_run
    a = make_archive(tmp_path)
    monkeypatch.setattr(sys, 'argv', ['review_run.py', str(tmp_path), '--quality', '--session=-1'])
    review_run.main()
    assert json.loads(capsys.readouterr().out) == [analyze(a, a.sessions[0])]


def test_clock_rollback_and_incomplete_recording_skip_verdicts(tmp_path):
    (tmp_path/'manifest.json').write_text('{}')
    data = [dict(kind='event', wall_time=t, data={'kind':k}) for t,k in
            [(10,'session_start'), (40,'session_pause'), (25,'session_resume'), (340,'session_stop')]]
    (tmp_path/'records-000001.jsonl').write_text(''.join(json.dumps(row)+'\n' for row in data))
    archive = Archive(tmp_path)
    r = analyze(archive,archive.sessions[0])
    assert '事件时间倒退' in r['issues']
    assert any('结束标记' in why for why in r['issues'])
    assert all(c['verdict']=='跳过' for c in r['checks'])
