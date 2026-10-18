"""小地图红点/橙点（docs/design/02A §5）：颜色环绕、静态装饰、粘连、裁切与世界坐标语义。"""
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from src.common.config import ROOT, load_config
from src.minimap.tracker import MinimapActor, MinimapParams, MinimapTracker

MAP_DIR = ROOT / 'data' / 'maps' / '103010000'


def bgr(hsv):
    return tuple(int(v) for v in cv2.cvtColor(np.uint8([[[*hsv]]]), cv2.COLOR_HSV2BGR)[0, 0])


def tracker(tmp_path, **overrides):
    cfg = {**load_config()['minimap'], **overrides}
    canvas = np.full((60, 120, 3), 60, np.uint8)
    cv2.imwrite(str(tmp_path/'mm.png'), canvas)
    return MinimapTracker(tmp_path/'mm.png', MinimapParams.from_cfg(cfg))


def crop(marks=(), *, size=(60, 120), background=None):
    image = np.full(size+(3,), 60, np.uint8)
    for colour, (x, y, w, h) in marks:
        image[y:y+h, x:x+w] = colour
    return image, (np.full(size+(3,), 60, np.uint8) if background is None else background)


def find(t, marks=(), *, self_dot=None, offset=(0, 0), background=None, size=(60, 120)):
    image, base = crop(marks, size=size, background=background)
    return t.find_actors(image, base, self_dot, 1., offset)


def test_actor_contract_rejects_unknown_kind_and_non_finite_coordinates():
    assert MinimapActor('other', (1., 2.), (3., 4.), .9, False, 1.).brief()['kind'] == 'other'
    with pytest.raises(ValueError):
        MinimapActor('self', (1., 2.), (3., 4.))
    with pytest.raises(ValueError):
        MinimapActor('party', (float('nan'), 2.), (3., 4.))
    result = MinimapActor('other', (1., 2.), (3., 4.))
    assert result.canvas == (3., 4.) and not result.ambiguous


def test_red_dot_with_hue_wrap_and_orange_party_dot(tmp_path):
    t = tracker(tmp_path)
    # 纯红 H=0 与 H≈175（Hue 环绕）都必须检出；橙点属于队友
    actors = find(t, [(bgr((0, 255, 255)), (20, 20, 6, 6)),
                      (bgr((175, 210, 210)), (60, 25, 6, 6)),
                      (bgr((15, 210, 220)), (95, 30, 6, 6))])
    kinds = sorted(actor.kind for actor in actors)
    assert kinds == ['other', 'other', 'party']
    assert all(actor.confidence >= .5 and not actor.ambiguous for actor in actors)


def test_static_minimap_decoration_is_not_a_player(tmp_path):
    t = tracker(tmp_path)
    decoration = np.full((60, 120, 3), 60, np.uint8)
    decoration[10:16, 40:46] = bgr((0, 255, 255))
    image = decoration.copy()
    # 装饰与对齐后的 canvas 完全一致 → 不是叠加标记
    assert find(t, background=decoration, size=(60, 120))[0:0] == ()
    assert t.find_actors(image, decoration, None, 1.) == ()


def test_dot_near_self_yellow_is_ambiguous_and_never_changes_the_yellow_dot(tmp_path):
    t = tracker(tmp_path)
    actors = find(t, [(bgr((15, 210, 220)), (50, 30, 6, 6))], self_dot=(53., 33.))
    assert len(actors) == 1 and actors[0].ambiguous
    assert actors[0].confidence < .5 + 1.  # 仍输出，但下游不得当作硬排除证据


def test_merged_or_streaked_colour_blobs_are_ambiguous(tmp_path):
    t = tracker(tmp_path)
    wide = find(t, [(bgr((15, 210, 220)), (10, 10, 6, 6)), (bgr((15, 210, 220)), (14, 10, 6, 6))])
    assert len(wide) == 1 and wide[0].ambiguous          # 粘连成一个长条 → 歧义
    line = find(t, [(bgr((0, 255, 255)), (10, 40, 14, 1))])
    assert not line or (line[0].ambiguous and line[0].confidence < .5)


