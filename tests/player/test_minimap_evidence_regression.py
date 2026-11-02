"""10-31 实机小地图证据回归：梯子亮色贴图、黄色小「+」相连时仍能认出人物黄点，且不把别的标记当成黄点。

固定数据来自 .runtime/shots/minimap（MinimapEvidence 自动留存的现场裁图），地图 200010111。
期望位置按原始黄色掩膜里 6×6 黄点的中心手工核对过。
"""
import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from src.common.config import ROOT, load_config
from src.minimap.tracker import MinimapParams
from src.player.standalone.minimap import StandaloneMinimap

FIXTURES = Path(__file__).resolve().parents[1] / 'fixtures' / 'minimap_evidence'
CASES = json.loads((FIXTURES / 'cases.json').read_text(encoding='utf-8'))
EXPECTED = {   # 图 → 黄点在小地图可见区内的坐标
    '0005-013606-frame.png': (86.5, 57.5),
    '0006-013607-frame.png': (86.5, 53.5),
    '0004-013605-frame.png': (87.5, 65.5),
    '0005-010253-frame.png': (82.5, 72.5),
    '0007-010305-frame.png': (72.2, 76.5),
    '0001-013548-frame.png': (54.5, 59.5),
    '0005-013606-reference.png': (86.5, 58.5),
    '0004-013605-reference.png': (87.5, 64.5),
    '0003-015250-frame.png': (86.5, 47.5),
    '0001-015152-frame.png': (55.5, 60.5),
    '0002-015217-frame.png': (86.5, 56.5),
}


def _tracker():
    return StandaloneMinimap(ROOT / 'data/maps/200010111/minimap.png',
                             MinimapParams.from_cfg(load_config()['minimap']))


def _frame(case):
    crop = cv2.imdecode(np.fromfile(str(FIXTURES / case['image']), np.uint8), cv2.IMREAD_COLOR)
    frame = np.zeros((768, 1366, 3), np.uint8)
    x, y, w, h = case['crop_box']
    frame[y:y+h, x:x+w] = crop
    return frame


@pytest.mark.parametrize('case', CASES, ids=[c['image'] for c in CASES])
def test_player_dot_is_found_on_ladder_art_and_next_to_markers(case):
    result = _tracker().update(_frame(case), 0.)
    assert result.ok, case['note']
    expected = EXPECTED[case['image']]
    assert abs(result.dot_local[0]-expected[0]) <= .6 and abs(result.dot_local[1]-expected[1]) <= .6, case['note']


@pytest.mark.parametrize('image', ['0006-013607-frame.png', '0004-013605-frame.png', '0005-010253-frame.png',
                                   '0003-015250-frame.png', '0001-015152-frame.png'])
def test_without_the_player_dot_other_markers_are_not_taken_for_it(image):
    """把人物黄点涂回地图贴图后，只剩队友橙点和黄色小「+」：必须报找不到，不能认错。"""
    case = next(c for c in CASES if c['image'] == image)
    tracker = _tracker()
    frame = _frame(case)
    first = tracker.update(frame, 0.)
    assert first.ok
    bx, by, bw, bh = first.inner_box
    ox, oy = first.offset
    cx, cy = (int(round(v)) for v in first.dot_local)
    # 黄点 6×6 外加一圈描边：用对齐后的地图贴图覆盖 10×10 区域
    for yy in range(cy-5, cy+5):
        for xx in range(cx-5, cx+5):
            frame[by+yy, bx+xx] = tracker.canvas[oy+yy, ox+xx]
    result = _tracker().update(frame, 0.)
    assert not result.ok, f'把别的标记认成了黄点：{result.dot_local}'


def test_dot_timing_feeds_the_performance_panel():
    """界面「链路性能 · 小地图黄点识别」读 minimap_dot；10-29 只留新版识别器后一直没人写。"""
    from src.common.timings import Timings
    tracker = _tracker()
    tracker.update(_frame(CASES[0]), 0.)          # 没挂 Timings 时照常识别、不报错
    tracker.timings = timings = Timings()
    found = tracker.update(_frame(CASES[0]), 0.)
    missing = tracker.update(np.zeros((768, 1366, 3), np.uint8), 0.)
    assert found.ok and not missing.ok
    summary = timings.summary()['minimap_dot']
    assert summary['count'] == 2 and summary['p95'] > 0
