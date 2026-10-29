"""人物识别包：数据契约、角色模板工具与识别实现（standalone）。

契约只用标准库；依赖 OpenCV 的识别实现在 ``src.player.standalone`` 下按需导入，
这样 ``from src.player.contract import TrackingContext`` 不会连带加载跟踪器。
"""

from src.player.contract import OtherDot, SelfObservation, TrackingContext

__all__ = ['SelfObservation', 'TrackingContext', 'OtherDot']
