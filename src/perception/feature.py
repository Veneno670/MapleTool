"""User-selected polygon feature at native resolution; mirrored facing is evidence only."""
from dataclasses import dataclass
import json
from pathlib import Path

import cv2
import numpy as np


def polygon_mask(points, width, height):
    pts = np.asarray(points, dtype=float)
    if (pts.ndim != 2 or pts.shape[1] != 2 or len(pts) < 3 or not np.isfinite(pts).all()
            or (pts < 0).any() or (pts[:, 0] >= width).any() or (pts[:, 1] >= height).any()):
        raise ValueError('帽子多边形至少需要三个有效顶点，且必须位于全身图片内')
    pts = np.rint(pts).astype(np.int32)
    if (pts[:,0]>=width).any() or (pts[:,1]>=height).any():
        raise ValueError('帽子多边形顶点超出原图像素范围')
    def crosses(a,b,c,d):
        def side(p,q,r):return int(q[0]-p[0])*int(r[1]-p[1])-int(q[1]-p[1])*int(r[0]-p[0])
        return side(a,b,c)*side(a,b,d)<0 and side(c,d,a)*side(c,d,b)<0
    for i in range(len(pts)):
        for j in range(i+2,len(pts)):
            if (j+1)%len(pts)==i:continue
            if crosses(pts[i],pts[(i+1)%len(pts)],pts[j],pts[(j+1)%len(pts)]):
                raise ValueError('帽子多边形边线不能交叉')
    if cv2.contourArea(pts) < 16:
        raise ValueError('帽子多边形面积过小')
    mask = np.zeros((height, width), np.uint8)
    cv2.fillPoly(mask, [pts], 255)
    return mask


@dataclass(frozen=True)
class FeatureMatch:
    center: tuple
    score: float
    facing: str | None


class PolygonFeature:
    def __init__(self, directory, cfg):
        self.templates = []
        self.cfg = cfg
        directory = Path(directory)
        meta_path = directory / 'meta.json'
        meta = json.loads(meta_path.read_text(encoding='utf-8')) if meta_path.is_file() else {}
        self.configured = 'feature' in meta
        if not self.configured:
            return
        feature = meta['feature']
        image = cv2.imdecode(np.fromfile(directory / 'feature.png', np.uint8), 1)
        mask = cv2.imdecode(np.fromfile(directory / 'feature_mask.png', np.uint8), 0)
        if image is None or mask is None or image.shape[:2] != mask.shape or np.count_nonzero(mask) < 16:
            raise ValueError('帽子特征图片或掩码无效，请重新截取模板')
        offset = feature['offset']
        facing = feature['facing']
        if facing not in ('left', 'right'):
            raise ValueError('帽子模板缺少朝向')
        for mirrored in (False, True):
            img = cv2.flip(image, 1) if mirrored else image
            m = cv2.flip(mask, 1) if mirrored else mask
            off = (image.shape[1] - offset[0], offset[1]) if mirrored else tuple(offset)
            face = ({'left': 'right', 'right': 'left'}[facing] if mirrored else facing)
            self.templates.append((img, m, off, face))

    def detect(self, frame, search, accept=lambda center: True):
        candidates = []
        H, W = frame.shape[:2]
        for image, mask, off, facing in self.templates:
            h, w = mask.shape
            x0, y0 = max(0, int(search[0]-off[0])), max(0, int(search[1]-off[1]))
            x1, y1 = min(W, int(search[2]-off[0]+w+1)), min(H, int(search[3]-off[1]+h+1))
            roi = frame[y0:y1, x0:x1]
            if roi.shape[0] < h or roi.shape[1] < w:
                continue
            # Squared colour error supports uniform-colour hats and excludes pixels outside the polygon.
            response = cv2.matchTemplate(roi, image, cv2.TM_SQDIFF, mask=mask)
            response = np.nan_to_num(response, nan=np.inf, posinf=np.inf, neginf=np.inf)
            for _ in range(3):
                error, _, (x, y), _ = cv2.minMaxLoc(response)
                response[max(0,y-4):y+5, max(0,x-4):x+5] = np.inf
                score = 1-float(np.sqrt(max(0.,error)/(np.count_nonzero(mask)*3)))/255.
                center = (x0+x+off[0], y0+y+off[1])
                if score >= float(self.cfg.get('min_score', .88)) and accept(center):
                    candidates.append(FeatureMatch(center, score, facing))
        if not candidates:
            return None
        candidates.sort(key=lambda c: c.score, reverse=True)
        best = candidates[0]
        close = [c for c in candidates[1:] if best.score-c.score < float(self.cfg.get('margin', .03))]
        if any(np.linalg.norm(np.subtract(c.center, best.center)) > 8 for c in close):
            return None
        facing = None if any(c.facing != best.facing for c in close) else best.facing
        return FeatureMatch(best.center, best.score, facing)
