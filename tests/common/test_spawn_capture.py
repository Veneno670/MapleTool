import json

import numpy as np

from src.common.spawn_capture import SpawnCapture, from_config, spawn_points
from src.perception.projection import WorldProjection
from src.perception.tracker import TrackedMob

POINT = (1000., -397., '5120001')
PROJECTION = WorldProjection((683., 450.), (900., -397.), 1.)      # 刷新点在屏幕 (783, 450)


def mob(tid, ts, world=(1000., -397.), action='stand', seen=None):
    return TrackedMob(tid, '5120001', (753., 393., 60., 57.), .9, action, ts, ts if seen is None else seen,
                      (0., 0.), world=world)


def frame(value=0):
    return np.full((768, 1366, 4), value, np.uint8)


def test_spawn_points_reads_mob_life():
    doc = {'life': [{'type': 'm', 'id': '5120001', 'x': 5, 'cy': -397}, {'type': 'n', 'id': '1', 'x': 1, 'cy': 2},
                    {'type': 'm', 'id': 100101, 'x': 2, 'y': 3}, {'type': 'm', 'x': 'bad'}]}
    assert spawn_points(doc) == [(5., -397., '5120001'), (2., 3., '0100101')]


def test_new_track_on_spawn_point_saves_before_and_after(tmp_path):
    capture = SpawnCapture(tmp_path, lambda: [POINT, (5000., 0., '5120001')], pre_s=1., post_s=.25)
    ts = 0.
    while ts < 1.2:
        capture.observe(frame(int(ts*100)), ts, PROJECTION, [], mode='stationary', frame_id=int(ts*12))
        ts += 1/12
    first = ts
    while ts < first + .4:
        capture.observe(frame(), ts, PROJECTION, [mob(7, ts)], mode='stationary', frame_id=99, feet_screen=(683., 450.))
        ts += 1/12
    assert capture.close() and capture.saved == 1
    folder = next(tmp_path.iterdir())
    meta = json.loads((folder/'meta.json').read_text(encoding='utf-8'))
    dts = [f['dt'] for f in meta['frames']]
    assert meta['track_id'] == 7 and meta['spawn_mob_id'] == '5120001' and meta['index'] == 0
    assert min(dts) <= -0.9 and max(dts) >= .25
    assert meta['frames'][0]['origin'] == [783 - 100, 450 - 200]
    assert len(list(folder.glob('*.png'))) == len(dts)


def test_not_spawn_point_not_real_detection_idle_or_no_projection(tmp_path):
    capture = SpawnCapture(tmp_path, lambda: [POINT], pre_s=.5, post_s=0.)
    capture.observe(frame(), 0., PROJECTION, [], mode='stationary')
    assert capture.observe(frame(), .1, PROJECTION, [mob(1, .1, world=(1200., -397.))], mode='stationary') == 0
    assert capture.observe(frame(), .2, PROJECTION, [mob(2, .2, seen=.15)], mode='stationary') == 0
    assert capture.observe(frame(), .3, PROJECTION, [mob(3, .3, action='die1')], mode='stationary') == 0
    assert capture.observe(frame(), .4, PROJECTION, [mob(4, .4)], mode='idle') == 0
    capture.observe(frame(), .5, None, [mob(5, .5)], mode='stationary')
    assert capture.observe(frame(), .6, PROJECTION, [mob(5, .6)], mode='stationary') == 0   # 同一条轨迹只看第一次
    capture.close()
    assert capture.saved == 0


def test_limits_and_config(tmp_path):
    capture = SpawnCapture(tmp_path, lambda: [POINT], max_per_run=0)
    capture.observe(frame(), 0., PROJECTION, [], mode='stationary')
    capture.observe(frame(), .1, PROJECTION, [mob(1, .1)], mode='stationary')
    assert capture.suppressed == 1
    assert from_config(tmp_path, {}, list) is None
    enabled = from_config(tmp_path, {'diagnostics': {'spawn_capture': {'enabled': True, 'limit_mb': 1}}}, list)
    assert enabled.directory == tmp_path/'shots'/'spawn_seq' and enabled.limit_bytes == 2**20
