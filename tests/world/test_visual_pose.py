"""11-18：人物识别的镜头世界坐标代替小地图坐标（Localizer.apply_visual），以及移动控制在视觉定位下缩短的等待。"""
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from src.common.config import ROOT, load_config
from src.topology.builder import BuildParams, Physics
from src.topology.cache import load_or_build
from src.world.localizer import Localizer

FIX = Path(__file__).resolve().parents[1] / "fixtures"
MAP_DIR = ROOT / "data" / "maps" / "103010000"


def read(name):
    return cv2.imdecode(np.fromfile(str(FIX / name), np.uint8), cv2.IMREAD_COLOR)


@pytest.fixture()
def localizer():
    cfg = load_config()
    graph = load_or_build(MAP_DIR, Physics.from_cfg(cfg["physics"]), BuildParams.from_cfg(cfg["topology"]))
    return Localizer(MAP_DIR, graph, cfg)


def obs(ts, world):
    return SimpleNamespace(ts=ts, world_camera=world)


def test_visual_fix_replaces_minimap_position_for_the_same_frame(localizer):
    pose = localizer.update(read("minimap_stand.png"), 1.0)
    assert pose.ok and pose.platform_id == 14 and not pose.visual
    platform = localizer.graph.platforms[14]
    x = pose.x + 9.                                   # 镜头坐标与小地图差几 px
    y = platform.surface_y_at(x)
    refined = localizer.apply_visual(obs(1.0, (x, y)))
    assert refined.visual and refined.x == x and refined.platform_id == 14 and refined.visual_y == y
    assert refined.minimap_x == pose.x                # 纯小地图读数仍保留（人物识别学偏差用）
    assert localizer.latest is refined
    assert localizer.apply_visual(obs(0.9, (x, y))) is None      # 别的帧的结果不用


def test_visual_feet_above_surface_is_airborne_after_two_frames(localizer):
    frame = read("minimap_stand.png")
    pose = localizer.update(frame, 1.0)
    surface = localizer.graph.platforms[14].surface_y_at(pose.x)
    first = localizer.apply_visual(obs(1.0, (pose.x, surface-30.)))      # 起跳后离地 30px（小地图还在平台上）
    assert first.visual and first.platform_id == 14 and first.visual_y == surface-30.   # 单帧可能是读偏，先不信
    localizer.update(frame, 1.03)
    second = localizer.apply_visual(obs(1.03, (pose.x, surface-40.)))
    assert second.platform_id is None                                    # 连续两帧离地：起跳


def test_single_frame_vertical_glitch_does_not_leave_platform(localizer):
    frame = read("minimap_stand.png")
    pose = localizer.update(frame, 1.0)
    surface = localizer.graph.platforms[14].surface_y_at(pose.x)
    assert localizer.apply_visual(obs(1.0, (pose.x, surface-20.))).platform_id == 14   # 读名字偏了一行
    localizer.update(frame, 1.03)
    assert localizer.apply_visual(obs(1.03, (pose.x, surface-2.))).platform_id == 14


def test_waits_for_visual_result_then_falls_back_to_minimap(localizer):
    frame = read("minimap_stand.png")
    first = localizer.update(frame, 1.0)
    surface = localizer.graph.platforms[14].surface_y_at(first.x)
    refined = localizer.apply_visual(obs(1.0, (first.x, surface)))
    second = localizer.update(frame, 1.05)            # 刚有过视觉坐标：先不发布小地图位姿，等这一帧的识别结果
    assert localizer.latest is refined and not second.visual
    localizer.apply_visual(obs(1.05, None))           # 这一帧看不见：发布小地图位姿
    assert localizer.latest is second
    localizer.update(frame, 1.10)
    third = localizer.update(frame, 1.30)             # 等太久（> wait_s）没有识别结果：直接发布小地图位姿
    assert localizer.latest is third


def test_disabled_visual_keeps_minimap_pose(localizer):
    localizer.visual_enabled = False
    pose = localizer.update(read("minimap_stand.png"), 1.0)
    assert localizer.apply_visual(obs(1.0, (pose.x, pose.feet_y))) is None and localizer.latest is pose


def test_tracker_observation_carries_camera_world_only_when_visual():
    from src.player.contract import SelfObservation
    ok = SelfObservation(1., 1, 'locked', True, 'strong', 'visual', feet_screen=(10., 20.),
                         feet_world=(100., 200.), error_screen=(0., 0.), world_camera=(101., 199.))
    assert ok.brief()['world_camera'] == [101., 199.]
    with pytest.raises(ValueError, match='镜头世界坐标'):
        SelfObservation(1., 1, 'locked', False, 'none', 'estimated', feet_screen=(10., 20.),
                        feet_world=(100., 200.), error_screen=(5., 5.), world_camera=(101., 199.))
