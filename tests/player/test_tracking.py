"""2026-11 重写的人物识别（src/player/tracking）：镜头定位、勋章行、外貌、原地保持。"""
import json
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from src.player.tracking.appearance import AppearanceCue
from src.player.tracking.camera import SceneCamera
from src.player.tracking.medal import MedalCue
from src.player.tracking.tracker import SelfTracker
from tests.player.test_name_text_box import plate

SKY = (200, 120, 40)
ORIGIN = (-1000, -800)
FRAME = (768, 1366)


def make_scene(seed=1):
    """一条有纹理的地面（不透明），其余透明。"""
    rng = np.random.default_rng(seed)
    scene = np.zeros((1200, 2600, 4), np.uint8)
    blocks = rng.integers(40, 220, (25, 325, 3), dtype=np.uint8)
    scene[500:700, :, :3] = cv2.resize(blocks, (2600, 200), interpolation=cv2.INTER_NEAREST)
    scene[500:700, :, 3] = 255
    return scene


def render(scene, offset):
    """镜头在 offset 时的一帧：画面像素 (x, y) 对应 scene 像素 (x+ox, y+oy)。"""
    ox, oy = offset
    view = scene[oy:oy+FRAME[0], ox:ox+FRAME[1]]
    frame = np.full((*FRAME, 3), SKY, np.uint8)
    frame[view[:, :, 3] > 0] = view[:, :, :3][view[:, :, 3] > 0]
    return frame


def test_camera_finds_the_offset_from_a_rough_guess_despite_occlusion():
    scene = make_scene()
    camera = SceneCamera(scene, ORIGIN)
    frame = render(scene, (613, 187))
    cv2.rectangle(frame, (500, 300), (760, 520), (255, 255, 255), -1)      # 人物、特效挡住一大块
    found = camera.locate(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (600, 195), 24)
    assert found is not None and found[0] == (613., 187.)
    world = camera.world_of((683, 313), found[0])
    assert world == (683+613-1000, 313+187-800)
    assert camera.screen_of(world, found[0]) == (683, 313)


def test_camera_reports_nothing_when_the_frame_is_not_this_map():
    camera = SceneCamera(make_scene(), ORIGIN)
    other = render(make_scene(seed=9), (613, 187))
    assert camera.locate(cv2.cvtColor(other, cv2.COLOR_BGR2GRAY), (613, 187), 24) is None


def medal_strip(seed=3):
    rng = np.random.default_rng(seed)
    cells = rng.integers(0, 2, (5, 55), dtype=np.uint8)*255
    return cv2.resize(cells, (110, 15), interpolation=cv2.INTER_NEAREST)


def draw_medal(gray, feet, strip, alpha=.75):
    x, y = int(feet[0])-55, int(feet[1])+16
    region = gray[y:y+15, x:x+110].astype(np.float32)
    gray[y:y+15, x:x+110] = (alpha*strip+(1-alpha)*region).astype(np.uint8)   # 半透明：背景透出来


def background(seed):
    rng = np.random.default_rng(seed)
    return cv2.resize(rng.integers(60, 200, (40, 60), dtype=np.uint8), (600, 400), interpolation=cv2.INTER_NEAREST)


def learn_medal(cue, strip, feet=(300., 200.)):
    for k in range(40):
        gray = background(100+k)
        draw_medal(gray, feet, strip)
        cue.learn(None, gray, feet, 'strong', 'name', k*.3, (), True, world=(k*20., 0.))
        if cue.parts is not None:
            return


def test_medal_row_is_learned_from_named_frames_and_located_when_half_hidden():
    cue, strip = MedalCue((20, 72), (36., -2.)), medal_strip()
    learn_medal(cue, strip)
    assert cue.parts is not None and not cue.absent and cue.dirty
    gray = background(999)
    draw_medal(gray, (310., 205.), strip)
    gray[195:240, 310:400] = 30                                             # 右半被前景挡住
    assert cue.locate(None, gray, (302., 201.), (10., 4.), ()) == (310., 205.)
    assert cue.locate(None, background(998), (302., 201.), (10., 4.), ()) is None   # 没有勋章的地方不会认出


