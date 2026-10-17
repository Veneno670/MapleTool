"""成对发布同一帧及其定位，避免摄像机移动时混用两个时刻的坐标。"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass, replace

from src.capture.capture import FramePacket
from src.world.localizer import Pose


@dataclass(frozen=True)
class FrameObservation:
    packet: FramePacket
    pose: Pose
    keys: frozenset[str]
    facing: str
    stationary_allowed: bool = False

    def brief(self) -> dict:
        return {"frame_id": self.packet.frame_id, "timestamp": self.packet.timestamp,
                "backend": self.packet.backend, "pose": self.pose.brief(),
                "keys": sorted(self.keys), "facing": self.facing}


class ObservationStore:
    def __init__(self):
        self._lock = threading.Lock()
        self._latest: FrameObservation | None = None

    @property
    def latest(self) -> FrameObservation | None:
        with self._lock:
            return self._latest

    def publish(self, packet: FramePacket, pose: Pose, keys, facing: str, stationary_allowed=False) -> bool:
        if not math.isfinite(packet.timestamp) or packet.timestamp != pose.t:
            raise ValueError("截图与 Pose 必须来自同一帧")
        # WGC 缓冲可能由别的消费者持有；给感知与 HTTP 读取者独立的只读像素。
        pixels = packet.image.copy()
        pixels.setflags(write=False)
        snapshot = FrameObservation(replace(packet, image=pixels), pose, frozenset(keys), facing,
                                    stationary_allowed)
        with self._lock:
            if self._latest and self._latest.packet.timestamp >= packet.timestamp:
                return False
            self._latest = snapshot
        return True
