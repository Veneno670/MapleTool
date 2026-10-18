"""人物识别包入口。

``SelfTracker`` 与 ``OtherDotDetector`` 依赖 OpenCV，用惰性导入：这样
``from src.player.contract import TrackingContext`` 只加载标准库部分，小地图与感知快照可以
安全地共享契约而不互相牵连。
"""

from src.player.contract import OtherDot, OtherRegion, SelfObservation, TrackingContext

__all__ = ['SelfTracker', 'SelfObservation', 'TrackingContext', 'OtherDot', 'OtherDotDetector']


def __getattr__(name):
    if name == 'SelfTracker':
        from src.player.tracker import SelfTracker
        return SelfTracker
    if name == 'OtherDotDetector':
        from src.player.others import OtherDotDetector
        return OtherDotDetector
    raise AttributeError(f'人物识别包没有 {name!r}；可用：{sorted(__all__)}')