def test_character_without_a_medal_is_marked_absent_instead_of_learning_background():
    cue = MedalCue((20, 72), (36., -2.))
    for k in range(40):
        cue.learn(None, background(200+k), (300., 200.), 'strong', 'name', k*.3, (), True, world=(k*20., 0.))
    assert cue.parts is None and cue.absent


def test_medal_samples_from_one_spot_are_not_enough():
    cue, strip = MedalCue((20, 72), (36., -2.)), medal_strip()
    gray = background(5)
    draw_medal(gray, (300., 200.), strip)
    for k in range(60):
        cue.learn(None, gray, (300., 200.), 'strong', 'name', k*.3, (), True, world=(0., 0.))
    assert cue.parts is None and not cue.absent          # 同一处的背景分不出来，继续等别的位置


def test_medal_template_survives_save_and_load():
    cue, strip = MedalCue((20, 72), (36., -2.)), medal_strip()
    learn_medal(cue, strip)
    again = MedalCue((20, 72), (36., -2.))
    again.load(cue.state())
    gray = background(997)
    draw_medal(gray, (310., 205.), strip)
    assert again.unverified and again.locate(None, gray, (302., 201.), (10., 4.), ()) == (310., 205.)


def head(seed=7):
    rng = np.random.default_rng(seed)
    return cv2.resize(rng.integers(0, 255, (9, 8, 3), dtype=np.uint8), (32, 36), interpolation=cv2.INTER_NEAREST)


def test_appearance_locates_the_head_in_both_facings():
    feature = head()
    cue = AppearanceCue(feature, np.full((36, 32), 255, np.uint8), (-14., -60.), 'right')
    gray = np.full((300, 400), 90, np.uint8)
    gray[140:176, 186:218] = cv2.cvtColor(feature, cv2.COLOR_BGR2GRAY)               # 脚点 (200, 200)，朝右
    assert cue.locate(None, gray, (196., 203.), (6., 4.), ()) == (200., 200.)
    left = np.full((300, 400), 90, np.uint8)
    left[140:176, 182:214] = cv2.cvtColor(cv2.flip(feature, 1), cv2.COLOR_BGR2GRAY)  # 朝左：按脚点镜像
    assert cue.locate(None, left, (196., 203.), (6., 4.), ()) == (200., 200.)
    assert cue.locate(None, np.full((300, 400), 90, np.uint8), (196., 203.), (6., 4.), ()) is None


def test_appearance_corrects_a_facing_offset_measured_on_named_frames():
    feature = head()
    cue = AppearanceCue(feature, np.full((36, 32), 255, np.uint8), (-14., -60.), 'right')
    left = np.full((300, 400), 90, np.uint8)
    left[140:176, 188:220] = cv2.cvtColor(cv2.flip(feature, 1), cv2.COLOR_BGR2GRAY)  # 实际比镜像位置偏右 6px
    for k in range(12):
        cue.learn(None, left, (200., 200.), "strong", "name", float(k), (), True)
    assert cue.sides['left']['offset'] == (-12., -60.) and cue.dirty
    assert cue.locate(None, left, (200., 200.), (2., 2.), ()) == (200., 200.)


# ---- 整体：名字锁定 → 镜头滑动时原地保持 → 人物移动后按小地图估计 ----

