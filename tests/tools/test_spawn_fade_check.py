import json

import cv2
import numpy as np

from src.common.config import ROOT
from tools.spawn_fade.check import analyze, earliest

BACKGROUND = cv2.imread(str(ROOT/'tests/fixtures/standalone-p19-right.png'))[250:490, 230:430]   # P18 真实背景 200×240


def faded(alpha, x=70, y=150):
    rgba = cv2.imread(str(ROOT/'data/templates/mobs/5120001/stand_0.png'), cv2.IMREAD_UNCHANGED).astype(np.float32)
    out = BACKGROUND.astype(np.float32).copy()
    h, w = rgba.shape[:2]
    weight = rgba[:, :, 3:4] / 255 * alpha
    out[y:y+h, x:x+w] = weight*rgba[:, :, :3] + (1 - weight)*out[y:y+h, x:x+w]
    return out.astype(np.uint8)


def test_fading_mob_scores_high_before_main_detection_and_empty_frames_low(tmp_path):
    folder = tmp_path/'seq'
    folder.mkdir()
    frames = []
    for i in range(24):                           # 每 1/12 秒一帧：前 1 秒空画面，之后 0.7 秒淡入，第 22 帧主检测器认出
        dt = (i - 21) / 12
        alpha = min(1., max(0., (i - 12) / 9))
        cv2.imwrite(str(folder/f'{i:03d}.png'), faded(alpha) if alpha else BACKGROUND)
        frames.append({'file': f'{i:03d}.png', 'ts': i/12, 'dt': round(dt, 4), 'origin': [0, 0], 'mobs': []})
    (folder/'meta.json').write_text(json.dumps({'mob_id': '5120001', 'spawn_mob_id': '5120001', 'frames': frames}),
                                    encoding='utf-8')
    meta, rows = analyze(folder, {})
    empty = [r['score'] for r in rows if r['dt'] < -1.2]
    assert empty and max(empty) < .6
    lead = earliest(rows, .8, 2)
    assert lead is not None and lead < -.2                        # 淡到一半左右就认出，比主检测器早
    assert rows[-1]['action'] == 'stand' and rows[-1]['score'] > .95
