"""成对发布同一帧及其定位，避免摄像机移动时混用两个时刻的坐标。"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass, replace

from src.capture.capture import FramePacket
from src.player.contract import TrackingContext
from src.world.localizer import Pose


@dataclass(frozen=True)
class FrameObservation:
    packet: FramePacket
    pose: Pose
    keys: frozenset[str]
    facing: str
    # 本帧的跟踪上下文：会话代号、运行模式与定点锚点；人物识别据此区分定点/巡逻/脱困/暂停。
    context: TrackingContext = TrackingContext('idle', 0)

    def brief(self) -> dict:
        return {"frame_id": self.packet.frame_id, "timestamp": self.packet.timestamp,
                "backend": self.packet.backend, "pose": self.pose.brief(),
                "keys": sorted(self.keys), "facing": self.facing,
                "context": self.context.brief()}


class ObservationStore:
    def __init__(self):
        self._lock = threading.Lock()
        self._latest: FrameObservation | None = None
        self._listeners = []

    def add_listener(self, callback):
        """每发布一帧新观测就调用一次（在发布线程里调用，回调必须很快返回）。"""
        self._listeners.append(callback)

    @property
    def latest(self) -> FrameObservation | None:
        with self._lock:
            return self._latest

    def publish(self, packet: FramePacket, pose: Pose, keys, facing: str,
                context: TrackingContext = TrackingContext('idle', 0)) -> bool:
        if not math.isfinite(packet.timestamp) or packet.timestamp != pose.t:
            raise ValueError("截图与 Pose 必须来自同一帧")
        if not isinstance(context, TrackingContext):
            raise ValueError("跟踪上下文必须是 TrackingContext")
        # 采集卡原始帧已标记只读时直接零拷贝透传；测试传入可写数组时拷贝一份冻结，防外部原地修改。
        if packet.image.flags.writeable:
            pixels = packet.image.copy()
            pixels.setflags(write=False)
        else:
            pixels = packet.image
        snapshot = FrameObservation(replace(packet, image=pixels), pose, frozenset(keys), facing,
                                    context)
        with self._lock:
            if self._latest and self._latest.packet.timestamp >= packet.timestamp:
                return False
            self._latest = snapshot
        for listener in list(self._listeners):
            listener()
        return True
