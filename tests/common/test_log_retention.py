import json
import os
from pathlib import Path

from src.common.log_retention import LogRetention


def test_budget_removes_old_logs_and_preserves_active_files(tmp_path):
    old = tmp_path / 'run_logs' / 'old'
    active = tmp_path / 'run_logs' / 'active'
    old.mkdir(parents=True)
    active.mkdir()
    (old / 'console.log').write_bytes(b'x' * 100)
    (active / 'manifest.json').write_text('{}')
    closed = active / 'records-000001.jsonl'
    closed.write_bytes(b'x' * 100)
    opened = active / 'records-000002.jsonl'
    opened.write_bytes(b'x' * 100)
    os.utime(old / 'console.log', (1, 1))
    cleaner = LogRetention(tmp_path, limit_bytes=180, min_free_bytes=0,
                           active_directory=active)
    cleaner.prune()
    assert not (old / 'console.log').exists()
    assert not closed.exists()
    assert opened.exists()
    assert (active / 'manifest.json').exists()
    marker = json.loads((active / 'retention.json').read_text())
    assert marker['removed_files'] == 1
    assert cleaner.status()['removed_files'] == 2


def test_disk_reserve_and_locked_file_failure_are_visible(tmp_path, monkeypatch):
    import src.common.log_retention as module
    directory = tmp_path / 'logs'
    directory.mkdir()
    stale = directory / 'console.log.1'
    stale.write_bytes(b'x' * 100)
    monkeypatch.setattr(module.shutil, 'disk_usage', lambda _: type('Usage', (), {'free': 0})())
    cleaner = LogRetention(tmp_path, limit_bytes=1000, min_free_bytes=100)
    unlink = Path.unlink
    def locked(path, *args, **kwargs):
        if path == stale:
            raise PermissionError('locked')
        return unlink(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'unlink', locked)
    cleaner.prune()
    assert cleaner.status()['pressure']
    assert cleaner.status()['last_error']
    assert stale.exists()


def test_does_not_follow_symlink_outside_runtime(tmp_path):
    import pytest
    outside = tmp_path / 'outside'
    outside.mkdir()
    evidence = outside / 'keep.log'
    evidence.write_bytes(b'x' * 100)
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    try:
        (runtime / 'run_logs').symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip('symlink creation unavailable')
    cleaner = LogRetention(runtime, limit_bytes=0, min_free_bytes=0)
    cleaner.prune()
    assert evidence.exists()


def test_summary_flags_retention_even_with_clean_end(tmp_path):
    from src.common.run_diagnostics import RunDiagnostics
    from scripts.diagnostics.summarize_run import summarize
    recorder = RunDiagnostics(tmp_path, {})
    recorder.close()
    (tmp_path / 'retention.json').write_text('{"removed_files":1,"removed_bytes":100}')
    result = summarize(tmp_path)
    assert not result['clean_recording']
    assert result['retention']['removed_files'] == 1


def test_periodic_worker_cleans_files_created_after_start(tmp_path):
    import time
    directory = tmp_path / 'logs'
    directory.mkdir()
    cleaner = LogRetention(tmp_path, limit_bytes=50, min_free_bytes=0, interval_s=.02)
    cleaner.start()
    try:
        stale = directory / 'console.log.1'
        stale.write_bytes(b'x' * 100)
        deadline = time.monotonic() + 2
        while stale.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        assert not stale.exists()
    finally:
        cleaner.close()


def test_storage_pressure_drops_detail_and_recovers(tmp_path):
    import threading
    from src.common.run_diagnostics import RunDiagnostics
    pressure = {'pressure': True}
    observed = threading.Event()
    def status():
        observed.set()
        return pressure
    recorder = RunDiagnostics(tmp_path, {}, storage_status=status)
    try:
        recorder.offer('perception', {'frame_id': 1})
        assert observed.wait(2)
        recorder.queue.join()
        pressure['pressure'] = False
        recorder.offer('perception', {'frame_id': 2})
    finally:
        recorder.close()
    rows = [json.loads(line) for p in tmp_path.glob('records-*.jsonl') for line in p.read_text().splitlines()]
    assert [r['data']['frame_id'] for r in rows if r['kind'] == 'perception'] == [2]
    assert recorder.status()['storage_dropped'] == 1


def test_stdio_and_console_are_bounded_by_rotation(tmp_path):
    import subprocess
    import sys
    code = '''
import logging,sys
from pathlib import Path
from src.common import logging_setup as s
s.setup_logging(Path(sys.argv[1]), config={'diagnostics': {'min_free_disk_gb': 0}})
s._stdio.maxBytes=200
s._stdio.backupCount=2
archive=next(h for h in logging.getLogger().handlers if getattr(h, 'baseFilename', '').endswith('console.log') and 'run_logs' in h.baseFilename)
archive.maxBytes=200
archive.backupCount=2
for i in range(40):
 print('line-%02d-%s' % (i,'x'*40),flush=True)
 logging.warning('record-%02d',i)
s._retention.close()
logging.shutdown()
'''
    result = subprocess.run([sys.executable, '-c', code, str(tmp_path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    run = next((tmp_path / 'run_logs').iterdir())
    assert len(list(run.glob('console.log*'))) <= 3
    assert len(list(run.glob('stdio.log*'))) <= 3
    assert 'line-39' in (run / 'stdio.log').read_text()
    assert sum(p.stat().st_size for p in run.glob('stdio.log*')) <= 600


def test_combat_log_rolls_over_in_same_session(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from src.combat.loop import CombatLoop
    base = tmp_path / 'session-events.jsonl'
    base.write_text('old\n')
    stat = Path.stat
    def oversized(path, *args, **kwargs):
        value = stat(path, *args, **kwargs)
        if path == base:
            return SimpleNamespace(st_size=64 * 2**20)
        return value
    monkeypatch.setattr(Path, 'stat', oversized)
    from src.common.async_event_log import AsyncEventLog
    loop = SimpleNamespace(sweep_hazards=None, events=[], _log_path=base, _event_log=AsyncEventLog(),
                           _measure_tick=lambda _: nullcontext(), core=SimpleNamespace(emit=lambda _: None))
    CombatLoop._record(loop, {'kind': 'probe'})
    assert loop._event_log.close(2.)
    assert base.read_text() == 'old\n'
    assert json.loads((tmp_path/'session-events-part000001.jsonl').read_text())['kind'] == 'probe'


def test_summary_detects_missing_whole_record_without_retention_marker(tmp_path):
    from src.common.run_diagnostics import RunDiagnostics
    from scripts.diagnostics.summarize_run import summarize
    recorder = RunDiagnostics(tmp_path, {})
    recorder.offer('event', {'kind': 'session_start'})
    recorder.close()
    path = next(tmp_path.glob('records-*.jsonl'))
    rows = [line for line in path.read_text().splitlines() if json.loads(line)['kind'] != 'event']
    path.write_text('\n'.join(rows) + '\n')
    assert not summarize(tmp_path)['clean_recording']

def test_retention_protects_latest_combat_segment_not_base_file(tmp_path):
    folder = tmp_path/'combat'
    folder.mkdir()
    base = folder/'20261028-220000-events.jsonl'
    latest = folder/'20261028-220000-events-part000002.jsonl'
    base.write_text('old')
    latest.write_text('active')
    cleaner = LogRetention(tmp_path, limit_bytes=0, min_free_bytes=0)
    cleaner.prune()
    assert latest.exists()
    assert not base.exists()
