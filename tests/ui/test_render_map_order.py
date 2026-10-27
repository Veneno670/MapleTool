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


def test_mosaic_is_an_opaque_checkerboard():
    from tools.bundle_parser.render_map import mosaic
    image = mosaic((100, 70), cell=32)
    assert image.size == (100, 70)
    assert image.getpixel((5, 5)) != image.getpixel((40, 5)) == image.getpixel((5, 40))
    assert all(image.getpixel((x, y))[3] == 255 for x in (0, 99) for y in (0, 69))


def test_editor_scene_render_omits_backgrounds(tmp_path, monkeypatch):
    import scripts.import_map as importer
    seen = {}
    monkeypatch.setattr(importer.subprocess, "run", lambda cmd, **kw: seen.update(cmd=cmd))
    assert importer.render_scene("106000130", tmp_path, tmp_path) is None
    assert "--no-backgrounds" in seen["cmd"]
