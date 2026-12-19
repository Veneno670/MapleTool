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
    assert rs.foreground() and rs.find() == info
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
    import time
    from src.capture.capture import CaptureManager
    full = screen(277, 156)
    now = time.perf_counter()
    rs, card, clock = remote(full)
    clock[0] = now
    card.show(full, now)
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
    with pytest.raises(ValueError, match="esp32"):
        make_input_backend({"backend": "sendinput"})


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


def test_stalled_capture_card_auto_reconnects_after_timeout():
    clock = [0.]
    stopped = []
    cards = []

    class TrackedCard(FakeCard):
        def stop(self):
            stopped.append(self)

    def factory():
        c = TrackedCard(screen(277, 156))
        c.ts = clock[0]
        cards.append(c)
        return c

    c = cfg("auto")
    c["capture"]["card"]["reopen_after_s"] = 3.0
    c["capture"]["card"]["retry_open_s"] = 2.0
    rs = RemoteScreen(c, backend_factory=factory, clock=lambda: clock[0], start=False)
    rs.tick()
    assert rs.foreground() and len(cards) == 1
    # 画面卡死（ts 不再更新）
    clock[0] = 1.0
    rs.tick()
    assert not rs.foreground() and len(stopped) == 0
    clock[0] = 4.5
    rs.tick()
    assert len(stopped) == 1 and rs.backend is None and "自动重连" in rs.last_error
    # 重连冷却后自动打开新采集卡并恢复定位
    clock[0] = 7.0
    rs.tick()
    assert len(cards) == 2 and rs.foreground() and rs.client_origin() == (277, 156)


def test_card_backend_exception_marks_closed_and_releases_capture():
    import threading
    from src.capture.card import CardBackend

    released = []

    class BrokenCap:
        def read(self):
            raise RuntimeError("dshow exploded")

        def release(self):
            released.append(True)

    backend = CardBackend.__new__(CardBackend)
    backend._cap = BrokenCap()
    backend._stop = threading.Event()
    backend._lock = threading.Lock()
    backend._raw = None
    backend._ts = 0.0
    backend._id = 0
    backend.fps = 0.0
    backend.closed = False
    backend.error = ""
    backend._run()
    assert backend.closed and "dshow exploded" in backend.error and released == [True]


def test_remote_screen_stop_does_not_leak_backend_opened_concurrently():
    stopped = []

    class TrackedCard(FakeCard):
        def stop(self):
            stopped.append(self)

    rs = RemoteScreen(cfg("auto"), start=False)

    def factory():
        rs.stop()
        return TrackedCard(screen(277, 156))

    rs._factory = factory
    assert rs._ensure_backend() is None
    assert rs.backend is None and len(stopped) == 1


def test_edge_locator_handles_windows_one_pixel_outer_border():
    """Windows 窗口客户区左、右、下外侧常带 1px 浅灰边框，不应让真实客户区底边打成负分。"""
    f = in_game_screen(277, 167)
    # 模拟 Windows 1px 灰色外边框（与状态栏最底行灰边色差很小，强跳变在外侧 1px）
    f[167 + CH, 276:277 + CW + 1] = 144
    f[167:167 + CH, 276] = 144
    f[167:167 + CH, 277 + CW] = 144
    found = locate_client(f)
    assert found is not None and found[:2] == (277, 167) and found[2] > 0.3
    assert client_score(f, (277, 167)) > 0.3


def test_status_bar_holds_origin_and_relocates_even_with_background_browser_frame():
    """游戏背后露出浏览器白框且四边反差失效时，状态栏仍稳稳锁住真窗口，不会跳偏到假框。"""
    def frame_with_browser(x, y):
        f = in_game_screen(x, y)
        # 在游戏窗口背后画一个顶部露在上方 83px 处的白色浏览器窗口
        top = max(0, y - 83)
        f[top:y - 31, max(0, x - 20):min(W, x + CW + 20)] = 245
        return f

    f1 = frame_with_browser(277, 167)
    rs, card, clock = remote(f1)
    rs.tick()
    assert rs.foreground() and rs.client_origin() == (277, 167) and rs.refined

    # 故意破坏客户区四条边（用同色覆盖外框），仅保留状态栏：日常检查仍稳稳在线
    f_bad_edges = f1.copy()
    f_bad_edges[167 - 4:167 + 4, 277:277 + CW] = 100
    f_bad_edges[167 + CH - 1:167 + CH + 4, 277:277 + CW] = 100
    card.show(f_bad_edges, 2.0)
    clock[0] = 2.0
    rs.tick()
    assert rs.foreground() and rs.client_origin() == (277, 167)

    # 窗口拖到新位置（含非 4 倍数相位），超过宽限期后由状态栏一步精准跟上
    f2 = frame_with_browser(341, 213)
    card.show(f2, 3.0)
    clock[0] = 3.0
    rs.tick()
    card.show(f2, 4.2)
    clock[0] = 4.2
    rs.tick()
    assert rs.foreground() and rs.client_origin() == (341, 213) and rs.refined


def test_after_in_game_relocate_rejects_false_edge_frame_without_status_bar():
    """进入局内后若游戏被遮挡或关闭，只剩同尺寸假边框（无状态栏），应安全报丢失而非框偏。"""
    rs, card, clock = remote(in_game_screen(277, 167))
    rs.tick()
    assert rs.foreground() and rs.client_origin() == (277, 167) and rs.refined

    # 换成一个完全不含状态栏、但四边清晰的“假窗口”出现在偏移位置
    false_window = screen(277, 84)
    card.show(false_window, 1.0)
    clock[0] = 1.0
    rs.tick()
    card.show(false_window, 2.2)
    clock[0] = 2.2
    rs.tick()
    assert not rs.foreground() and rs.client_origin() is None


@pytest.mark.parametrize("origin", [(0, 0), (1, 1), (277, 167), (554, 312)])
def test_locate_by_status_bar_exact_across_phases_and_edges(origin):
    from src.capture.card import load_status_bar, load_status_bar_coarse, locate_by_status_bar
    f = in_game_screen(*origin)
    found = locate_by_status_bar(f, load_status_bar(), load_status_bar_coarse())
    assert found is not None and found[:2] == origin and found[2] > 0.95 and found[3] > 0.05
