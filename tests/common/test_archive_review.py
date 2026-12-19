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
    assert r['checks'][0]['verdict'] == '跳过' and '证据不足' in r['checks'][0]['detail']
    assert r['checks'][1]['verdict'] == '跳过'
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


@pytest.mark.parametrize('change', ['corrupt', 'valid', 'append', 'new_segment', 'delete', 'retention'])
def test_stale_index_cannot_silently_change_verdict(tmp_path, change):
    import os
    archive = make_archive(tmp_path)
    p = tmp_path/'records-000001.jsonl'
    original = p.read_bytes()
    stamp = p.stat()
    if change in ('corrupt', 'valid'):
        data = original.replace(b'"visual": true', b'"visual": null' if change == 'valid' else b'"visual": !!!!')
        assert data != original and len(data) == len(original)
        p.write_bytes(data)
        os.utime(p, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    elif change == 'append':
        p.write_bytes(original + b'{}\n')
    elif change == 'new_segment':
        (tmp_path/'records-000009.jsonl').touch()
    elif change == 'delete':
        p.unlink()
    else:
        (tmp_path/'retention.json').write_text('{"removed_files":1}')
    with pytest.raises(ValueError, match='重新读取'):
        analyze(archive, archive.sessions[0])


def visual_run(root, readings, seconds=300, wall_scale=1., pause=None, hz=5):
    (root/'manifest.json').write_text(json.dumps({'config': {'diagnostics': {'frame_sample_hz':hz}}}))
    def row(t, kind, data):
        return dict(kind=kind, wall_time=1000+t*wall_scale, monotonic=50+t, data=data)
    rows = [row(0,'event',{'kind':'session_start'})]
    for t, value in readings:
        rows.append(row(t,'perception',{'published':None if value is None else {'visual':value}}))
    if pause:
        rows += [row(pause[0],'event',{'kind':'session_pause'}), row(pause[1],'event',{'kind':'session_resume'})]
    rows.sort(key=lambda r:r['monotonic'])
    rows.append(row(seconds,'event',{'kind':'session_stop'}))
    rows.append(row(seconds,'run_end',{'accepted':len(rows),'written':len(rows)}))
    (root/'records-000001.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in rows))
    a = Archive(root)
    return analyze(a, a.sessions[0])


def test_most_samples_unknown_cannot_pass_visual(tmp_path):
    r = visual_run(tmp_path, [(t,True if t % 5 == 0 else None) for t in range(300)])
    assert r['metrics']['visual_pct'] == 100
    assert r['checks'][0]['verdict'] == '跳过'
    assert '不足' in r['checks'][0]['detail']


def test_wall_clock_jump_cannot_inflate_active_time(tmp_path):
    r = visual_run(tmp_path, [(t, True) for t in range(60)], seconds=60, wall_scale=10.)
    assert r['metrics']['active_s'] == 60
    assert any('时钟' in why for why in r['issues'])
    assert all(c['verdict']=='跳过' for c in r['checks'])


@pytest.mark.parametrize('seconds,visual,want', [(299, True, '跳过'), (300, True, '通过'), (300, False, '不通过')])
def test_visual_evidence_excludes_pause_and_respects_duration(tmp_path,seconds,visual,want):
    r = visual_run(tmp_path, [(t,visual) for t in range(seconds+100) if t<100 or t>=200],
                   seconds=seconds+100,pause=(100,200))
    assert r['checks'][0]['verdict'] == want
    assert r['metrics']['active_s'] == seconds
    assert r['samples']['visual'] == seconds


def test_long_gap_rejected_despite_many_samples(tmp_path):
    r = visual_run(tmp_path, [(t,True) for t in range(600) if not 200<=t<245], seconds=600)
    assert r['checks'][0]['verdict'] == '跳过'


def test_low_frequency_config_and_steady_evidence(tmp_path):
    r = visual_run(tmp_path, [(t,True) for t in range(0,300,10)], hz=.1)
    assert r['checks'][0]['verdict'] == '通过'


def test_default_cli_also_skips_sparse_visual(tmp_path,monkeypatch,capsys):
    import sys
    from scripts.diagnostics import review_run
    make_archive(tmp_path)
    monkeypatch.setattr(sys, 'argv', ['review_run.py', str(tmp_path)])
    review_run.main()
    line = next(l for l in capsys.readouterr().out.splitlines() if '视觉定位占比' in l)
    assert '不足' in line
