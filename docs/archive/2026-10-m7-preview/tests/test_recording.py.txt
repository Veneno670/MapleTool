import json
import time
import numpy as np
import pytest
from src.ui.contracts import FrameView


def frame(i=1):
    return FrameView(i, float(i), np.zeros((32, 64, 3), np.uint8))


def wait_done(recorder):
    deadline = time.monotonic() + 2
    while recorder.running and time.monotonic() < deadline:
        time.sleep(.01)
    assert not recorder.running


@pytest.mark.parametrize("duration,fps", [(0,5),(31,5),(float("nan"),5),(10,0),(10,6),(10,True)])
def test_invalid_limits_rejected(paths, duration, fps):
    from src.ui.recording import PreviewRecorder
    r = PreviewRecorder(paths)
    with pytest.raises(ValueError):
        r.start(duration, fps)
    assert not list(paths.recordings_dir.glob("*/manifest.json"))


def test_dedup_and_close_produce_complete_manifest(paths):
    from src.ui.recording import PreviewRecorder
    r = PreviewRecorder(paths)
    r.start()
    for _ in range(10):
        r.offer(frame())
    time.sleep(.05)
    r.close()
    data = json.loads((r.output / "manifest.json").read_text(encoding="utf-8"))
    assert data["demo"] is True
    assert len(data["frames"]) == 1
    assert data["frames"][0]["frame_id"] == 1
    assert data["reason"] == "closed"
    assert not r.running
    assert not r._thread.is_alive()


def test_no_frames_timeout_and_budget(paths):
    from src.ui.recording import PreviewRecorder
    r = PreviewRecorder(paths)
    r.start(.03)
    wait_done(r)
    data = json.loads((r.output/"manifest.json").read_text())
    assert data["frames"] == []
    assert data["reason"] == "duration"
    limited = PreviewRecorder(paths, session_limit_bytes=65540)
    limited.start()
    limited.offer(frame())
    wait_done(limited)
    assert limited.reason == "byte_limit"
    assert not list(limited.output.glob("*.jpg"))


def test_disk_failure_and_unknown_files_preserved(paths, monkeypatch):
    from src.ui.recording import PreviewRecorder
    r = PreviewRecorder(paths)
    def broken(_):
        raise OSError("disk full")
    monkeypatch.setattr(r, "_encode", broken)
    unknown = paths.recordings_dir / "foreign"
    unknown.mkdir(parents=True)
    (unknown/"keep.txt").write_text("keep")
    r.start()
    r.offer(frame())
    wait_done(r)
    assert "disk full" in r.error
    assert (unknown/"keep.txt").exists()
    data = json.loads((r.output/"manifest.json").read_text())
    assert data["reason"] == "error"


def test_snapshot_saved_only_in_preview(paths):
    from src.ui.recording import save_snapshot
    path = save_snapshot(paths, frame())
    assert path.is_relative_to(paths.shots_dir)
    assert path.suffix == ".png"
    assert path.stat().st_size > 0


def test_recording_directory_exclusive_and_only_owned_completed_pruned(paths):
    from src.ui.recording import PreviewRecorder
    first = PreviewRecorder(paths)
    second = PreviewRecorder(paths)
    first.start()
    try:
        with pytest.raises(RuntimeError, match="其他"):
            second.start()
        first.offer(frame())
        time.sleep(.05)
    finally:
        first.close()
    original = first.output
    foreign = paths.recordings_dir / "foreign.bin"
    foreign.write_bytes(b"keep")
    # Enough for a new manifest only after our own completed session is pruned.
    second = PreviewRecorder(paths, directory_limit_bytes=65540)
    second.start(.02)
    wait_done(second)
    assert not original.exists()
    assert foreign.read_bytes() == b"keep"


def test_unknown_files_in_completed_folder_are_never_deleted(paths):
    from src.ui.recording import PreviewRecorder
    first = PreviewRecorder(paths)
    first.start(.02)
    wait_done(first)
    extra = first.output / "keep.txt"
    extra.write_text("not owned")
    (paths.recordings_dir / "large.bin").write_bytes(b"x"*500)
    second = PreviewRecorder(paths, directory_limit_bytes=65536)
    with pytest.raises(OSError, match="预算"):
        second.start()
    assert extra.exists()
