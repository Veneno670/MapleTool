import json
from concurrent.futures import CancelledError
from threading import Event

import cv2
import numpy as np
import pytest

from src.review import replay


def make_frames(root):
    rows = []
    for i in range(3):
        name = f'帧{i}.png'
        (root/name).write_bytes(cv2.imencode('.png', np.full((64, 80, 3), i, np.uint8))[1].tobytes())
        rows.append(dict(file=name, timestamp=10+i/10, frame_id=42+i, keys=['right'], pose=dict(platform=3)))
    write_index(root, rows)
    return rows


def write_index(root, rows):
    (root/'index.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in rows))


def test_seek_raw_and_missing_frame(tmp_path):
    rows = make_frames(tmp_path)
    r = replay.Replay(tmp_path)
    assert r.count == 3
    image, title = r.render(2)
    assert image[0,0,0] == 2 and 'P3' in title and '合成' not in title
    assert r.render(0)[0][0,0,0] == 0
    (tmp_path/rows[1]['file']).unlink()
    with pytest.raises(FileNotFoundError):
        r.render(1)
    with pytest.raises(IndexError):
        r.render(-1)
    stop = Event()
    stop.set()
    with pytest.raises(CancelledError):
        r.render(0, cancel=stop)
    r.close()


@pytest.mark.parametrize('change', [dict(timestamp=10), dict(timestamp=float('nan')),
                                    dict(file='../escaped.png'), dict(frame_id=42)])
def test_invalid_index_rejected(tmp_path, change):
    rows = make_frames(tmp_path)
    rows[1].update(change)
    write_index(tmp_path, rows)
    with pytest.raises(ValueError):
        replay.Replay(tmp_path)


def test_material_and_experiment_inputs(tmp_path):
    (tmp_path/'frames').mkdir()
    meta = dict(frames=[dict(t=5., frame_id=3, file='1.png'), dict(t=6., frame_id=4, file='2.png')],
                key_events=[dict(t=4., key='right', down=True), dict(t=5.2, key='right', down=False)])
    (tmp_path/'meta.json').write_text(json.dumps(meta))
    r = replay.Replay(tmp_path)
    assert r.frame(0).keys == ('right',) and not r.frame(1).keys
    (tmp_path/'frames.jsonl').write_text(json.dumps(dict(ts=9., i=2, keys=['left'])))
    f = replay.Replay(tmp_path).frame(0)
    assert f.t == 9. and f.keys == ('left',) and f.file.name == '000002.jpg'


def test_new_vision_on_rewind_or_map_change(tmp_path, monkeypatch):
    from types import SimpleNamespace
    make_frames(tmp_path)
    monkeypatch.setattr(replay.Replay, 'raw', lambda self, i: np.zeros((768, 1366, 3), np.uint8))
    calls = []
    class Vision:
        error = ''
        warnings = ()
        def __init__(self, map_id):
            self.loc = SimpleNamespace(latest=SimpleNamespace(platform_id=4))
            calls.append(map_id)
        def process(self, frame, image):
            calls.append(frame.fid)
            self.loc.latest.t = frame.t
            self.image = image
            return self
        def overlay(self, now):
            return self.image
        def brief(self, now):
            return dict(pose=dict(platform=4), self=dict(position='visual'), mobs=[])
        def close(self):
            calls.append('close')
    monkeypatch.setattr(replay, 'Vision', Vision)
    r = replay.Replay(tmp_path)
    r.render(1, '001')
    r.render(2, '001')
    r.render(0, '001')
    r.render(0, '002')
    r.close()
    assert calls == ['001', 42, 43, 44, 'close', '001', 42, 'close', '002', 42, 'close']


def test_video_read_and_rewind(tmp_path):
    path = tmp_path/'clip.avi'
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), 5, (80, 64))
    assert writer.isOpened()
    for n in (30, 180):
        writer.write(np.full((64, 80, 3), n, np.uint8))
    writer.release()
    stream = replay.Replay(path)
    try:
        assert stream.count == 2 and stream.synthetic
        assert stream.render(1)[0].mean() > 160
        assert stream.render(0)[0].mean() < 60
    finally:
        stream.close()


def test_stop_snapshot_preserves_identity_and_rejects_roi_for_reanalysis(tmp_path):
    image = tmp_path/make_frames(tmp_path)[0]['file']
    image.with_suffix('.json').write_text(json.dumps(dict(image_path=str(image), frame_id=182, frame_timestamp=9.1)))
    r = replay.Replay(image)
    assert not r.synthetic and r.frame(0).fid == 182
    with pytest.raises(ValueError, match='完整客户区'):
        r.render(0, '123')
    assert r.vision is None
    assert r.render(0)[0].shape == (64, 80, 3)
    r.close()
