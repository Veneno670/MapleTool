import json
import time
from types import SimpleNamespace as NS

import cv2
import numpy as np

from src.common.stop_snapshot import StopSnapshot


def packet():
    return NS(image=np.full((60, 100, 3), 123, np.uint8), timestamp=time.perf_counter()-6,
              frame_id=5, backend='test')


def test_stop_saves_full_frame_with_age_and_reason(tmp_path):
    capture = NS(latest=packet())
    saver = StopSnapshot(tmp_path, capture)
    result = saver.save('frame_stale')
    assert saver.flush()
    image = cv2.imdecode(np.fromfile(result['image_path'], dtype=np.uint8), cv2.IMREAD_COLOR)
    assert np.array_equal(image, capture.latest.image)
    assert result['frame_age_s'] >= 6
    data = json.loads(next(tmp_path.glob('*.json')).read_text(encoding='utf-8'))
    assert data['reason'] == 'frame_stale'
    assert saver.save('emergency', followup=True) is None
    saver.save('next_session_stop')
    assert saver.close()
    assert len(list(tmp_path.glob('*.png'))) == 2


def test_missing_frame_and_disk_error_do_not_raise(tmp_path):
    saver = StopSnapshot(tmp_path, NS(latest=None))
    assert saver.save('stop')['error']
    blocked = tmp_path/'file'; blocked.write_text('blocked')
    assert StopSnapshot(blocked, NS(latest=packet())).save('stop')['error']


def test_oldest_pairs_are_deleted_to_cap(tmp_path):
    for name in ('20000101-old', '20000102-new'):
        (tmp_path/(name+'.png')).write_bytes(b'x'*40)
        (tmp_path/(name+'.json')).write_bytes(b'x'*10)
    other = tmp_path/'keep.txt'; other.write_bytes(b'x'*200)
    saver = StopSnapshot(tmp_path, NS(), limit_bytes=60)
    saver._prune()
    assert not (tmp_path/'20000101-old.png').exists()
    assert not (tmp_path/'20000101-old.json').exists()
    assert (tmp_path/'20000102-new.png').exists()
    assert other.exists()
    assert StopSnapshot(tmp_path, NS()).limit_bytes == 300*1024*1024


def test_core_stop_events_attach_evidence(tmp_path):
    from src.core import ConsoleCore
    core = ConsoleCore.__new__(ConsoleCore)
    core.stop_snapshots = StopSnapshot(tmp_path, NS(latest=packet()))
    events = []
    core._sinks = [events.append]
    core.emit({'type': 'combat', 'kind': 'session_stop', 'reason': 'user_stop'})
    core.emit({'type': 'stop', 'reason': 'emergency'})
    assert events[0]['stop_snapshot']['image_path']
    assert core.stop_snapshots.flush()
    assert len(list(tmp_path.glob('*.png'))) == 1


def test_save_returns_before_disk_write_finishes(tmp_path, monkeypatch):
    import threading
    import src.common.stop_snapshot as module
    entered, release = threading.Event(), threading.Event()
    original = module.save_png
    def slow(path, image):
        entered.set()
        assert release.wait(3)
        original(path, image)
    monkeypatch.setattr(module, 'save_png', slow)
    saver = StopSnapshot(tmp_path, NS(latest=packet()))
    try:
        result = saver.save('user_stop')
        assert entered.wait(1)
        assert result['image_path'] and not saver.flush(.01)
    finally:
        release.set()
    assert saver.close()
    assert (tmp_path/result['image_path']).exists()
    assert json.loads(next(tmp_path.glob('*.json')).read_text(encoding='utf-8'))['reason'] == 'user_stop'
