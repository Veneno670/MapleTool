"""M7 数据契约；模拟后端和注入式核心适配准备层共享，不依赖主程序。"""
from dataclasses import dataclass
from typing import Protocol
import numpy as np


@dataclass(frozen=True)
class FrameView:
    frame_id: int
    timestamp: float
    image: np.ndarray
    overlay: np.ndarray | None = None
    overlay_frame_id: int | None = None

    def __post_init__(self):
        if self.overlay is not None and self.overlay_frame_id != self.frame_id:
            raise ValueError("标注必须来自同一帧")
        for name in ("image", "overlay"):
            value = getattr(self, name)
            if value is not None:
                if value.dtype != np.uint8 or value.ndim != 3 or value.shape[2] != 3:
                    raise ValueError("画面必须为 uint8 BGR 三通道")
                if name == "overlay" and value.shape != self.image.shape:
                    raise ValueError("标注尺寸与原图不同")
                copied = value.copy()
                copied.setflags(write=False)
                object.__setattr__(self, name, copied)


@dataclass(frozen=True)
class UiSnapshot:
    timestamp: float
    system: dict
    combat: dict
    perception: dict
    topology: dict
    frame: FrameView | None = None


@dataclass(frozen=True)
class UiEvent:
    timestamp: float
    kind: str
    payload: dict


class Backend(Protocol):
    def capabilities(self) -> dict[str, str]: ...
    def cancel_auto_resume(self) -> dict: ...
    def list_patrol_routes(self) -> list[dict]: ...
    def save_patrol_route(self, route: dict) -> dict: ...
    def snapshot(self) -> UiSnapshot: ...
    def set_allowed(self, value: bool) -> None: ...
    def start_combat(self, strategy: str, request_id: int, route: str | None = None) -> dict: ...
    def cancel_start(self, request_id: int) -> None: ...
    def stop_combat(self) -> dict: ...
    def emergency_stop(self, reason: str) -> None: ...
    def drain_events(self, limit: int) -> list[UiEvent]: ...
    def close(self) -> None: ...

