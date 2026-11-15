"""镜头定位：把当前画面对到地图渲染图（scene.png）上，得到屏幕像素与世界坐标的换算。

为什么不用帧间光流：云、远景是视差层，移动速度和平台层不一样，稀疏光流会被它们带偏；
scene.png 只含平台层的地砖和物件（不含视差背景），对上它就是平台层的镜头位置，而且没有累计误差。

``offset`` 的含义：画面像素 (sx, sy) 对应 scene 像素 (sx+ox, sy+oy)，再加 scene 的世界原点就是世界坐标。
人物、怪物、特效、界面会盖住一部分画面，所以取多个小块分别对、取多数一致的结果。
"""
from __future__ import annotations

import cv2
import numpy as np


class SceneCamera:
    PATCH = 48          # 小块边长（屏幕像素）
    GRID = 64           # 候选小块的间距
    MIN_OPAQUE = .92    # 小块在 scene 上要基本都是地砖/物件
    MIN_TEXTURE = 14.   # 灰度标准差：纯色块对不出位置
    MIN_SCORE = .72     # 单块归一化相关门槛
    MAX_PATCHES = 10
    MIN_INLIERS = 3
    STRIDE = 8

    def __init__(self, scene_bgra: np.ndarray, world_origin, ui_top=.23, ui_bottom=.83):
        if scene_bgra is None or scene_bgra.ndim != 3 or scene_bgra.shape[2] != 4:
            raise ValueError('scene.png 必须带透明通道')
        self.gray = cv2.cvtColor(scene_bgra[:, :, :3], cv2.COLOR_BGR2GRAY)
        self.opaque = (scene_bgra[:, :, 3] >= 250).astype(np.uint8)
        self.origin = (float(world_origin[0]), float(world_origin[1]))
        self.ui_top, self.ui_bottom = float(ui_top), float(ui_bottom)
        # 每个候选小块“是不是基本不透明、纹理够不够”预先算好，按 8 像素一格存（整图积分表要占几十 MB）
        size, border = (self.PATCH, self.PATCH), cv2.BORDER_CONSTANT
        g = self.gray.astype(np.float32)
        opaque = cv2.boxFilter(self.opaque.astype(np.float32), -1, size, anchor=(0, 0), borderType=border)
        mean = cv2.boxFilter(g, -1, size, anchor=(0, 0), borderType=border)
        square = cv2.boxFilter(g*g, -1, size, anchor=(0, 0), borderType=border)
        texture = np.sqrt(np.maximum(square-mean*mean, 0.))
        self._usable = ((opaque >= self.MIN_OPAQUE) & (texture >= self.MIN_TEXTURE))[::self.STRIDE, ::self.STRIDE]
        self._texture = texture[::self.STRIDE, ::self.STRIDE].astype(np.float16)

    @classmethod
    def from_map_dir(cls, map_dir, **kw):
        import json
        from pathlib import Path
        map_dir = Path(map_dir)
        doc = json.loads((map_dir/'map.json').read_text(encoding='utf-8'))
        scene = doc.get('scene') or {}
        bounds = scene.get('world_bounds')
        path = map_dir/scene.get('file', 'scene.png')
        if not bounds or not path.is_file():
            return None
        image = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_UNCHANGED)
        if image is None or image.ndim != 3 or image.shape[2] != 4:
            return None
        return cls(image, bounds[:2], **kw)

    def _texture_at(self, x, y):
        """scene 上左上角在 (x, y) 的小块的纹理强度；不可用（透明、纯色、出界）返回 0。"""
        h, w = self.gray.shape
        if x < 0 or y < 0 or x+self.PATCH > w or y+self.PATCH > h:
            return 0.
        row, col = (y+self.STRIDE//2)//self.STRIDE, (x+self.STRIDE//2)//self.STRIDE
        if row >= self._usable.shape[0] or col >= self._usable.shape[1] or not self._usable[row, col]:
            return 0.
        return float(self._texture[row, col])

    def _patches(self, shape, guess, exclude):
        fh, fw = shape
        gx, gy = int(round(guess[0])), int(round(guess[1]))
        top, bottom = int(fh*self.ui_top), int(fh*self.ui_bottom)-self.PATCH
        found = []
        for sy in range(top, bottom, self.GRID):
            for sx in range(8, fw-self.PATCH-8, self.GRID):
                if any(sx < x+w and sx+self.PATCH > x and sy < y+h and sy+self.PATCH > y for x, y, w, h in exclude):
                    continue
                texture = self._texture_at(sx+gx, sy+gy)
                if texture > 0:
                    found.append((texture, sx, sy))
        found.sort(reverse=True)
        # 纹理最强的优先，但摊开到画面各处，免得全挤在一个会被特效盖住的角落
        chosen, cells = [], set()
        for texture, sx, sy in found:
            cell = (sx*4//fw, sy*3//fh)
            if cell in cells and len(found) > self.MAX_PATCHES*2:
                continue
            cells.add(cell)
            chosen.append((sx, sy))
            if len(chosen) >= self.MAX_PATCHES:
                break
        return chosen

    def locate(self, frame_gray: np.ndarray, guess, radius: int = 24, exclude=()):
        """返回 (offset, 一致的小块数, 参与的小块数)；对不上返回 None。"""
        patches = self._patches(frame_gray.shape[:2], guess, exclude)
        gx, gy = int(round(guess[0])), int(round(guess[1]))
        h, w = self.gray.shape
        votes = []
        for sx, sy in patches:
            x1, y1 = sx+gx-radius, sy+gy-radius
            x2, y2 = x1+self.PATCH+2*radius, y1+self.PATCH+2*radius
            if x1 < 0 or y1 < 0 or x2 > w or y2 > h:
                continue
            scores = cv2.matchTemplate(self.gray[y1:y2, x1:x2], frame_gray[sy:sy+self.PATCH, sx:sx+self.PATCH],
                                       cv2.TM_CCOEFF_NORMED)
            _, score, _, (px, py) = cv2.minMaxLoc(scores)
            if np.isfinite(score) and score >= self.MIN_SCORE:
                votes.append((px-radius+gx, py-radius+gy, score))
        if len(votes) < self.MIN_INLIERS:
            return None
        arr = np.array([v[:2] for v in votes], np.float64)
        median = np.median(arr, axis=0)
        inliers = np.abs(arr-median).max(axis=1) <= 1.
        if int(inliers.sum()) < self.MIN_INLIERS or inliers.mean() < .5:
            return None
        offset = np.round(np.median(arr[inliers], axis=0))
        return (float(offset[0]), float(offset[1])), int(inliers.sum()), len(votes)

    def world_of(self, screen, offset):
        return (screen[0]+offset[0]+self.origin[0], screen[1]+offset[1]+self.origin[1])

    def screen_of(self, world, offset):
        return (world[0]-self.origin[0]-offset[0], world[1]-self.origin[1]-offset[1])