def world_pose(now, world_x, feet_y, *, platform=1, others=()):
    minimap = SimpleNamespace(ok=True, timestamp=now, ambiguous=False, offset_from_hold=False,
                              confidence=1., inner_box=(6, 72, 130, 103))
    return SimpleNamespace(ok=True, t=now, raw_x=float(world_x//16*16), raw_y=float(feet_y-30), x=float(world_x),
                           feet_y=float(feet_y), platform_id=platform, rope_id=None, step=(16., 16.),
                           minimap=minimap, others=others)


@pytest.fixture
def stage(tmp_path):
    scene = make_scene()
    maps = tmp_path/'maps'
    (maps/'m1').mkdir(parents=True)
    cv2.imwrite(str(maps/'m1'/'scene.png'), scene)
    (maps/'m1'/'map.json').write_text(json.dumps(dict(scene=dict(file='scene.png', world_bounds=[*ORIGIN, 1600, 400]))),
                                      encoding='utf-8')
    templates = tmp_path/'tpl'
    templates.mkdir()
    (templates/'nametag.png').write_bytes(cv2.imencode('.png', plate())[1].tobytes())
    (templates/'meta.json').write_text(json.dumps(dict(feet_offset=[0, -12], client_size=[1366, 768])), encoding='utf-8')
    clock = [0.]
    tracker = SelfTracker(templates, {}, 1., [], map_id='m1', maps_root=maps, clock=lambda: clock[0])
    assert tracker.ready, tracker.missing

    def step(now, offset, world_x, *, name=True, keys=(), reported_x=None, **kw):
        """人物站在世界 (world_x, 地面)；镜头在 offset；name=False 表示名字被挡住。"""
        feet_world = (world_x, 500+ORIGIN[1])
        frame = render(scene, offset)
        feet = (feet_world[0]-ORIGIN[0]-offset[0], feet_world[1]-ORIGIN[1]-offset[1])
        if name:
            x, y = int(feet[0]-tracker.name_to_feet[0]), int(feet[1]-tracker.name_to_feet[1])
            frame[y:y+20, x:x+72] = plate()
        clock[0] = now
        seen = tracker.update(frame, world_pose(now, world_x if reported_x is None else reported_x, feet_world[1], **kw),
                              SimpleNamespace(session=1),
                              now, int(now*100), keys=keys)
        return seen, feet
    yield tracker, step
    tracker.close()


def test_locks_on_the_full_name_only(stage):
    tracker, step = stage
    seen, _ = step(1., (600, 200), 280, name=False)
    assert (seen.position, seen.identity, seen.reason) == ('unusable', 'acquiring', 'not_found')
    seen, feet = step(1.3, (600, 200), 280)
    assert (seen.position, seen.evidence, seen.reason) == ('visual', 'strong', 'name')
    assert seen.feet_screen == pytest.approx(feet) and seen.error_screen == (0., 0.)


def test_standing_still_keeps_the_position_while_the_camera_slides_and_never_expires(stage):
    tracker, step = stage
    step(1., (600, 200), 280)
    step(1.5, (600, 200), 280)                       # 停稳后再读到一次名字
    for k, now in enumerate((1.7, 1.9, 2.1, 30., 600.)):
        seen, feet = step(now, (600+12*(k+1), 200), 280, name=False)       # 名字被挡，镜头继续滑
        assert (seen.position, seen.reason, seen.identity) == ('estimated', 'hold', 'locked')
        assert seen.feet_screen == pytest.approx(feet)                     # 屏幕位置跟着镜头走，世界位置不变
        assert seen.error_screen[0] <= 4


def test_moving_without_visual_evidence_falls_back_to_the_minimap_cell(stage):
    tracker, step = stage
    step(1., (600, 200), 280)
    step(1.5, (600, 200), 280)
    seen, feet = step(1.7, (600, 200), 330, name=False, keys=('right',))
    assert (seen.position, seen.reason) == ('estimated', 'minimap')
    assert abs(seen.feet_screen[0]-feet[0]) <= 16 and seen.error_screen[0] == 16.
    seen, feet = step(1.9, (600, 200), 330)          # 名字重新露出来：马上回到精确位置
    assert (seen.position, seen.reason) == ('visual', 'name') and seen.feet_screen == pytest.approx(feet)


def test_position_on_another_players_dot_is_never_published(stage):
    tracker, step = stage
    step(1., (600, 200), 280)
    other = SimpleNamespace(world_feet=(285., 500.+ORIGIN[1]), kind='other', confirmed=True, ambiguous=False)
    seen, _ = step(1.5, (600, 200), 280, others=(other,))
    assert (seen.position, seen.identity, seen.reason) == ('unusable', 'ambiguous', 'other_player_overlap')


def test_airborne_frames_without_evidence_have_no_position(stage):
    tracker, step = stage
    step(1., (600, 200), 280)
    seen, _ = step(1.5, (600, 200), 280, name=False, platform=None)
    assert (seen.position, seen.reason) == ('unusable', 'airborne')


def test_stale_minimap_withholds_then_resets(stage):
    tracker, step = stage
    step(1., (600, 200), 280)
    frame = np.zeros((*FRAME, 3), np.uint8)
    stale = SimpleNamespace(ok=False, t=1.2, minimap=None, others=())
    assert tracker.update(frame, stale, SimpleNamespace(session=1), 1.2, 120).reason == 'minimap_unreliable'
    assert tracker._locked                                             # 一帧不可信不清身份
    tracker.update(frame, SimpleNamespace(ok=False, t=2., minimap=None, others=()), SimpleNamespace(session=1), 2., 200)
    assert not tracker._locked


def test_learned_cues_are_saved_and_discarded_when_templates_change(tmp_path, stage):
    tracker, _ = stage
    tracker.cache_path = tmp_path/'cache'/'learned.npz'
    cue = MedalCue(tracker.reader.shape, tracker.name_to_feet)
    learn_medal(cue, medal_strip())
    tracker.cues = [cue]
    assert tracker.save_cache(force=True) and tracker.cache_path.is_file()
    fresh = MedalCue(tracker.reader.shape, tracker.name_to_feet)
    tracker.cues = [fresh]
    tracker._load_cache()
    assert fresh.parts is not None and fresh.unverified
    (tracker.directory/'meta.json').write_text(json.dumps(dict(feet_offset=[1, -12])), encoding='utf-8')
    stale = MedalCue(tracker.reader.shape, tracker.name_to_feet)
    tracker.cues = [stale]
    tracker._load_cache()
    assert stale.parts is None                                         # 重截模板后旧的学习结果作废


def test_engine_selects_the_backend_from_config(tmp_path):
    from src.common.config import load_config
    from src.perception.engine import PerceptionEngine
    cfg = load_config()
    cfg['character'] = {}
    root = tmp_path/'data'/'templates'
    player = root/'player'
    player.mkdir(parents=True)
    (player/'nametag.png').write_bytes(cv2.imencode('.png', plate())[1].tobytes())
    (player/'meta.json').write_text(json.dumps(dict(feet_offset=[0, -12], client_size=[1366, 768])), encoding='utf-8')
    cfg['perception']['self_tracking'] = dict(cfg['perception'].get('self_tracking', {}), backend='tracking')
    engine = PerceptionEngine(root, [], cfg)
    try:
        assert isinstance(engine.self_tracker, SelfTracker) and engine.self_tracker.ready
        assert engine.self_tracker.cache_path.is_relative_to(tmp_path)
    finally:
        engine.close()
    cfg['perception']['self_tracking']['backend'] = 'nope'
    with pytest.raises(ValueError):
        PerceptionEngine(root, [], cfg)


def test_a_jumping_minimap_dot_does_not_lose_a_player_who_is_still_visible(stage):
    """小地图坐标一时不准（量化、滤波滞后）而人物其实没动：应当在刚才看见的位置附近继续认到。"""
    tracker, step = stage
    step(1., (600, 200), 280)
    step(1.5, (600, 200), 280)
    for k in range(8):
        seen, feet = step(1.6+k*.05, (600, 200), 280, reported_x=280+(70 if k % 2 else -60))
        assert (seen.position, seen.reason) == ('visual', 'name'), k
        assert seen.feet_screen == pytest.approx(feet)
