"""SceneCamera 两阶段多样化回退 + SelfTracker 失焦局部姓名续接单元测试。"""
from __future__ import annotations

from types import SimpleNamespace
import cv2
import numpy as np

from src.player.tracking.camera import SceneCamera
from src.player.tracking.tracker import DEFAULTS, SelfTracker


def _textured_scene(h=900, w=1600, seed=7):
    """生成带自然纹理的 BGRA 静态地图底图：底部极高对比度（模拟动态岩浆区），中上部适中纹理。"""
    rng = np.random.default_rng(seed)
    base = np.full((h, w, 4), 255, dtype=np.uint8)
    base[:, :, :3] = rng.integers(80, 170, size=(h, w, 3), dtype=np.uint8)
    # 底部 220px 放超高对比度高频纹理，使其霸占所有首选 patch 排名
    base[h - 220:, :, :3] = (rng.integers(0, 2, size=(220, w, 3), dtype=np.uint8) * 255)
    return base


def test_scene_camera_fallback_recovers_when_top_texture_strip_is_occluded():
    """首选 10 块全落入动态岩浆/UI 遮挡区时，第二阶段分层多样化 patch 仍能精确锁定镜头偏移。"""
    scene = _textured_scene()
    cam = SceneCamera(scene, (0, 0))
    true_ox, true_oy = 120, 80
    vw, vh = 1000, 600
    frame = scene[true_oy:true_oy + vh, true_ox:true_ox + vw, :3].copy()
    # 把底部 220px 全部替换为完全不同的随机动态纹理（模拟岩浆流动 + 任务栏/宠物遮挡）
    rng = np.random.default_rng(999)
    frame[vh - 220:, :, :] = rng.integers(0, 256, size=(220, vw, 3), dtype=np.uint8)
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

    got = cam.locate(gray, (true_ox + 15, true_oy - 10))
    assert got is not None
    (ox, oy), inliers, _ = got
    assert abs(ox - true_ox) <= 1.0 and abs(oy - true_oy) <= 1.0
    assert inliers >= cam.MIN_INLIERS


def test_self_tracker_local_name_continuation_avoids_camera_lost_blind_gap():
    """镜头短暂失焦（predicted=None）时，若人物已锁定，应在上一帧脚底附近做局部姓名续接，不掉进 0.2s 全屏节流空窗。"""
    calls = []

    def fake_read(frame, roi=None):
        calls.append(roi)
        if roi is not None:
            return [SimpleNamespace(x=480.0, y=318.0, score=0.95)]
        return []

    tracker = SelfTracker.__new__(SelfTracker)
    tracker.cfg = dict(DEFAULTS)
    tracker.reader = SimpleNamespace(shape=(14, 40), read=fake_read)
    tracker.name_to_feet = (20.0, -8.0)
    tracker._locked = True
    tracker._last_feet = (500.0, 310.0)
    tracker._last_seen = 10.0
    tracker._last_strong = 10.0
    tracker._next_full_search = 10.19  # 距上次全屏扫描还在 0.2s 节流期内
    tracker._in_ui = lambda x, y: False

    frame = np.zeros((768, 1366, 3), dtype=np.uint8)
    hit = tracker._read_name(frame, predicted=None, error=None, timestamp=10.03, shape=(768, 1366))
    assert hit is not None and hit.x == 480.0
    assert len(calls) == 1 and calls[0] is not None

    # 超过 camera_lost_name_s 时停止局部续接（且在全屏节流窗口内不扫描）
    calls.clear()
    tracker._next_full_search = 11.6
    hit_late = tracker._read_name(frame, predicted=None, error=None, timestamp=11.5, shape=(768, 1366))
    assert hit_late is None and calls == []
