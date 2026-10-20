"""人物识别测试用的合成场景：有纹理的世界背景 + 镜头裁剪 + 名牌/勋章/身体贴图 + 同帧 Pose。

世界坐标与屏幕坐标比例 k = 1：屏幕 = 世界 − 镜头原点。
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from src.common.config import load_config
from src.minimap.tracker import MinimapResult
from src.player.contract import OtherDot, TrackingContext
from src.world.localizer import Pose

ROOT = Path(__file__).resolve().parents[1]
LEGACY = ROOT/'tests/fixtures/player_legacy'
STEP = (16., 16.)


def params(**over):
    cfg = dict(load_config()['perception']['self_tracking'])
    cfg.update(over)
    return cfg


@lru_cache(maxsize=4)
def world_texture(seed=7, size=(1400, 3200)):
    rng = np.random.default_rng(seed)
    h, w = size
    base = cv2.GaussianBlur(rng.integers(0, 255, (h//8, w//8, 3), dtype=np.uint8), (3, 3), 0)
    image = cv2.resize(base, (w, h), interpolation=cv2.INTER_CUBIC)
    for _ in range(1600):
        x, y = int(rng.integers(0, w)), int(rng.integers(0, h))
        color = tuple(int(v) for v in rng.integers(0, 255, 3))
        if rng.random() < .5:
            cv2.rectangle(image, (x, y), (x+int(rng.integers(6, 30)), y+int(rng.integers(6, 30))), color, -1)
        else:
            cv2.circle(image, (x, y), int(rng.integers(3, 12)), color, -1)
    image.setflags(write=False)
    return image


def template_dir(tmp: Path, body=False) -> Path:
    out = Path(tmp)/'tpl'
    out.mkdir(parents=True, exist_ok=True)
    for name in ('nametag.png', 'medal.png', 'meta.json'):
        shutil.copy2(LEGACY/name, out/name)
    if body:
        image, mask = body_sprite()
        cv2.imwrite(str(out/'body.png'), image)
        cv2.imwrite(str(out/'body_mask.png'), mask)
        meta = json.loads((out/'meta.json').read_text(encoding='utf-8'))
        fo = meta['feet_offset']
        h, w = image.shape[:2]
        # 身体框底边中点就是脚底：左上角 → 名牌中心 = (w/2 − fo.x, h − fo.y)
        meta['body_offset'] = [w/2-fo[0], h-fo[1]]
        (out/'meta.json').write_text(json.dumps(meta), encoding='utf-8')
    return out


def body_sprite(seed=3):
    rng = np.random.default_rng(seed)
    h, w = 60, 36
    image = np.zeros((h, w, 3), np.uint8)
    mask = np.zeros((h, w), np.uint8)
    cv2.ellipse(mask, (w//2, h//2), (w//2-2, h//2-2), 0, 0, 360, 255, -1)
    pattern = cv2.resize(rng.integers(0, 255, (8, 5, 3), dtype=np.uint8), (w, h), interpolation=cv2.INTER_NEAREST)
    image[mask > 0] = pattern[mask > 0]
    return image, mask


def tag_images():
    tag = cv2.imread(str(LEGACY/'nametag.png'))
    medal = cv2.imread(str(LEGACY/'medal.png'))
    meta = json.loads((LEGACY/'meta.json').read_text(encoding='utf-8'))
    return tag, medal, meta


def other_tag(tag, shift=None):
    """同一底板、不同文字的“别人名牌”：把文字区左右两半对调。"""
    from src.player.templates import text_template
    t = text_template(tag, 60, 170)
    bx, by, bw, bh = t.box
    out = tag.copy()
    text = tag[by:by+bh, bx:bx+bw].copy()
    half = bw//2
    swapped = text.copy()
    swapped[:, :half], swapped[:, half:2*half] = text[:, half:2*half], text[:, :half]
    out[by:by+bh, bx:bx+bw] = swapped
    return out


@dataclass
class Actor:
    world: tuple[float, float]          # 世界脚底
    tag: str = 'self'                   # self / other / none
    medal: bool = True
    body: bool = False
    occlude_name: bool = False


@dataclass
class Scene:
    width: int = 640
    height: int = 400
    origin: tuple[float, float] = (900., 500.)
    actors: list = field(default_factory=list)
    dots: tuple = ()
    quantize: bool = False
    texture: bool = True

    def render(self):
        ox, oy = (int(round(v)) for v in self.origin)
        if self.texture:
            image = world_texture()[oy:oy+self.height, ox:ox+self.width].copy()
        else:
            image = np.full((self.height, self.width, 3), 110, np.uint8)
        tag, medal, meta = tag_images()
        fo, mo = meta['feet_offset'], meta['medal_offset']
        sprite, smask = body_sprite()
        for a in self.actors:
            fx, fy = a.world[0]-self.origin[0], a.world[1]-self.origin[1]
            if a.body:
                h, w = sprite.shape[:2]
                x, y = int(round(fx-w/2)), int(round(fy-h))
                _paste(image, sprite, x, y, smask)
            cx, cy = fx-fo[0], fy-fo[1]
            if a.tag != 'none' and not a.occlude_name:
                t = tag if a.tag == 'self' else other_tag(tag)
                _paste(image, t, int(round(cx-t.shape[1]/2)), int(round(cy-t.shape[0]/2)))
            if a.medal:
                mx, my = cx+mo[0], cy+mo[1]
                _paste(image, medal, int(round(mx-medal.shape[1]/2)), int(round(my-medal.shape[0]/2)))
        return image

    def pose(self, t, world, *, ok=True, confidence=1., ambiguous=False, held=False, step=STEP,
             lag=0., airborne=False):
        """``lag``：Kalman x 比原始读数落后多少（移动中的滤波滞后）；``airborne``：不在平台上。"""
        if not ok:
            return Pose(False, 'minimap_lost', t)
        x, y = world
        if self.quantize:
            x = (np.floor(x/step[0])+.5)*step[0]
        mm = MinimapResult(True, '', (0, 0, 10, 10), (0, 0), 1., held, (5., 5.), (5., 5.), 24, t, [], 1.,
                           confidence, ambiguous)
        return Pose(True, '', t, x, y-40., float(x)-lag, float(y), None if airborne else 1, None, mm,
                    tuple(self.dots), step)


def _paste(image, sprite, x, y, mask=None):
    h, w = sprite.shape[:2]
    H, W = image.shape[:2]
    x0, y0, x1, y1 = max(0, x), max(0, y), min(W, x+w), min(H, y+h)
    if x1 <= x0 or y1 <= y0:
        return
    part = sprite[y0-y:y1-y, x0-x:x1-x]
    if mask is None:
        image[y0:y1, x0:x1] = part
    else:
        m = mask[y0-y:y1-y, x0-x:x1-x] > 0
        image[y0:y1, x0:x1][m] = part[m]


def dot(world, kind='other', confirmed=True, ambiguous=False):
    return OtherDot(kind, (0., 0.), tuple(world), 1., confirmed, ambiguous)


def ctx(mode='stationary', session=1):
    anchor = (1, 0., 8.) if mode == 'stationary' else None
    return TrackingContext(mode, session, anchor)
