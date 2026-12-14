"""双机模式：采集卡整屏画面里找游戏客户区、裁剪、前台判断与 ESP32 鼠标坐标换算。"""
import numpy as np
import pytest

from src.capture.card import RemoteScreen, client_score, locate_client

W, H, CW, CH = 1920, 1080, 1366, 768


def wallpaper(seed=0):
    """有纹理的壁纸：平滑起伏的色块 + 每像素噪声，边缘像素很多但不成贯穿直线。"""
    import cv2
    rng = np.random.default_rng(seed)
    base = rng.integers(0, 256, (H // 40 + 1, W // 40 + 1, 3), dtype=np.uint8)
    img = cv2.resize(base, (W, H), interpolation=cv2.INTER_CUBIC).astype(np.int16)
    img += rng.integers(-30, 30, (H, W, 3), dtype=np.int16)
    return np.clip(img, 0, 255).astype(np.uint8)


def game(seed=1):
    """游戏客户区：平滑背景 + 底部状态栏横线（离下边 44px，曾被误认成窗口下边）。"""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:CH, 0:CW]
    img = np.dstack([(xx * 200 // CW + 30), (yy * 150 // CH + 60), np.full_like(xx, 90)]).astype(np.int16)
    img += rng.integers(-4, 5, img.shape, dtype=np.int16)
    img[CH - 44:] = (35, 35, 40)
    img[CH - 44] = (200, 200, 200)
    return np.clip(img, 0, 255).astype(np.uint8)


def screen(x, y, seed=0):
    f = wallpaper(seed)
    if y >= 31:
        f[y - 31:y, max(0, x - 1):x + CW + 1] = 243      # 标题栏
    f[y:y + CH, x:x + CW] = game(seed + 1)
    return f


@pytest.mark.parametrize("origin", [(277, 156), (0, 31), (300, 312), (100, 250)])
def test_locates_client_in_full_screen(origin):
    found = locate_client(screen(*origin))
    assert found is not None and found[:2] == origin
    assert client_score(screen(*origin), origin) > 0.1


def test_shifted_origin_scores_low_and_wallpaper_alone_is_not_a_window():
    f = screen(277, 156)
    assert client_score(f, (282, 156)) < 0.1
    assert client_score(f, (277, 112)) < 0.1     # 状态栏横线当下边
    found = locate_client(wallpaper())
    assert found is None or found[2] < 0.1


class FakeCard:
    def __init__(self, frame):
        self.frame, self.ts, self.id, self.closed, self.error = frame, 0., 0, False, ""

    def show(self, frame, ts):
        self.frame, self.ts = frame, ts
        self.id += 1

    def latest(self):
        return self.frame, self.ts, self.id

    def stop(self):
        pass


def cfg(origin="auto"):
    from src.common.config import load_config
    c = load_config()
    c["capture"]["backend"] = "card"
    c["capture"]["card"]["client_origin"] = origin
    return c


def remote(frame, origin="auto"):
    clock = [0.]
    card = FakeCard(frame)
    rs = RemoteScreen(cfg(origin), backend_factory=lambda: card, clock=lambda: clock[0], start=False)
    return rs, card, clock


def test_remote_screen_finds_follows_and_loses_the_window():
    rs, card, clock = remote(screen(277, 156))
    assert rs.find() is None and not rs.foreground()
    rs.tick()
    info = rs.info()
    assert rs.foreground() and rs.find() == RemoteScreen.HWND
    assert info.client == (277, 156, CW, CH) and info.frame == (0, 0, W, H)
    # 窗口被拖走：1 秒内仍算在（不松键），超过后重新寻找
    card.show(screen(400, 200), 0.5)
    clock[0] = 0.5
    rs.tick()
    assert rs.client_origin() == (277, 156)
    card.show(screen(400, 200), 1.6)
    clock[0] = 1.6
    rs.tick()
    assert rs.client_origin() == (400, 200)
    # 画面停了：丢失，失焦
    clock[0] = 3.
    rs.tick()
    assert not rs.foreground() and rs.info() is None and rs.client_origin() is None


def test_fixed_origin_is_verified_not_searched():
    rs, card, clock = remote(screen(100, 250), origin=[100, 250])
    rs.tick()
    assert rs.client_origin() == (100, 250)
    card.show(wallpaper(), 0.1)          # 被遮挡
    for t in (0.1, 1.2):
        clock[0] = t
        card.ts = t
        rs.tick()
    assert not rs.foreground()


def test_capture_manager_crops_card_frame():
    from src.capture.capture import CaptureManager
    full = screen(277, 156)
    rs, card, clock = remote(full)
    rs.tick()
    packet = CaptureManager(cfg(), rs).get_frame()
    assert packet.backend == "card" and packet.image.shape == (CH, CW, 3)
    assert (packet.image == full[156:156 + CH, 277:277 + CW]).all()


def test_esp32_mouse_maps_client_points_to_pc2_screen():
    from src.input.esp32_mouse import Esp32Mouse

    sent = []

    class Device:
        relative = True

        def move_rel(self, dx, dy):
            sent.append((dx, dy))

    origin = [(277, 156)]
    mouse = Esp32Mouse(Device(), screen_size=(W, H), client_origin=lambda: origin[0])
    assert mouse.client_to_screen(0, 10, 20) == (287, 176)
    assert mouse.cursor() is None             # 本次启动还没已知光标坐标
    mouse.last_sent = (1000, 500)
    mouse.move(W - 1, H - 1)
    assert mouse.cursor() == (W - 1, H - 1)   # PC2 光标读不到：用上一次发出的坐标
    mouse.move(0, 0)
    assert sent == [(W - 1 - 1000, H - 1 - 500), (-(W - 1), -(H - 1))]
    origin[0] = None
    assert mouse.client_to_screen(0, 10, 20) is None


def test_lie_mouse_slides_in_from_last_sent_point_in_dual_pc_mode():
    """11-25 双机首局测谎：读不到光标，human_pursuit 开局直接跳到目标上；现在从上次发出的点滑入。"""
    import random
    from src.anticheat.human_mouse import HumanPursuitFilter
    from src.anticheat.mouse import MouseFollower
    from src.input.esp32_mouse import Esp32Mouse

    class Device:
        relative = True

        def move_rel(self, dx, dy):
            pass

    mouse = Esp32Mouse(Device(), screen_size=(W, H), client_origin=lambda: (277, 156))
    mouse.key_down = lambda key: False
    mouse.last_sent = (1500, 900)             # 上一局（或别处）留下的光标位置
    follower = MouseFollower(lambda: 1, lambda: True, "F7", mouse, None, HumanPursuitFilter(random.Random(1)))
    follower.begin()
    follower.follow(400, 300)                 # 目标在屏幕 (677, 456)，离光标约 950px
    first = follower.last_screen
    assert first != (677, 456)                # 不再一步跳到目标上
    assert abs(first[0] - 1500) + abs(first[1] - 900) < 200   # 从原光标处出发


def test_remote_mode_requires_esp32():
    from src.core import make_input_backend
    with pytest.raises(ValueError, match="ESP32"):
        make_input_backend({"backend": "sendinput"}, remote=True)


def in_game_screen(x, y):
    """客户区底部换成真实状态栏参考图（data/templates/capture），其余同 screen()。"""
    import cv2
    from src.capture.card import STATUS_BAR_DIR, STATUS_BAR_TOP
    f = screen(x, y)
    bar = cv2.imread(str(STATUS_BAR_DIR / "status_bar.png"))
    f[y + STATUS_BAR_TOP:y + CH, x:x + CW] = bar
    return f


@pytest.mark.parametrize("coarse", [(278, 156), (276, 155), (280, 159)])
def test_status_bar_refines_one_pixel_border_error(coarse):
    from src.capture.card import load_status_bar, refine_origin
    x, y, best, margin = refine_origin(in_game_screen(277, 156), coarse, load_status_bar())
    assert (x, y) == (277, 156) and best > 0.95 and margin > 0.05


def test_status_bar_refine_rejects_screens_without_it():
    from src.capture.card import RemoteScreen, load_status_bar, refine_origin
    found = refine_origin(screen(277, 156), (277, 156), load_status_bar())
    assert found[2] < RemoteScreen.REFINE_MIN


def test_remote_screen_refines_after_entering_game_and_tolerates_one_pixel():
    rs, card, clock = remote(screen(277, 156))
    rs.origin = (278, 156)               # 模拟边缘把 1px 窗口边框当成了客户区边
    rs.located = True
    rs.tick()                            # 登录界面：复核 ±1px 通过，没有状态栏不精修
    assert rs.client_origin() == (278, 156) and not rs.refined
    card.show(in_game_screen(277, 156), 2.5)
    clock[0] = 2.5
    rs.tick()
    assert rs.client_origin() == (277, 156) and rs.refined and rs.foreground()


def test_black_or_stalled_card_reports_no_signal_from_pc2():
    rs, card, clock = remote(np.zeros((H, W, 3), np.uint8))
    rs.tick()
    assert not rs.foreground() and "黑画面" in rs.last_error and "PC2" in rs.last_error
    card.show(screen(277, 156), 0.)
    rs.tick()
    assert rs.foreground()
    clock[0] = 2.
    rs.tick()                            # 画面停了：同样报没信号
    assert not rs.foreground() and "没有新画面" in rs.last_error
