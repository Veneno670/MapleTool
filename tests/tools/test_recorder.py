import io
import json

import cv2
import numpy as np

from tools.recorder.record import KeyLogger, KeyState, Recorder, parse_args


def test_recorder_saves_frames_with_keys_and_never_blocks_when_full(tmp_path):
    held = ['left']
    recorder = Recorder(tmp_path, 90, lambda: tuple(held), max_queue=2, clock=iter([1., 2., 3.]).__next__)
    frame = np.full((40, 60, 3), 128, np.uint8)
    assert recorder.offer(frame) and recorder.offer(frame)
    assert not recorder.offer(frame)          # 队列满：丢帧并计数，不阻塞取帧线程
    assert recorder.dropped == 1
    held[:] = ['attack']                      # 按键在入队时就定下，不受之后变化影响
    assert recorder.drain(0) and recorder.drain(0) and not recorder.drain(0)
    rows = [json.loads(line) for line in (tmp_path/'frames.jsonl').read_text(encoding='utf-8').splitlines()]
    assert [(r['i'], r['ts'], r['keys'], r['shape']) for r in rows] == [(0, 1., ['left'], [40, 60]),
                                                                       (1, 2., ['left'], [40, 60])]
    assert cv2.imread(str(tmp_path/'frames'/'000001.jpg')).shape == (40, 60, 3)


def test_recorder_skips_frames_the_cropper_rejects(tmp_path):
    recorder = Recorder(tmp_path, 90, tuple, crop=lambda image: None)
    recorder.offer(np.zeros((8, 8, 3), np.uint8))
    assert recorder.drain(0)
    assert (recorder.saved, recorder.rejected) == (0, 1)
    assert not (tmp_path/'frames.jsonl').exists()


def test_key_logger_records_only_changes():
    down = set()
    state = KeyState({'left': 'LEFT', 'attack': 'A'}, is_down=lambda phys: phys in down)
    logger = KeyLogger(state, None, clock=iter([1., 2., 3., 4.]).__next__)
    out = io.StringIO()
    logger.step(out)
    down.add('LEFT')
    logger.step(out)
    logger.step(out)
    down.clear()
    down.add('A')
    logger.step(out)
    events = [json.loads(line) for line in out.getvalue().splitlines()]
    assert events == [{'t': 2., 'key': 'left', 'down': True},
                      {'t': 4., 'key': 'attack', 'down': True}, {'t': 4., 'key': 'left', 'down': False}]


def test_default_rate_is_low():
    args = parse_args([])
    assert (args.fps, args.minutes) == (5., 15.)


def test_configured_game_keys_are_all_in_the_key_table():
    from tools.recorder.record import VK
    assert {'LEFT', 'RIGHT', 'UP', 'DOWN', 'ALT', 'A', 'SPACE'} <= set(VK)
