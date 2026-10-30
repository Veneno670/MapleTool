import json
import subprocess
import sys
import threading
from pathlib import Path

from src.common.run_diagnostics import RunDiagnostics
from src.common.storage import StorageManager


def records(directory):
    return [json.loads(line) for p in sorted(directory.glob('records-*.jsonl'))
            for line in p.read_text(encoding='utf-8').splitlines()]


def test_rotation_retains_all_records_and_prune_does_not_delete_run(tmp_path):
    directory = tmp_path / 'run_logs' / 'test'
    recorder = RunDiagnostics(directory, {'backend': 'standalone'}, segment_bytes=300)
    for i in range(100):
        assert recorder.offer('localization', {'frame_id': i, 'pose': {'ok': True}})
    recorder.close()
    rows = records(directory)
    assert [r['data']['frame_id'] for r in rows if r['kind'] == 'localization'] == list(range(100))
    assert rows[-1]['kind'] == 'run_end'
    assert len(list(directory.glob('records-*.jsonl'))) > 1
    StorageManager(tmp_path, 0).prune()
    assert records(directory) == rows
    assert recorder.status()['dropped'] == 0


def test_overload_is_counted_and_shutdown_drains(tmp_path):
    entered, release = threading.Event(), threading.Event()
    def heartbeat():
        entered.set()
        release.wait(3)
        return {'alive': True}
    recorder = RunDiagnostics(tmp_path, {}, heartbeat=heartbeat, queue_size=2)
    assert entered.wait(2)
    accepted = sum(recorder.offer('event', {'i': i}) for i in range(10))
    release.set()
    recorder.close()
    assert accepted == 2
    assert recorder.status()['dropped'] == 8
    assert len([r for r in records(tmp_path) if r['kind'] == 'event']) == accepted
    assert records(tmp_path)[-1]['data']['dropped'] == 8


def test_writer_failure_visible_and_cannot_report_clean_close(tmp_path):
    recorder = RunDiagnostics(tmp_path, {})
    recorder.offer('bad', {'not_json': object()})
    recorder.close()
    assert recorder.status()['write_errors'] == 1
    assert recorder.status()['last_error']
    assert records(tmp_path)[-1]['data']['write_errors'] == 1


def test_bad_snapshot_does_not_interrupt_recognition_producer(tmp_path):
    class BadSnapshot:
        def __deepcopy__(self, memo):
            raise RuntimeError('mutable diagnostic failed')
    recorder = RunDiagnostics(tmp_path, {})
    try:
        assert not recorder.offer('perception', {'diag': BadSnapshot()})
        assert recorder.offer('event', {'kind': 'still_running'})
    finally:
        recorder.close()
    assert recorder.status()['dropped'] == 1
    assert any(r['kind'] == 'event' for r in records(tmp_path))


def test_logging_archives_print_and_uncaught_thread_exception(tmp_path):
    code = '''
import logging, threading
from pathlib import Path
from src.common.logging_setup import setup_logging
setup_logging(Path(__import__('sys').argv[1]))
print('stdout-evidence', flush=True)
logging.warning('warning-evidence')
def crash(): raise RuntimeError('thread-evidence')
t=threading.Thread(target=crash); t.start(); t.join()
logging.shutdown()
'''
    result = subprocess.run([sys.executable, '-c', code, str(tmp_path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    run = next((tmp_path / 'run_logs').iterdir())
    assert 'stdout-evidence' in (run / 'stdio.log').read_text(encoding='utf-8')
    text = (run / 'console.log').read_text(encoding='utf-8')
    assert 'warning-evidence' in text and 'thread-evidence' in text and 'Traceback' in text


def test_summary_separates_patrol_from_idle_and_detects_truncated_run(tmp_path):
    from scripts.diagnostics.summarize_run import summarize
    recorder = RunDiagnostics(tmp_path, {'backend': 'standalone', 'opencv_threads': 2})
    for mode, ok in [('idle', False), ('patrol', True), ('patrol', True)]:
        recorder.offer('localization', {'context': {'mode': mode, 'session': 1},
                                      'pose': {'ok': ok}, 'processing_ms': 2.4})
    recorder.close()
    result = summarize(tmp_path)
    assert result['clean_recording']
    assert result['groups']['localization/patrol/session-1']['pose_ok_ratio'] == 1
    with next(tmp_path.glob('records-*.jsonl')).open('a', encoding='utf-8') as stream:
        stream.write('{broken')
    assert not summarize(tmp_path)['clean_recording']


def test_perception_records_actual_frame_and_identity(tmp_path):
    from tests.perception.test_perception_engine import engine, observation
    from src.perception.engine import PerceptionLoop
    from types import SimpleNamespace
    detector = engine(tmp_path / 'templates')
    recorder = RunDiagnostics(tmp_path / 'run', {})
    loop = PerceptionLoop(SimpleNamespace(latest=observation()), detector)
    loop.diagnostics = recorder
    try:
        loop._process_latest(1.)
    finally:
        detector.close()
        recorder.close()
    row = next(r['data'] for r in records(tmp_path / 'run') if r['kind'] == 'perception')
    assert row['frame_id'] == 10
    assert row['timestamp'] == 1.
    assert row['self']['position'] == 'visual'
    assert row['context']['mode'] == 'patrol'


def test_native_recognizer_diagnostics_can_be_archived(tmp_path):
    import time
    from tests.player.test_standalone_localization import capture, pose_at
    from src.player.standalone.tracker import StandaloneSelfTracker
    from src.player.contract import TrackingContext
    frame = capture(tmp_path / 'templates')
    tracker = StandaloneSelfTracker(tmp_path / 'templates', {}, 1., [])
    recorder = RunDiagnostics(tmp_path / 'run', {})
    try:
        deadline = time.perf_counter() + 3
        index = 0
        while time.perf_counter() < deadline:
            ts = time.perf_counter()
            result = tracker.update(frame, pose_at(ts), TrackingContext('patrol', 1), ts, index)
            recorder.offer('perception', {'self': result.brief()})
            index += 1
            if result.seen:
                break
            time.sleep(.03)
        assert result.seen
    finally:
        tracker.close()
        recorder.close()
    assert recorder.status()['write_errors'] == 0
    assert len([r for r in records(tmp_path / 'run') if r['kind'] == 'perception']) == index


def test_frame_streams_are_rate_limited_but_state_changes_always_recorded(tmp_path, monkeypatch):
    import src.common.run_diagnostics as module
    clock = [0.]
    monkeypatch.setattr(module.time, 'perf_counter', lambda: clock[0])
    recorder = RunDiagnostics(tmp_path, {}, frame_sample_hz=4, detail_sample_hz=1)
    try:
        kept = []
        for i in range(32):   # 1 秒 32 帧（时间取二进制精确值），第 10 帧起识别状态变化
            clock[0] = i / 32
            if recorder.due('perception', ('locked',) if i < 10 else ('lost',)):
                kept.append(i)
        assert kept == [0, 8, 10, 18, 26]
        assert recorder.status()['sampled_out'] == 27
        assert recorder.due('perception.diag', 'a', detail=True)
        assert not recorder.due('perception.diag', 'a', detail=True)
        assert recorder.due('perception.diag', 'b', detail=True)
    finally:
        recorder.close()


def test_zero_rate_keeps_every_frame(tmp_path):
    recorder = RunDiagnostics(tmp_path, {})
    try:
        assert all(recorder.due('localization', 'same') for _ in range(50))
    finally:
        recorder.close()
