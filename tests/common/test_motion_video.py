"""Evidence video: rolling pre-roll, triggers, clip assembly and limits."""
import json
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from src.common.motion_video import MotionVideo, from_config


class Clock:
    def __init__(self):
        self.t = 100.

    def __call__(self):
        return self.t


class Capture:
    def __init__(self):
        self.frame_id = 0

    def get_frame(self):
        self.frame_id += 1
        image = np.full((120, 200, 3), self.frame_id % 255, np.uint8)
        return SimpleNamespace(image=image, frame_id=self.frame_id, timestamp=0.)

    @property
    def latest(self):
        return self.get_frame()


def recorder(tmp_path, state, **kwargs):
    clock = Clock()
    events = []
    item = MotionVideo(tmp_path/'motion', Capture(), lambda: dict(state), fps=10, pre_s=2, post_s=1,
                       max_clip_s=5, min_gap_s=3, emit=events.append, clock=clock, **kwargs)
    return item, clock, events


def run(item, clock, state, seconds, **changes):
    state.update(changes)
    for _ in range(round(seconds*10)):
        clock.t += .1
        item.sample()


def written(item):
    clips = []
    while not item._writes.empty():
        clip = item._writes.get()
        clips.append(item._persist(clip))
    return clips


def base_state():
    return dict(running=True, keys=frozenset(), x=-200., platform=18, self_position='visual',
                self_reason='nametag_text')


def test_reverse_motion_saves_pre_and_post_roll(tmp_path):
    state = base_state()
    item, clock, events = recorder(tmp_path, state)
    run(item, clock, state, 3)                                   # pre-roll fills to 2 s
    push(item, clock, state, 'right', -100., -140.)              # first push: not recorded alone
    run(item, clock, state, .3, keys=frozenset({'left'}), x=-200.)
    for x in (-180., -160., -150.):                              # second push within 10 s
        run(item, clock, state, .2, x=x)
    run(item, clock, state, 1.5, keys=frozenset())
    (video,) = written(item)
    meta = json.loads(video.with_suffix('.json').read_text(encoding='utf-8'))
    assert [t['reason'] for t in meta['triggers']] == ['reverse_motion']
    assert meta['triggers'][0]['direction'] == 'left' and meta['triggers'][0]['moved_back'] >= 32
    assert meta['triggers'][0]['offset_s'] >= 1.9                # ~2 s of footage before the trigger
    assert 25 <= meta['frames'] <= 35 and meta['samples'][0]['keys'] == []
    capture = cv2.VideoCapture(str(video))
    assert capture.isOpened() and capture.read()[0]
    capture.release()
    assert events and events[0]['reasons'] == ['reverse_motion']


def test_walk_stall_event_and_extension(tmp_path):
    state = base_state()
    item, clock, _ = recorder(tmp_path, state)
    run(item, clock, state, 1)
    item.on_event({'type': 'combat', 'kind': 'action_result', 'owner': 'flower',
                   'reason': '按住right 1.2s 不动（撞墙或卡住）'})
    item.on_event({'type': 'combat', 'kind': 'action_result', 'reason': 'chase_engage'})   # ignored
    run(item, clock, state, .8)
    item.trigger('reverse_motion', {'x': 1})                     # extends the running clip
    run(item, clock, state, 1.5)
    (video,) = written(item)
    meta = json.loads(video.with_suffix('.json').read_text(encoding='utf-8'))
    assert [t['reason'] for t in meta['triggers']] == ['walk_stalled', 'reverse_motion']
    assert meta['triggers'][0]['owner'] == 'flower' and meta['duration_s'] >= 2.5


def test_self_lost_after_lost_s_and_gap_limits(tmp_path):
    state = base_state()
    item, clock, _ = recorder(tmp_path, state)
    run(item, clock, state, 1)
    run(item, clock, state, 4.6, self_position='unusable', self_reason='identity_conflict')
    assert item.saved == 0                                       # 4.6 s is not yet a loss
    run(item, clock, state, .6)
    run(item, clock, state, 1.2, self_position='visual')
    assert item.saved == 1
    item.trigger('reverse_motion')                               # within min_gap_s
    run(item, clock, state, .2)
    assert item.saved == 1 and item.suppressed == 1
    (video,) = written(item)
    meta = json.loads(video.with_suffix('.json').read_text(encoding='utf-8'))
    assert meta['triggers'][0]['reason'] == 'self_lost' and meta['triggers'][0]['seconds'] >= 5


def test_idle_session_records_nothing_and_flushes_partial_clip(tmp_path):
    state = base_state()
    item, clock, _ = recorder(tmp_path, state)
    run(item, clock, state, 1, running=False)
    assert not item._buffer
    run(item, clock, state, 1, running=True)
    item.trigger('walk_stalled')
    run(item, clock, state, .3)
    run(item, clock, state, .1, running=False)                   # stop mid-clip
    (video,) = written(item)
    assert video.is_file()


def test_max_per_run_and_disabled_config(tmp_path):
    state = base_state()
    item, clock, _ = recorder(tmp_path, state, max_per_run=1)
    run(item, clock, state, 1)
    item.trigger('walk_stalled'); run(item, clock, state, 1.2)
    run(item, clock, state, 4)
    item.trigger('walk_stalled'); run(item, clock, state, .2)
    assert item.saved == 1 and item.suppressed == 1
    assert from_config(tmp_path, {'diagnostics': {'motion_video': {'enabled': False}}}, None, dict) is None
    with pytest.raises(ValueError):
        MotionVideo(tmp_path, None, dict, pre_s=50, post_s=20, max_clip_s=60)


