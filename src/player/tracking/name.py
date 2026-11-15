"""读完整名字：身份的唯一来源。只包装参考实现的字形识别（NameplateIdentity），不改它的判定。"""
from __future__ import annotations

from dataclasses import dataclass

import cv2

from src.player.standalone.vendor.player_name_identity import NameplateIdentity


@dataclass(frozen=True)
class NameHit:
    x: int              # 名牌截图左上角在画面里的位置
    y: int
    score: float
    strong: bool        # 字形逐段都对上（NameplateIdentity 的 strong_glyph）


class NameReader:
    def __init__(self, plate_bgr, text_box=None):
        self.identity = NameplateIdentity(plate_bgr, text_box)
        self.shape = plate_bgr.shape[:2]
        if self.identity.gray is None:
            raise ValueError('无法从名牌截图提取名字字形，请重新截取清晰的名牌，并只框住名字文字')

    def read(self, frame_bgr, roi=None, limit=3) -> list[NameHit]:
        """在 roi=(x, y, w, h)（缺省整帧）里找完整名字；只返回通过完整性校验的。"""
        fh, fw = frame_bgr.shape[:2]
        th, tw = self.shape
        x0, y0, w, h = (0, 0, fw, fh) if roi is None else roi
        x0, y0 = max(0, int(x0)), max(0, int(y0))
        x1, y1 = min(fw, int(x0+w)), min(fh, int(y0+h))
        if x1-x0 < tw or y1-y0 < th:
            return []
        gray = cv2.cvtColor(frame_bgr[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
        hits = []
        for px, py, score in self.identity.peaks(gray, limit=limit):
            x, y = x0+int(px), y0+int(py)
            if x < 0 or y < 0 or x+tw > fw or y+th > fh:
                continue
            check = self.identity.assess(frame_bgr[y:y+th, x:x+tw])
            if check['complete']:
                hits.append(NameHit(x, y, float(score), bool(check['strong_glyph'])))
        return hits
