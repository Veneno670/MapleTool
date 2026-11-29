"""VisionLoop 测谎期间降频：小地图定位降到配置的次数，退出后立即叫醒。"""
import time
from types import SimpleNamespace

from src.world.vision_loop import VisionLoop
from src.player.contract import TrackingContext


def _core(stamps):
    pose = SimpleNamespace(ok=True, reason='', platform_id=1, rope_id=None)
    frame_id = iter(range(10**6))
    capture = SimpleNamespace(get_frame=lambda: SimpleNamespace(backend='wgc', frame_id=next(frame_id),
                                                                image=None, timestamp=time.perf_counter()))

    def update(image, ts):
        stamps.append(time.perf_counter())
        return pose
    return SimpleNamespace(cfg={}, localizer=SimpleNamespace(update=update), capture=capture,
                           timings=SimpleNamespace(add=lambda *a: None),
                           combat=SimpleNamespace(tracking_context=lambda: TrackingContext('paused', 1)),
                           driver=SimpleNamespace(active=set(), facing='right'),
                           observations=SimpleNamespace(publish=lambda *a: True))


def test_vision_throttles_during_lie_detector_and_wakes_on_exit():
    stamps = []
    loop = VisionLoop(_core(stamps), 30.)
    loop.set_lie_detector(True, 10.)
    assert loop.throttled
    loop.start()
    try:
        time.sleep(1.05)
        slow = len(stamps)
        assert 8 <= slow <= 13
        exited = time.perf_counter()
        loop.set_lie_detector(False)
        deadline = exited + 1.
        while len(stamps) == slow and time.perf_counter() < deadline:
            time.sleep(.005)
        assert stamps[slow] - exited < .05          # 不等完 0.1s 周期
        time.sleep(.5)
        assert len(stamps) - slow >= 11 and not loop.throttled
    finally:
        loop.stop()
    assert not loop.is_alive()


def test_vision_zero_fps_means_no_throttle():
    loop = VisionLoop(_core([]), 30.)
    loop.set_lie_detector(True, 0.)
    assert not loop.throttled
    loop.set_lie_detector(True, 100.)
    assert loop._slow_period == loop.period
