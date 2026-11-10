import cv2
import numpy as np

from src.common.config import ROOT
from src.perception.projection import WorldProjection
from src.perception.spawn_fade import SpawnFadeDetector, _Clock
from src.perception.tracker import TrackedMob

FRAME = cv2.imread(str(ROOT/'tests/fixtures/standalone-p19-right.png'))   # P18 真实画面
POINT = (330., 458., '5120001')
PROJECTION = WorldProjection((683., 458.), (683., 458.), 1.)              # 世界坐标 = 屏幕坐标
SPRITE = cv2.imread(str(ROOT/'data/templates/mobs/5120001/stand_0.png'), cv2.IMREAD_UNCHANGED).astype(np.float32)


def fade(alpha, feet=(332, 459), base=FRAME):
    """按游戏的淡入方式合成：原图与背景按 alpha×原图透明度混合（stand_0 脚底在图内 (31, 56)）。"""
    out = base.astype(np.float32).copy()
    x, y = feet[0] - 31, feet[1] - 56
    h, w = SPRITE.shape[:2]
    weight = SPRITE[:, :, 3:4] / 255 * alpha
    out[y:y+h, x:x+w] = weight*SPRITE[:, :, :3] + (1 - weight)*out[y:y+h, x:x+w]
    return out.astype(np.uint8)


def detector(**cfg):
    return SpawnFadeDetector(ROOT/'data/templates/mobs', lambda: [POINT], cfg)


def mob(box, action='stand', tid=1, ts=0., world=None):
    return TrackedMob(tid, '5120001', box, .9, action, ts, ts, (0., 0.), world=world)


def test_half_faded_mob_is_found_after_confirm_frames():
    d = detector()
    assert d.detect(FRAME, 0., PROJECTION) == []
    assert d.detect(fade(.5), .1, PROJECTION) == []               # 第 1 帧达标，等确认
    found = d.detect(fade(.6), .2, PROJECTION)
    assert len(found) == 1
    hit = found[0]
    assert hit.mob_id == '5120001' and hit.action in ('stand', 'move', 'jump') and hit.score >= .6
    assert abs(hit.anchor[0] - 332) <= 4 and abs(hit.anchor[1] - 459) <= 4
    assert d.events[-1]['new']


def test_empty_and_noisy_frames_are_not_mobs():
    d = detector()
    rng = np.random.default_rng(3)
    for i in range(4):
        noisy = np.clip(FRAME.astype(np.int16) + rng.integers(-8, 9, FRAME.shape), 0, 255).astype(np.uint8)
        assert d.detect(noisy, i * .1, PROJECTION) == []


def test_main_detection_or_live_mob_on_point_skips_and_existing_mobs_are_masked():
    on_point = (301., 403., 55., 57.)
    d = detector()
    for i in range(3):
        assert d.detect(fade(.8), i * .1, PROJECTION, detections=[on_point]) == []      # 主检测器已认出
    d = detector()
    for i in range(3):                                                                 # 已有活怪压在刷新点上
        assert d.detect(fade(1.), i * .1, PROJECTION, live_mobs=[mob(on_point)]) == []
    d = detector()
    for i in range(3):                                                                 # 尸体不算
        found = d.detect(fade(.8), i * .1, PROJECTION, live_mobs=[mob(on_point, 'die1')])
    assert found


def test_own_track_keeps_being_detected_until_main_detector_takes_over():
    d = detector()
    d.detect(fade(.6), 0., PROJECTION)
    first = d.detect(fade(.7), .1, PROJECTION)
    assert first
    box = first[0].bbox
    again = d.detect(fade(.8), .2, PROJECTION, live_mobs=[mob(box)])                  # 跟踪器里那条就是它
    assert again and d.events[-1]['new'] is False
    assert d.detect(fade(1.), .3, PROJECTION, detections=[box]) == []                 # 主检测器认出 → 交接


def test_spawn_clock_window_limits_scanning():
    clock = _Clock(7.)
    assert clock.due(100., 1., .4, 3)                    # 样本不足：总是扫
    for k in range(5):
        clock.add(10. + 7. * k + .01 * k)
    assert abs(clock.phase() - 3.) < .1                  # 10 mod 7 = 3
    assert clock.due(7. * 20 + 3. - .5, 1., .4, 3)       # 预计认出前 0.5 秒：扫
    assert clock.due(7. * 20 + 3. + .3, 1., .4, 3)
    assert not clock.due(7. * 20 + 3. + 3., 1., .4, 3)   # 两轮中间：不扫
    d = detector(period_s=7.)
    for k in range(6):
        d.clock.add(3. + 7. * k)
    d.detect(fade(.7), 7. * 20 + 3. + 3., PROJECTION)    # 两轮中间
    assert d.scanned == 0                                # 窗口外不扫
    d.detect(fade(.7), 7. * 21 + 3. - .5, PROJECTION)    # 预计认出前 0.5 秒
    assert d.scanned == 1


def test_note_tracks_learns_from_main_detections_only():
    d = detector()
    d.detect(FRAME, 0., PROJECTION)
    d.note_tracks([mob((301., 403., 55., 57.), tid=5, ts=1., world=(330., 458.))], 1.)
    assert len(d.clock.samples) == 1
    d.note_tracks([mob((301., 403., 55., 57.), tid=5, ts=2., world=(330., 458.))], 2.)   # 同一条轨迹只记一次
    d.note_tracks([mob((301., 403., 55., 57.), tid=6, ts=3., world=(900., 458.))], 3.)   # 不在刷新点
    assert len(d.clock.samples) == 1
    d._points[0].last_hit = 3.9
    d.note_tracks([mob((301., 403., 55., 57.), tid=7, ts=4., world=(330., 458.))], 4.)   # 本模块先认出的：不记
    assert len(d.clock.samples) == 1


def test_off_screen_points_and_unknown_mob():
    d = SpawnFadeDetector(ROOT/'data/templates/mobs', lambda: [(5000., 0., '5120001'), (330., 458., '9999999')])
    for i in range(3):
        assert d.detect(fade(.8), i * .1, PROJECTION) == []


def test_nearest_spawn_points_are_scanned_first_when_capped():
    far = (1300., 458., '5120001')                       # 编号在前、但离人物（683）远
    d = SpawnFadeDetector(ROOT/'data/templates/mobs', lambda: [far, POINT], {'max_points': 1})
    d.detect(fade(.6), 0., PROJECTION)
    found = d.detect(fade(.7), .1, PROJECTION)
    assert found and abs(found[0].anchor[0] - 332) <= 4
