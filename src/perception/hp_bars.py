"""怪物头顶血条（冒险岛怀旧服 1366×768）：只读像素，不发键。

实测（2026-10-31 停止截图 20261031-084102，一击必杀时怪死瞬间出现的「清空血条」）：
外圈 1px 纯黑框 52×10，内圈 1px 近白框（f3f3f3）50×8，最内 48×6 为血量填充区；
清空时填充区全黑。其他玩家头顶的血条是 67×11、红色渐变填充，按尺寸即可区分。

做法：近白掩膜里找「空心矩形」连通块（面积≈周长），再核对外圈黑框与填充区。
白色空心矩形在场景里极少天然出现，整屏一次约几毫秒；可再用 roi 限定到人物附近。
"""
from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

WHITE_MIN = 225        # 近白：三通道都 ≥ 此值
WHITE_SPREAD = 16      # 且通道差 ≤ 此值（排除浅黄/浅粉文字）
BLACK_MAX = 24         # 黑框/空填充：三通道最大值 ≤ 此值
GREEN_MIN = 150        # 血量填充：绿通道 ≥ 此值
GREEN_MARGIN = 100     # 且比红/蓝通道都高出这么多（光效偏白/偏蓝，不满足）
EMPTY_DARK_MIN = .6    # 「清空」还要求填充区大部分是黑的（实测光效盖住左端时仍 ≈0.9）
MOB_INNER_W = (46, 56)  # 内圈白框宽（实测 50）；玩家血条白框 65+
MOB_INNER_H = (7, 8)    # 内圈白框高（实测 8，外框 10）；10-31 长测 1749 个怪物血条全是 10 高，
                        # 高 11 的全是玩家头顶的红蓝条（内圈 9），直接排除


@dataclass(frozen=True)
class HpBar:
    x: int                  # 外圈黑框左上角（画面坐标）
    y: int
    w: int
    h: int
    fill: float             # 填充比例：0=清空（一击必杀的死亡信号），1=满
    border: float           # 外圈黑框像素占比，越接近 1 越可信
    dark: float = 1.        # 填充区黑色像素占比：清空的怪物血条≈1（光效只盖住一角），玩家红色血条很低

    @property
    def center_x(self) -> float:
        return self.x + self.w / 2

    @property
    def bottom(self) -> int:
        return self.y + self.h

    @property
    def empty(self) -> bool:
        return self.fill == 0.0 and self.dark >= EMPTY_DARK_MIN


def find_hp_bars(frame: np.ndarray, roi: tuple[int, int, int, int] | None = None,
                 *, min_border: float = .85) -> list[HpBar]:
    """返回画面（或 roi=(x, y, w, h) 区域）里的怪物血条，坐标为整帧坐标。"""
    ox = oy = 0
    if roi is not None:
        x, y, w, h = roi
        x0, y0 = max(0, int(x)), max(0, int(y))
        x1, y1 = min(frame.shape[1], int(x+w)), min(frame.shape[0], int(y+h))
        if x1-x0 < 12 or y1-y0 < 12:
            return []
        frame, ox, oy = frame[y0:y1, x0:x1], x0, y0
    # 整帧只做一次 inRange（向量化、约 1ms）；三通道差与黑框只在候选小块上算
    white = cv2.inRange(frame, (WHITE_MIN,)*3, (255, 255, 255))
    n, _, stats, _ = cv2.connectedComponentsWithStats(white, connectivity=4)
    bars = []
    fh, fw = frame.shape[:2]
    for x, y, w, h, area in stats[1:]:
        if not (MOB_INNER_W[0] <= w <= MOB_INNER_W[1] and MOB_INNER_H[0] <= h <= MOB_INNER_H[1]):
            continue
        perimeter = 2*(w+h)-4
        if not perimeter-3 <= area <= perimeter+3:      # 必须是空心框，不是实心白块
            continue
        if x < 1 or y < 1 or x+w+1 > fw or y+h+1 > fh:
            continue
        patch = frame[y-1:y+h+1, x-1:x+w+1]
        hi = patch.max(axis=2)
        top = patch[1, 1:-1].astype(np.int16)
        if int((top.max(axis=1) - top.min(axis=1)).max()) > WHITE_SPREAD:
            continue                                    # 偏色的亮线（浅黄/浅粉文字）不是血条白框
        # 外圈黑框（四条边）
        ring = np.concatenate([hi[0], hi[-1], hi[1:-1, 0], hi[1:-1, -1]])
        border = float((ring <= BLACK_MAX).mean())
        if border < min_border:
            continue
        inner = patch[2:-2, 2:-2].astype(np.int16)
        if inner.size == 0:
            continue
        # 填充从左往右，只认血条的亮绿（实测 RGB 0,243,0）：10-31 冰咆哮的冰蓝/白色光效盖住空血条左端，
        # 按「非黑」算会读成 0.06 而漏判。按列判断绿色占比，取列占比。
        b, g, r = inner[..., 0], inner[..., 1], inner[..., 2]
        green = (g >= GREEN_MIN) & (g - np.maximum(r, b) >= GREEN_MARGIN)
        fill = float((green.mean(axis=0) >= .4).mean())
        # 其他玩家头顶血条是红色填充：不是绿色也不是黑色，不能当成「清空」
        dark = float((inner.max(axis=2) <= BLACK_MAX).mean())
        bars.append(HpBar(int(x-1+ox), int(y-1+oy), int(w+2), int(h+2), round(fill, 3), round(border, 3),
                          round(dark, 3)))
    return bars
