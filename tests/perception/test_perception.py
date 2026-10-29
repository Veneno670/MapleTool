"""感知集成的同帧契约；不接触真实窗口或输入。"""

from dataclasses import FrozenInstanceError

import numpy as np
import pytest

from src.capture.capture import FramePacket
from src.world.localizer import Pose
from src.perception.observation import ObservationStore


def test_observation_preserves_matching_frame_and_pose():
    store = ObservationStore()
    packet = FramePacket(np.full((5, 7, 3), 20, np.uint8), 12.5, 8, "wgc")
    pose = Pose(True, "", 12.5, 100, 200, 104, 240, 3)
    store.publish(packet, pose, {"left"}, "left")
    snap = store.latest
    assert snap.packet.frame_id == 8 and snap.pose.x == 104
    assert snap.brief()["timestamp"] == 12.5
    assert snap.brief()["keys"] == ["left"]
    packet.image[:] = 99
    assert int(snap.packet.image[0, 0, 0]) == 20
    with pytest.raises(ValueError):
        snap.packet.image[0, 0] = 2
    with pytest.raises(FrozenInstanceError):
        snap.facing = "right"


def test_observation_rejects_pose_from_another_frame():
    store = ObservationStore()
    packet = FramePacket(np.zeros((5, 7, 3), np.uint8), 12.5, 8, "wgc")
    with pytest.raises(ValueError, match="同一帧"):
        store.publish(packet, Pose(True, "", 12.4), set(), "right")
    assert store.latest is None


def test_observation_does_not_replace_newer_frame_with_older_one():
    store = ObservationStore()
    pixels = np.zeros((5, 7, 3), np.uint8)
    assert store.publish(FramePacket(pixels, 2.0, 2, "wgc"), Pose(False, "缺黄点", 2.0), set(), "right")
    assert not store.publish(FramePacket(pixels, 1.0, 1, "wgc"), Pose(True, "", 1.0), set(), "right")
    assert store.latest.packet.timestamp == 2.0
