import threading
import time

from src.common.storage import StorageManager


def wait_for_refresh(storage):
    deadline = time.monotonic() + 2
    while storage._usage_refreshing and time.monotonic() < deadline:
        time.sleep(.001)
    assert not storage._usage_refreshing


def test_disk_scan_never_blocks_status_or_starts_overlapping_scans(tmp_path, monkeypatch):
    storage = StorageManager(tmp_path, 1000)
    entered, release = threading.Event(), threading.Event()
    calls = []

    def scan():
        calls.append(1)
        entered.set()
        assert release.wait(2)
        return 123

    monkeypatch.setattr(storage, 'usage_bytes', scan)
    try:
        assert storage.cached_usage_bytes() is None
        assert entered.wait(1)
        for _ in range(20):
            assert storage.cached_usage_bytes() is None
        assert calls == [1]
    finally:
        release.set()
        wait_for_refresh(storage)
    assert storage.cached_usage_bytes() == 123
    assert calls == [1]


def test_refresh_keeps_last_usage_available_and_recovers_after_disk_error(tmp_path, monkeypatch):
    storage = StorageManager(tmp_path, 1000)
    monkeypatch.setattr(storage, 'usage_bytes', lambda: 100)
    storage.cached_usage_bytes()
    wait_for_refresh(storage)
    entered, release = threading.Event(), threading.Event()

    def fail():
        entered.set()
        assert release.wait(2)
        raise OSError('disk unavailable')

    monkeypatch.setattr(storage, 'usage_bytes', fail)
    try:
        assert storage.cached_usage_bytes(refresh_s=0) == 100
        assert entered.wait(1)
        assert storage.cached_usage_bytes() == 100
    finally:
        release.set()
        wait_for_refresh(storage)
    assert storage.cached_usage_bytes() == 100
    monkeypatch.setattr(storage, 'usage_bytes', lambda: 200)
    storage.cached_usage_bytes(refresh_s=0)
    wait_for_refresh(storage)
    assert storage.cached_usage_bytes() == 200
