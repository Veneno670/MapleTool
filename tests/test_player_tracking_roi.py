from pathlib import Path
import cv2
import numpy as np
import pytest
from src.perception.player import PlayerDetector


def test_cached_search_is_current_evidence_and_reacquires_after_camera_jump(tmp_path):
    template = np.random.default_rng(52).integers(30, 220, (15, 45, 3), dtype=np.uint8)
    cv2.imwrite(str(tmp_path/"nametag.png"), template)
    detector = PlayerDetector(tmp_path, {"roi_half_size":[100,100], "tracking_roi_half_size":[50,30], "feet_offset":[0,-9]})
    def scene(x, y):
        frame = np.zeros((500,800,3),np.uint8)
        frame[y:y+15,x:x+45] = template
        return frame
    assert detector.detect(scene(350,250),1).found
    # 旧位置完全不存在；必须从当前帧中恢复远离缓存区域的新名牌。
    view = detector.detect(scene(60,80),1.1)
    assert view.found and view.nametag_center == pytest.approx((82.5,87.5),abs=1)
    assert not detector.detect(np.zeros((500,800,3),np.uint8),1.2).found
