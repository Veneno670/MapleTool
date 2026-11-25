from types import SimpleNamespace as NS

from src.anticheat.detector import AntiCheatLoop
from src.anticheat.tracker.state_machine import DetectorState
from src.capture.capture import CaptureManager


def manager(**capture):
    return CaptureManager({'capture': capture}, windows=None)


def test_idle_copy_interval_and_fast_mode_switch_live_backend():
    capture = manager(wgc_idle_interval_ms=30)
    capture._wgc = NS(min_copy_s=None)
    capture.set_fast(True)
    assert capture._wgc.min_copy_s == 0.
    capture.set_fast(False)
    assert capture._wgc.min_copy_s == .03
    assert capture._copy_interval() == .03


def test_default_config_without_key_never_throttles():
    capture = manager()
    assert capture._copy_interval() == 0.


def test_anticheat_loop_requests_full_rate_only_outside_idle():
    calls = []
    states = iter([DetectorState.IDLE, DetectorState.COUNTDOWN])

    class Monitor:
        period = 0.

        @property
        def state(self):
            return next(states)

    class Capture:
        def get_frame(self):
            return None

        def set_fast(self, fast):
            calls.append(fast)
            if len(calls) == 2:
                loop.stop()

    loop = AntiCheatLoop(Capture(), Monitor())
    loop.run()
    assert calls == [False, True]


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
    loop.run()
    e = loop.last_episode
    assert e['frames'] == 3 and e['stale_polls'] == 1      # 帧 1、2、3 处理；第二次拿到帧 2 是空转
    assert e['capture_gap_ms'][0] == 18.0
