"""游戏卡住方向键的检测（11-15 ESP32 卡键跌落；11-15 长测击退误判后收紧）。"""

from src.input.phantom_key import PhantomKeyGuard


class Driver:
    def __init__(self):
        self.active, self.taps = set(), []

    def tap(self, key, hold_s=.05):
        self.taps.append(key)

    def movement_hold_remaining(self):
        return 0.


def feed(guard, xs, t0=0., dt=1/30, platform=18, rope=None, ys=None):
    out = None
    for i, x in enumerate(xs):
        y = -434 if ys is None else ys[i]
        out = guard.drift(t0 + i*dt, x, platform, rope, y) or out
    return out


def walk(x0, speed, seconds, sign=-1, hz=30):
    return [x0 + sign*speed*i/hz for i in range(int(seconds*hz)+1)]


def test_stuck_key_walking_is_detected_after_about_0_7s():
    # 11-15 实录：程序没按键，人物约 150px/s 一直往左走
    g = PhantomKeyGuard(Driver())
    hit = None
    for i, x in enumerate(walk(-249, 150, 1.0)):
        k = g.drift(i/30, x, 18, None, -434)
        if k and hit is None:
            hit = (k, i/30)
    assert hit is not None and hit[0] == 'left' and hit[1] <= .8


def test_knockback_push_then_stop_is_not_drift():
    # 11-15 长测 03:26 实录（5Hz）：击退 0.4s 推开约 90px 后停住，中途跳起一格
    g = PhantomKeyGuard(Driver())
    xs = [-358, -358, -358, -327, -270, -263, -263, -263]
    ys = [-434, -434, -434, -450, -434, -434, -434, -434]
    assert feed(g, xs, dt=.2, ys=ys) is None
    # 同样的推开即使纵向读数没变（02:31 那次），三段里最后一段已经停了
    g2 = PhantomKeyGuard(Driver())
    assert feed(g2, [-64]*12 + [-64 + 9*i for i in range(1, 10)] + [17]*12) is None


def test_hop_in_window_rejects():
    g = PhantomKeyGuard(Driver())
    xs = walk(-249, 150, 1.0)
    ys = [-434]*len(xs)
    ys[10] = -450
    assert feed(g, xs, ys=ys) is None


def test_standing_still_or_jitter_is_not_drift():
    g = PhantomKeyGuard(Driver())
    assert feed(g, [-200, -200, -216, -200]*10) is None


def test_slide_right_after_release_is_ignored():
    d = Driver()
    g = PhantomKeyGuard(d)
    d.active = {'left'}
    g.drift(0., -100, 18, None, -434)
    d.active = set()
    assert feed(g, walk(-100, 150, .3), t0=.03) is None


def test_teleport_jump_is_excluded():
    g = PhantomKeyGuard(Driver())
    xs = [-100]*10 + [-250]*12 + walk(-250, 30, .4)
    assert feed(g, xs) is None


def test_no_resync_while_casting_and_cooldown_applies():
    d = Driver()
    g = PhantomKeyGuard(d)
    d.active = {'attack'}
    assert feed(g, walk(-249, 150, 1.0)) is None
    d.active = set()
    key = feed(g, walk(-100, 150, 1.0), t0=2.)
    assert key == 'left'
    g.resync(key, 3.)
    assert d.taps == ['left']
    assert feed(g, walk(-300, 150, 1.0), t0=3.1) is None     # 冷却 2s 内不再补按
