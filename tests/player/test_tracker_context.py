"""The host gives the native localizer the same context the reference lab does."""
import json
import time
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from src.player.standalone.tracker import StandaloneSelfTracker, camera_bounds
from tests.player.test_name_text_box import plate


def write_map(root, map_id, info):
    (root/map_id).mkdir(parents=True)
    (root/map_id/'map.json').write_text(json.dumps(dict(map_id=map_id, info=info)), encoding='utf-8')


def test_camera_bounds_come_from_wz_vr_fields(tmp_path):
    write_map(tmp_path, '103000202', dict(VRTop=-400, VRLeft=-550, VRBottom=570, VRRight=3240))
    assert camera_bounds('103000202', tmp_path) == dict(left=-550., right=3240., top=-400., bottom=570.)


@pytest.mark.parametrize('info', [{}, dict(VRLeft=10, VRRight=5, VRTop=0, VRBottom=100), dict(VRLeft='x')])
def test_maps_without_valid_vr_keep_empty_bounds(tmp_path, info):
    write_map(tmp_path, '200010111', info)
    assert camera_bounds('200010111', tmp_path) == {}
    assert camera_bounds('999', tmp_path) == {}            # missing map.json


def pose(now):
    minimap = SimpleNamespace(ok=True, timestamp=now, ambiguous=False, offset_from_hold=False,
                              confidence=1., inner_box=(6, 72, 130, 103))
    return SimpleNamespace(ok=True, t=now, raw_x=-208., x=-210., feet_y=-397., step=(16., 16.),
                           minimap=minimap, others=())


def tracker(tmp_path, map_id):
    templates = tmp_path/'tpl'; templates.mkdir()
    (templates/'nametag.png').write_bytes(cv2.imencode('.png', plate())[1].tobytes())
    (templates/'meta.json').write_text(json.dumps(dict(feet_offset=[0, -12], client_size=[1366, 768])),
                                       encoding='utf-8')
    item = StandaloneSelfTracker(templates, {}, 1., [], map_id=map_id, maps_root=tmp_path/'maps')
    assert item.ready, item.missing
    return item


@pytest.mark.parametrize('keys, moving', [((), False), (('left',), True), (('right', 'attack'), True),
                                          (('left', 'right'), False), (('attack',), False)])
def test_direction_input_sets_horizontal_moving(tmp_path, keys, moving):
    item = tracker(tmp_path, '1')
    try:
        now = time.perf_counter()
        item.update(np.zeros((768, 1366, 3), np.uint8), pose(now), SimpleNamespace(session=1), now, 1, keys=keys)
        assert item._context['horizontal_moving'] is moving
    finally:
        item.close()


def test_bounds_follow_map_change(tmp_path):
    write_map(tmp_path/'maps', 'a', dict(VRLeft=-100, VRRight=900, VRTop=-300, VRBottom=200))
    write_map(tmp_path/'maps', 'b', {})
    item = tracker(tmp_path, 'a')
    try:
        frame, ctx = np.zeros((768, 1366, 3), np.uint8), SimpleNamespace(session=1)
        now = time.perf_counter(); item.update(frame, pose(now), ctx, now, 1)
        assert item._context['camera_bounds']['right'] == 900.
        item.map_id = 'b'                                    # engine.replace_mobs reassigns it
        now = time.perf_counter(); item.update(frame, pose(now), ctx, now, 2)
        assert item._context['camera_bounds'] == {}
    finally:
        item.close()


def stale(now):
    item = pose(now)
    item.minimap.ambiguous = True                            # any not-fresh minimap frame
    return item


def test_brief_stale_frames_keep_identity_state(tmp_path):
    """20:47 run: one 208 ms frame made the next frame 0.273 s old and the old
    adapter wiped camera + identity, costing 4 s. Brief outages must not."""
    item = tracker(tmp_path, '1')
    resets = []
    native_reset = item.native.reset_player_tracking
    item.native.reset_player_tracking = lambda: (resets.append(1), native_reset())[1]
    try:
        frame, ctx = np.zeros((768, 1366, 3), np.uint8), SimpleNamespace(session=1)
        now = time.perf_counter(); item.update(frame, pose(now), ctx, now, 1)
        resets.clear()
        for i, dt in enumerate((0., .2, .45)):              # stale for 0.45 s
            result = item.update(frame, stale(now+dt), ctx, now+dt, 2+i)
            assert result.position == 'unusable' and result.reason == 'minimap_unreliable'
        assert resets == []
        later = time.perf_counter(); item.update(frame, pose(later), ctx, later, 9)
        item.update(frame, stale(later), ctx, later, 10)
        assert resets == []                                  # fresh frame restarted the window
    finally:
        item.close()


def test_real_outage_still_clears_identity_state(tmp_path):
    item = tracker(tmp_path, '1')
    resets = []
    native_reset = item.native.reset_player_tracking
    item.native.reset_player_tracking = lambda: (resets.append(1), native_reset())[1]
    try:
        frame, ctx = np.zeros((768, 1366, 3), np.uint8), SimpleNamespace(session=1)
        now = time.perf_counter(); item.update(frame, pose(now), ctx, now, 1)
        item._last_seen = item._last_strong = now
        resets.clear()
        item.update(frame, stale(now), ctx, now, 2)
        item.update(frame, stale(now+.6), ctx, now+.6, 3)   # longer than stale_reset_s
        assert resets == [1] and item._last_seen is None and item._last_strong is None
    finally:
        item.close()
