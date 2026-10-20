"""人物识别包（06A）。

契约只用标准库；依赖 OpenCV 的 ``SelfTracker`` / ``OtherDotDetector`` 按需导入，
这样 ``from src.player.contract import TrackingContext`` 不会连带加载跟踪器。
"""

from src.player.contract import OtherDot, SelfObservation, TrackingContext

__all__ = ['SelfTracker', 'SelfObservation', 'TrackingContext', 'OtherDot', 'OtherDotDetector']


def __getattr__(name):
    if name == 'SelfTracker':
        from src.player.tracker import SelfTracker
        return SelfTracker
    if name == 'OtherDotDetector':
        from src.player.others import OtherDotDetector
        return OtherDotDetector
    raise AttributeError(name)
