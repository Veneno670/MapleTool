"""10-31 长测：贴着 P20 左端的墙站立，x 读到端点外 20px，被判为空中，导航反复「无法确定当前平台」。"""
from pathlib import Path

import pytest

from src.common.config import ROOT, load_config
from src.topology.builder import BuildParams, Physics
from src.topology.cache import load_or_build
from src.world.localizer import Localizer

MAP = ROOT / 'data/maps/200010111'


@pytest.fixture(scope='module')
def localizer():
    cfg = load_config()
    graph = load_or_build(MAP, Physics.from_cfg(cfg['physics']), BuildParams.from_cfg(cfg['topology']))
    return Localizer(MAP, graph, cfg)


def test_wall_blocked_ends_get_wider_slack(localizer):
    # P20 左端（x=220）外侧有向上的墙；P23 右端（x=320）同理（10-31 01:02 贴墙按右 6.5s）
    assert localizer._slack[(20, 'min')] == 24 and localizer._slack[(23, 'max')] == 24
    assert localizer._locate_near_end(200, -272).id == 20      # 实测读数
    assert localizer._locate_near_end(340, -37).id == 23
    assert localizer._locate_near_end(190, -272) is None       # 超出 24px 仍不算


def test_open_ends_keep_the_narrow_slack(localizer):
    # P18 右端（x=130）外是悬空：越过 10px 以上就该判为离开平台
    assert localizer._slack[(18, 'max')] == 10
    assert localizer._locate_near_end(138, -397).id == 18
    assert localizer._locate_near_end(145, -397) is None
