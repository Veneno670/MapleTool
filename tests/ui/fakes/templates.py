"""新版人物识别（standalone）能通过就绪检查的角色模板：名牌宽 150px、带可提取字形。"""
import json

import cv2
import numpy as np


def _plate():
    plate = np.full((26, 150, 3), (125, 90, 35), np.uint8)
    cv2.putText(plate, 'PLAYER', (12, 20), cv2.FONT_HERSHEY_SIMPLEX, .7, (255, 255, 255), 2)
    return plate


def write_templates(directory):
    """直接写入模板目录（nametag/medal/meta.json）。"""
    directory.mkdir(parents=True, exist_ok=True)
    encoded = cv2.imencode('.png', _plate())[1].tobytes()
    (directory/'nametag.png').write_bytes(encoded)
    (directory/'medal.png').write_bytes(encoded)
    (directory/'meta.json').write_text(json.dumps(dict(
        feet_offset=[-5, -20], medal_offset=[0, 30], client_size=[1366, 768])), encoding='utf-8')
    return directory


def readable_capture(store, name='林皇', shade=20):
    """经 ``CharacterProfiles.capture`` 截取（客户区边长须 ≥200）。"""
    image = np.full((300, 400, 3), shade, np.uint8)
    image[10:36, 20:170] = _plate()
    image[45:60, 20:170] = (125, 90, 35)
    return store.capture(name, image, (20, 10, 150, 26), (20, 45, 150, 15), feet=(90, 30))
