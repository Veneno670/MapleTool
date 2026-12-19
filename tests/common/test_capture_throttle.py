from types import SimpleNamespace as NS

from src.anticheat.detector import AntiCheatLoop
from src.anticheat.tracker.state_machine import DetectorState
from src.capture.capture import CaptureManager


def run_bounded(loop):
    # Independent of any capture callback, even if the loop swallows exceptions.
    from threading import Timer
    timeout = Timer(2, loop.stop)
    timeout.start()
    try:
        loop.run()
        assert timeout.is_alive(), '采集循环未按预期退出'
        assert not loop.last_error
    finally:
        timeout.cancel()
        timeout.join()


def test_card_reads_new_frames_without_legacy_throttling():
    import time
    import numpy as np
    area = (0, 0, 16, 16)
    info = NS(client=area, client_size=(16, 16), frame=area, window=area)
    raw = np.full((16, 16, 3), 100, np.uint8)
    frames = iter([1, 2])
    screen = NS(info=lambda: info, latest_raw=lambda: (raw, time.perf_counter(), next(frames)))
    capture = CaptureManager({'capture': {'wgc_idle_interval_ms': 1000}}, screen)
    assert capture.get_frame().frame_id == 1
    assert capture.get_frame().frame_id == 2
    assert capture.latest.frame_id == 2


def test_card_rejects_stale_frame_even_when_last_frame_was_valid():
    import time
    import numpy as np
    area = (0, 0, 16, 16)
    info = NS(client=area, client_size=(16, 16), frame=area, window=area)
    raw = np.full((16, 16, 3), 100, np.uint8)
    screen = NS(info=lambda: info, latest_raw=lambda: (raw, time.perf_counter(), 1))
    capture = CaptureManager({'capture': {}}, screen)
    valid = capture.get_frame()
    screen.latest_raw = lambda: (raw, time.perf_counter()-2, 2)
    assert valid and capture.get_frame() is None
    assert capture.latest is valid


def test_loop_polls_card_across_state_change_without_new_frames():
    calls = []
    monitor = NS(period=0., state=DetectorState.IDLE)

    def tick():
        calls.append(monitor.state)
        monitor.state = DetectorState.COUNTDOWN
        if len(calls) == 2:
            loop.stop()

    loop = AntiCheatLoop(NS(get_frame=lambda: None), monitor, on_tick=tick)
    run_bounded(loop)
    assert calls == [DetectorState.IDLE, DetectorState.COUNTDOWN]


def test_anticheat_loop_reports_episode_rhythm_when_back_to_idle():
    """测谎期间记录每帧处理耗时、采集间隔、帧龄与空转，回到待机时汇总一次（11-25 双机跟踪偏慢的定位用）。"""
    states = iter([DetectorState.COUNTDOWN, DetectorState.ACTIVE, DetectorState.ACTIVE,
                   DetectorState.ACTIVE, DetectorState.IDLE])
    frames = iter([1, 2, 2, 3, 3])

    class Monitor:
        period = 0.

        def check_frame(self, image, ts):
            pass

        @property
        def state(self):
            try:
                return next(states)
            except StopIteration:
                loop.stop()
                return DetectorState.IDLE

    class Capture:
        def get_frame(self):
            fid = next(frames, 3)
            return NS(backend='card', frame_id=fid, image=None, timestamp=fid * .018)

    loop = AntiCheatLoop(Capture(), Monitor())
    run_bounded(loop)
    e = loop.last_episode
    assert e['frames'] == 3 and e['stale_polls'] == 1      # 帧 1、2、3 处理；第二次拿到帧 2 是空转
    assert e['capture_gap_ms'][0] == 18.0