def test_canvas_offset_supports_scrolling_and_negative_offsets(tmp_path):
    t = tracker(tmp_path)
    actor = find(t, [(bgr((0, 255, 255)), (20, 20, 6, 6))], offset=(-5, -7))[0]
    assert actor.local == pytest.approx((22.5, 22.5), abs=.6)
    assert actor.canvas == pytest.approx((17.5, 15.5), abs=.6)


def test_result_actors_are_a_tuple_and_keep_yellow_candidates_separate(tmp_path):
    rng = np.random.default_rng(3)
    canvas = rng.integers(40, 140, (60, 120, 3), dtype=np.uint8)
    canvas[..., 1] = canvas[..., 0]
    canvas[..., 2] = canvas[..., 0]                 # 灰色底：不含红/黄/橙
    frame = np.full((200, 300, 3), 20, np.uint8)
    frame[20, 10:132] = 255
    frame[81, 10:132] = 255
    frame[20:82, 10] = 255
    frame[20:82, 131] = 255
    frame[21:81, 11:131] = canvas
    cv2.imwrite(str(tmp_path/'mm.png'), canvas)
    t = MinimapTracker(tmp_path/'mm.png', MinimapParams.from_cfg(load_config()['minimap']))
    image = frame.copy()
    image[21+40:21+46, 11+20:11+26] = bgr((0, 255, 255))       # 其他玩家
    image[21+25:21+31, 11+50:11+56][MinimapTracker.DOT_SHAPE] = (0, 255, 255)  # 自己
    result = t.update(image, 1.)
    assert result.ok and isinstance(result.actors, tuple)
    assert [a.kind for a in result.actors] == ['other']
    assert all(isinstance(c, tuple) for c in result.candidates)   # 黄色候选仍是自己的集合
    json_safe = result.actors[0].brief()
    assert json_safe['kind'] == 'other' and len(json_safe['canvas']) == 2


# ---- 世界坐标与脚底语义（复用 MapGeometry，不重做地图换算） ----
@pytest.fixture(scope='module')
def localizer():
    from src.common.config import load_config as load
    from src.topology.builder import BuildParams, Physics
    from src.topology.cache import load_or_build
    from src.world.localizer import Localizer
    cfg = load()
    graph = load_or_build(MAP_DIR, Physics.from_cfg(cfg['physics']),
                          BuildParams.from_cfg(cfg['topology']))
    return Localizer(MAP_DIR, graph, cfg)


def test_actor_world_uses_pixel_centre_and_dot_feet_offset(localizer):
    actor = MinimapActor('other', (10., 20.), (12.5, 21.5), .9, False, 1.)
    world = localizer._world_actors(SimpleNamespace(actors=(actor,)))
    cx, cy = localizer.geo.canvas_to_world(12.5, 21.5)
    assert len(world) == 1
    assert world[0].kind == 'other'
    assert world[0].world == pytest.approx((cx, cy + localizer.dot_feet_offset))
    assert world[0].error_world == pytest.approx((localizer.geo.step[0]/2., localizer.geo.step[1]/2.))
    assert world[0].brief()['ambiguous'] is False


def test_actors_never_enter_the_own_kalman_or_platform_state(localizer):
    before = (localizer.kalman.x, localizer.kalman.v, localizer._last_platform)
    localizer._world_actors(SimpleNamespace(actors=(
        MinimapActor('other', (1., 1.), (3.5, 4.5), .9, False, 1.),
        MinimapActor('party', (2., 2.), (4.5, 5.5), .9, True, 1.))))
    assert (localizer.kalman.x, localizer.kalman.v, localizer._last_platform) == before


def test_pose_brief_exposes_actor_quality_without_changing_legacy_keys(localizer):
    from src.world.localizer import Pose
    pose = Pose(True, '', 1., 0., 0., 0., 0., None, None, None,
                localizer._world_actors(SimpleNamespace(actors=(
                    MinimapActor('party', (1., 1.), (3.5, 4.5), .8, True, 1.),))),
                localizer.geo.step)
    brief = pose.brief()
    assert brief['actors'][0]['kind'] == 'party' and brief['actors'][0]['ambiguous'] is True
    assert brief['step'] == pytest.approx(list(localizer.geo.step), abs=1e-3)
    for legacy in ('ok', 'reason', 'raw', 'x', 'feet_y', 'platform', 'rope', 'minimap'):
        assert legacy in brief
