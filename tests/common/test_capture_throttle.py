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
