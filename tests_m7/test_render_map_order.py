"""离线渲染器背景：跟随镜头的宽天空背景横向平铺；背景按 rx/ry 视差放在地图中心相机。

同图层“物件在地砖之下”的绘制顺序在 reconstruct 内部，靠 106000130 的 P11/P12 实图对照验证。
"""
from PIL import Image

from tools.bundle_parser.render_map import draw_background


class Frame:
    def __init__(self, w, h, color=(0, 0, 255, 255)):
        self.image = Image.new("RGBA", (w, h), color)
        self.origin = (0, 0)
        self.path = "test"


def test_wide_sky_panorama_covers_full_width():
    bounds = (0, 0, 3000, 400)
    canvas = Image.new("RGBA", (3000, 400))
    record = draw_background(canvas, Frame(900, 400), {"type": 0, "rx": -3, "ry": -5, "x": 0, "y": 0},
                             bounds, "sky", 0)
    assert record["panorama_tiled"] and record["copies"] >= 4
    assert canvas.getpixel((5, 200))[3] == 255 and canvas.getpixel((2995, 200))[3] == 255


def test_small_parallax_prop_stays_single_copy():
    bounds = (0, 0, 3000, 400)
    canvas = Image.new("RGBA", (3000, 400))
    record = draw_background(canvas, Frame(100, 100), {"type": 0, "rx": -30, "ry": -15, "x": 0, "y": 0},
                             bounds, "rock", 0)
    assert not record["panorama_tiled"] and record["copies"] == 1


def test_background_is_placed_for_a_map_centre_camera():
    bounds = (1000, 600, 3000, 2400)            # 中心 (2000, 1500)
    canvas = Image.new("RGBA", (2000, 1800))
    item = {"type": 0, "rx": -100, "ry": -100, "x": 1500, "y": 1000}
    draw_background(canvas, Frame(10, 10), item, bounds, "fixed", 0)
    assert canvas.getpixel((500 + 2, 400 + 2))[3] == 255   # rx=-100：固定在世界坐标
    canvas = Image.new("RGBA", (2000, 1800))
    item = {"type": 0, "rx": 0, "ry": 0, "x": -5, "y": -5}
    draw_background(canvas, Frame(10, 10), item, bounds, "follow", 0)
    assert canvas.getpixel((1000, 900))[3] == 255           # rx=0：跟随相机，位于画面中心
