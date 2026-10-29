import json
import threading
from src.common.async_event_log import AsyncEventLog


def test_blocked_disk_does_not_block_submit_and_preserves_sessions(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original = AsyncEventLog._write
    def blocked(self, path, event):
        entered.set()
        assert release.wait(3)
        original(self, path, event)
    monkeypatch.setattr(AsyncEventLog, '_write', blocked)
    writer = AsyncEventLog()
    first, second = tmp_path/'first.jsonl', tmp_path/'second.jsonl'
    event = {'nested': {'value': 1}}
    try:
        assert writer.submit(first, event)
        assert entered.wait(1)
        event['nested']['value'] = 2
        assert writer.submit(second, {'kind': 'session_stop'})
    finally:
        release.set()
        assert writer.close(3)
    assert json.loads(first.read_text()) == {'nested': {'value': 1}}
    assert json.loads(second.read_text()) == {'kind': 'session_stop'}


def test_queue_overflow_is_nonblocking_and_counted(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    def blocked(*args):
        entered.set()
        release.wait(3)
    monkeypatch.setattr(AsyncEventLog, '_write', blocked)
    writer = AsyncEventLog(capacity=1)
    try:
        assert writer.submit(tmp_path/'a', {})
        assert entered.wait(1)
        assert writer.submit(tmp_path/'a', {})
        assert not writer.submit(tmp_path/'a', {})
        assert writer.dropped == 1
        assert not writer.close(0.01)
    finally:
        release.set()
        assert writer.close(3)


def test_rotation_and_io_failure(tmp_path):
    writer = AsyncEventLog(max_bytes=1)
    bad = tmp_path/'directory'
    bad.mkdir()
    path = tmp_path/'events.jsonl'
    writer.submit(bad, {})
    writer.submit(path, {'n': 1})
    writer.submit(path, {'n': 2})
    assert writer.close(3)
    assert writer.errors == 1
    assert json.loads(path.read_text()) == {'n': 1}
    assert json.loads((tmp_path/'events-part000001.jsonl').read_text()) == {'n': 2}

def test_combat_status_and_tick_remain_available_during_disk_stall(tmp_path, monkeypatch):
    from tests.combat.test_combat_sweep import scene, frame
    loop, core = scene(tmp_path)
    assert loop._event_log.close(2)
    loop._event_log = AsyncEventLog()
    entered, release = threading.Event(), threading.Event()
    original = AsyncEventLog._write
    def blocked(self, path, event):
        entered.set()
        assert release.wait(3)
        original(self, path, event)
    monkeypatch.setattr(AsyncEventLog, '_write', blocked)
    done = threading.Event()
    try:
        with loop._lock:
            loop._record({'kind': 'probe'})
        assert entered.wait(1)
        def sample():
            frame(core, 10.)
            loop.tick(10.)
            loop.status()
            done.set()
        thread = threading.Thread(target=sample, daemon=True)
        thread.start()
        assert done.wait(1), 'disk IO blocked combat tick/status'
    finally:
        release.set()
        loop.stop_session()
        assert loop._event_log.close(3)

def test_sustained_writes_many_sessions_rotation_and_thread_cleanup(tmp_path):
    writer = AsyncEventLog(capacity=512, max_bytes=2048)
    thread = None
    try:
        for session in range(100):
            path = tmp_path/f'{session:04d}-events.jsonl'
            for n in range(500):
                assert writer.submit(path, {'session': session, 'n': n})
            writer._queue.join()
            if thread is None:
                thread = writer._thread
            assert writer._thread is thread
            assert writer._queue.qsize() == 0
            files = sorted(tmp_path.glob(f'{session:04d}-events*.jsonl'),
                           key=lambda p: (p != path, p.name))
            rows = [json.loads(line) for p in files for line in p.read_text().splitlines()]
            assert rows == [{'session': session, 'n': n} for n in range(500)]
        assert writer.errors == writer.dropped == 0
    finally:
        assert writer.close(5)
    assert not thread.is_alive()
    assert not writer.submit(tmp_path/'late.jsonl', {})
    assert writer.close(.1)


def test_repeated_writer_lifecycle_releases_threads(tmp_path):
    for n in range(100):
        writer = AsyncEventLog()
        assert writer.submit(tmp_path/f'{n}.jsonl', {'n': n})
        assert writer.close(2)
        assert not writer._thread.is_alive()
        assert json.loads((tmp_path/f'{n}.jsonl').read_text()) == {'n': n}


def test_disk_failure_then_recovery_keeps_worker_alive(tmp_path, monkeypatch, caplog):
    writer = AsyncEventLog()
    original = writer._write
    failing = [True]
    def write(path, event):
        if failing[0]:
            raise OSError('simulated disk unavailable')
        original(path, event)
    monkeypatch.setattr(writer, '_write', write)
    path = tmp_path/'events.jsonl'
    try:
        for n in range(100):
            assert writer.submit(path, {'n': n})
        writer._queue.join()
        assert writer.errors == 100
        assert len([r for r in caplog.records if r.name == "src.common.async_event_log"]) <= 8
        assert writer._thread.is_alive()
        failing[0] = False
        assert writer.submit(path, {'kind': 'recovered'})
    finally:
        assert writer.close(3)
    assert json.loads(path.read_text()) == {'kind': 'recovered'}

def test_prolonged_stall_has_bounded_backlog_and_recovers(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original = AsyncEventLog._write
    def blocked(self, path, event):
        entered.set()
        assert release.wait(10)
        original(self, path, event)
    monkeypatch.setattr(AsyncEventLog, '_write', blocked)
    writer = AsyncEventLog(capacity=32)
    path = tmp_path/'events.jsonl'
    try:
        assert writer.submit(path, {'n': -1})
        assert entered.wait(1)
        accepted = sum(writer.submit(path, {'n': n}) for n in range(100000))
        assert accepted == 32
        assert writer._queue.qsize() == 32
        assert writer.dropped == 100000 - 32
        worker = writer._thread
        # Keep the actual writer blocked longer than the 3-second UI timeout.
        assert not release.wait(3.2)
        assert writer._thread is worker
    finally:
        release.set()
        assert writer.close(5)
    rows = [json.loads(line)['n'] for line in path.read_text().splitlines()]
    assert rows == [-1] + list(range(32))
    assert not worker.is_alive()
