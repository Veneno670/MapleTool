"""成对发布同一帧及其定位，避免摄像机移动时混用两个时刻的坐标。"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass, replace

from src.capture.capture import FramePacket
from src.world.localizer import Pose

# 定点上下文关闭的原因：区分“动作线程暂时占用”和“已经退出定点/会话”，
# 后者必须立即停止位置输出，不能靠数秒 TTL 猜测（02A §4、§9.2）。
STATIONARY_REASONS = ('', 'worker', 'pose', 'off_anchor', 'session', 'paused')


@dataclass(frozen=True)
class FrameObservation:
    packet: FramePacket
    pose: Pose
    keys: frozenset[str]
    facing: str
    stationary_allowed: bool = False
    stationary_reason: str = ''      # '' 表示处于定点上下文；其余见 STATIONARY_REASONS
    stationary_session: int = 0      # 定点会话标识；变化即视为换会话，必须重置锚点

    def brief(self) -> dict:
        return {"frame_id": self.packet.frame_id, "timestamp": self.packet.timestamp,
                "backend": self.packet.backend, "pose": self.pose.brief(),
                "keys": sorted(self.keys), "facing": self.facing,
                "stationary": {'allowed': bool(self.stationary_allowed),
                               'reason': self.stationary_reason,
                               'session': int(self.stationary_session)}}


class ObservationStore:
    def __init__(self):
        self._lock = threading.Lock()
        self._latest: FrameObservation | None = None

    @property
    def latest(self) -> FrameObservation | None:
        with self._lock:
            return self._latest

    def publish(self, packet: FramePacket, pose: Pose, keys, facing: str, stationary_allowed=False,
                stationary_reason: str = '', stationary_session: int = 0) -> bool:
        if not math.isfinite(packet.timestamp) or packet.timestamp != pose.t:
            raise ValueError("截图与 Pose 必须来自同一帧")
        if stationary_reason not in STATIONARY_REASONS:
            raise ValueError(f"未知定点上下文原因: {stationary_reason!r}")
        if not isinstance(stationary_session, int) or isinstance(stationary_session, bool):
            raise ValueError("定点会话标识必须是整数")
        # WGC 缓冲可能由别的消费者持有；给感知与 HTTP 读取者独立的只读像素。
        pixels = packet.image.copy()
        pixels.setflags(write=False)
        snapshot = FrameObservation(replace(packet, image=pixels), pose, frozenset(keys), facing,
                                    stationary_allowed, stationary_reason, stationary_session)
        with self._lock:
            if self._latest and self._latest.packet.timestamp >= packet.timestamp:
                return False
            self._latest = snapshot
        return True
