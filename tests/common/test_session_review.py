import json
import sys

import pytest

from src.common.session_review import sessions_from, coverage


def event(t, kind, **fields):
    return dict(wall_time=t, kind='event', data=dict(kind=kind, **fields))


def test_pause_stops_at_session_boundary_even_without_resume():
    records = [event(0, 'session_start'), event(60, 'session_stop'),
               event(80, 'session_start'), event(453, 'session_pause'),
               event(456, 'session_stop'), event(610, 'other')]
    a, b = sessions_from(records)
    assert (a.active, b.active) == (60, 373)
    assert b.pauses == [(453, 456)]
    assert not b.contains(454)


def test_reason_switch_and_overlapping_intervals_are_only_charged_once():
    records = [event(10, 'session_start'), event(12, 'session_pause', reason='focus_lost'),
               event(14, 'session_pause', reason='user_pause'), event(16, 'session_resume'),
               event(22, 'session_stop'), event(30, 'session_start'), event(42, 'heartbeat')]
    a, b = sessions_from(records, [(8, 11), (15, 18), (21, 31)])
    assert a.pauses == [(10, 11), (12, 18), (21, 22)]
    assert a.active == 4 and a.complete
    assert not b.complete and b.active == 11


def test_coverage_uses_matching_ids_and_requires_a_denominator():
    assert coverage({1, 3}, set()) is None
    assert coverage({1, 3}, {1, 2}) == .5
    assert coverage(set(), {3}) == 0


def test_review_cli_skips_absent_evidence(tmp_path, monkeypatch, capsys):
    from scripts.diagnostics import review_run
    records = [event(0, 'session_start'), event(1, 'estimated_kill', track_id=1),
               event(372, 'session_pause'), event(376, 'session_stop'),
               dict(kind='run_end', wall_time=615, data={'written': 4, 'accepted': 4})]
    (tmp_path/'records-000001.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in records))
    (tmp_path/'manifest.json').write_text('{}')
    (tmp_path/'console.log').touch()
    monkeypatch.setattr(sys, 'argv', ['review_run.py', str(tmp_path), '--session=1'])
    review_run.main()
    out = capsys.readouterr().out
    assert '6.2 分钟' in out and '未采集轨迹' in out and '1/0' not in out
