from pathlib import Path

import cv2
import numpy as np
import pytest

from src.common.config import ROOT, load_config
from src.minimap.tracker import MinimapParams, find_canvas_boxes
from src.topology.builder import BuildParams, Physics
from src.topology.cache import load_or_build
from src.world.filter import InputAwareHorizontalKalman, KalmanParams
from src.world.localizer import Localizer

FIX = Path(__file__).resolve().parents[1] / "fixtures"
MAP_DIR = ROOT / "data" / "maps" / "103010000"


def read(name):
    return cv2.imdecode(np.fromfile(str(FIX / name), np.uint8), cv2.IMREAD_COLOR)


@pytest.fixture(scope="module")
def localizer():
    cfg = load_config()
    graph = load_or_build(MAP_DIR, Physics.from_cfg(cfg["physics"]),
                          BuildParams.from_cfg(cfg["topology"]))
    return Localizer(MAP_DIR, graph, cfg)


def test_canvas_box_found_in_real_frame():
    p = MinimapParams.from_cfg(load_config()["minimap"])
    assert (6, 72, 210, 129) in find_canvas_boxes(read("minimap_stand.png"), p)


def test_canvas_box_synthetic():
    p = MinimapParams.from_cfg(load_config()["minimap"])
    img = np.full((300, 400, 3), 40, np.uint8)
    cv2.rectangle(img, (20, 50), (220, 160), (255, 255, 255), 1)
    img[51:160, 21:220] = (90, 60, 30)
    assert (21, 51, 199, 109) in find_canvas_boxes(img, p)


def test_standing_pose(localizer):
    pose = localizer.update(read("minimap_stand.png"), 1.0)
    m = pose.minimap
    assert pose.ok and m.offset == (81, 0) and m.match_score > 0.9
    assert m.dot_local == pytest.approx((137.5, 42.5), abs=0.6)
    assert m.candidates == []                 # 涂鸦黄色被 canvas 掩码排除（F2）
    assert pose.platform_id == 14 and pose.feet_y == pytest.approx(696, abs=0.5)


def test_jump_pose_is_airborne(localizer):
    pose = localizer.update(read("minimap_jump.png"), 2.0)
    assert pose.ok and pose.platform_id is None and pose.rope_id is None
    assert pose.raw_y < 653 - 40


def kalman():
    cfg = load_config()
    return InputAwareHorizontalKalman(KalmanParams.from_cfg(cfg["kalman"], cfg["physics"]), 16.0)


def test_kalman_moves_continuously_with_input():
    k = kalman()
    k.correct(0.0, 0.0)
    k.set_direction(1, 0.0)
    xs = [k.correct(0.0 if t < 0.2 else 16.0, t) for t in np.arange(0.033, 0.4, 0.033)]
    assert all(b >= a for a, b in zip(xs, xs[1:]))      # 单调前进
    assert -8 <= xs[0] <= 8 and 8 <= xs[-1] <= 24       # 始终在量化区间内


def test_kalman_reanchors_on_jump_in_position():
    k = kalman()
    k.correct(0.0, 0.0)
    assert k.correct(500.0, 0.1) == 500.0


@pytest.mark.xfail(strict=True, reason='standalone 小地图在此截图找不到黄点（旧版 MinimapTracker 可以）；2026-10-29 退役旧版后保留为已知短板')
def test_on_rope_r9_near_top(localizer):
    """F10：挂在 R9 上端，小地图读数 x=-1310（绳 x=-1297，差 13 > 旧容差 12）。"""
    pose = localizer.update(read("minimap_rope_r9.png"), 3.0)
    assert pose.ok and pose.minimap.offset == (0, 0)
    assert pose.platform_id is None and pose.rope_id == 9 and pose.x == -1297


@pytest.mark.xfail(strict=True, reason='standalone 小地图在此截图找不到黄点（旧版 MinimapTracker 可以）；2026-10-29 退役旧版后保留为已知短板')
@pytest.mark.parametrize("name", ["shot1.png", "shot2.png"])
def test_dot_over_yellow_graffiti_on_slope(localizer, name):
    """F12/F13：黄点压在「Hoop」黄色涂鸦上（用户截图），且位于地面斜坡。"""
    pose = localizer.update(read(name), 4.0)
    assert pose.ok and pose.minimap.dot_area >= 20
    assert pose.platform_id == 50


def test_standing_at_platform_end_next_to_step_down(localizer):
    """F37：站在 P39 右端（-595，接墙，下方 28px 是 P50），量化后 x 读到 -585 仍应判为 P39。"""
    assert localizer.graph.locate(-585, 1357.7, localizer.platform_tolerance) is None
    p = localizer._locate_near_end(-585, 1357.7)
    assert p is not None and p.id == 39
    assert localizer._locate_near_end(-570, 1357.7) is None      # 超出 end_slack 不算