def test_core_status_reads_session_keys_pose_and_identity():
    from src.core import ConsoleCore as Core
    pose = SimpleNamespace(ok=True, raw_x=-208., platform_id=18)
    me = SimpleNamespace(position='estimated', reason='world_camera_estimate')
    snapshot = SimpleNamespace(observation=SimpleNamespace(pose=pose), self_obs=me)
    core = SimpleNamespace(combat=SimpleNamespace(running=True, paused=None),
                           perception=SimpleNamespace(latest=snapshot),
                           driver=SimpleNamespace(active={'left', 'attack'}))
    status = Core._motion_status(core)
    assert status == dict(running=True, keys=frozenset({'left', 'attack'}), x=-208., platform=18,
                          self_position='estimated', self_reason='world_camera_estimate')
    core.combat.paused = 'focus_lost'
    core.perception.latest = None
    status = Core._motion_status(core)
    assert not status['running'] and status['x'] is None and status['self_position'] is None


def clip_for(item, clock, state):
    run(item, clock, state, 1)
    item.trigger('walk_stalled')
    run(item, clock, state, 1.2)
    return item._writes.get_nowait()


def test_writes_wait_while_lie_detector_is_busy(tmp_path):
    import time
    state, busy = base_state(), {'on': True}
    item, clock, events = recorder(tmp_path, state, busy=lambda: busy['on'])
    clip = clip_for(item, clock, state)
    item._writes.put(clip)
    import threading
    item._writer = threading.Thread(target=item._write_loop, daemon=True)
    item._writer.start()
    time.sleep(1.2)
    assert not list((tmp_path/'motion').glob('*.avi')) if (tmp_path/'motion').exists() else True
    busy['on'] = False                                           # minigame over
    deadline = time.monotonic()+5
    while not events and time.monotonic() < deadline:
        time.sleep(.05)
    (video,) = (tmp_path/'motion').glob('*.avi')
    meta = json.loads(video.with_suffix('.json').read_text(encoding='utf-8'))
    assert meta['write_deferred_s'] >= 1
    item._writes.put(None)
    item._writer.join(2)


def test_close_does_not_wait_for_lie_detector(tmp_path):
    import threading, time
    state = base_state()
    item, clock, _ = recorder(tmp_path, state, busy=lambda: True)
    clip = clip_for(item, clock, state)
    item._writes.put(clip)
    item._writer = threading.Thread(target=item._write_loop, daemon=True)
    item._writer.start()
    started = time.monotonic()
    assert item.close(timeout=5)
    assert time.monotonic()-started < 3 and list((tmp_path/'motion').glob('*.avi'))


def test_core_busy_follows_lie_detector_state():
    from src.core import ConsoleCore as Core
    for value, busy in (('IDLE', False), ('COUNTDOWN', True), ('ACTIVE', True), ('COOLDOWN', True)):
        core = SimpleNamespace(lie_detector=SimpleNamespace(state=SimpleNamespace(value=value)))
        assert Core._lie_detector_busy(core) is busy


def push(item, clock, state, key, start, end):
    """Hold one direction and get pushed the other way from start to end."""
    run(item, clock, state, .2, keys=frozenset(), x=start)
    run(item, clock, state, .2, keys=frozenset({key}), x=start)
    run(item, clock, state, .3, x=end)
    run(item, clock, state, .2, keys=frozenset())


def test_ordinary_knockback_is_not_recorded(tmp_path):
    state = base_state()
    item, clock, _ = recorder(tmp_path, state)
    run(item, clock, state, 1)
    push(item, clock, state, 'left', -200., -152.)               # one 48-unit knockback
    run(item, clock, state, 11)                                  # next one outside the 10 s window
    push(item, clock, state, 'right', -100., -132.)
    run(item, clock, state, 2)
    assert item.saved == 0 and not written(item)


def test_two_knockbacks_within_ten_seconds_are_recorded(tmp_path):
    state = base_state()
    item, clock, _ = recorder(tmp_path, state)
    run(item, clock, state, 1)
    push(item, clock, state, 'left', -200., -168.)
    run(item, clock, state, 3)
    push(item, clock, state, 'right', -100., -136.)
    run(item, clock, state, 1.5)
    (video,) = written(item)
    trigger = json.loads(video.with_suffix('.json').read_text(encoding='utf-8'))['triggers'][0]
    assert trigger['recent_reversals'] == 2 and trigger['direction'] == 'right'


def test_single_big_push_is_not_recorded(tmp_path):
    """11-05: single 64–80 unit knockbacks were all mob hits while walking."""
    state = base_state()
    item, clock, _ = recorder(tmp_path, state)
    run(item, clock, state, 1)
    run(item, clock, state, .2, keys=frozenset({'left'}), x=-200.)
    for x in (-166., -150., -120., -100.):                       # pushed back 100 in one hold
        run(item, clock, state, .2, x=x)
    run(item, clock, state, 1.5, keys=frozenset())
    assert item.saved == 0 and not written(item)
