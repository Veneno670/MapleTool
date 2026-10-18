"""候选接受前的他人约束（docs/design/02A §7）：不把锁定、模板学习转到其他玩家身上。

own/others 是**脚底**屏幕区域，候选来自名牌/帽子/身体中心；所有路径都必须先换算到脚底
（审核 R6/R7）。
"""
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from src.perception.player import PlayerDetector

FEET = (-1., -13.)


def plate(colour, shape, rng):
    image = np.empty(shape+(3,), np.uint8)
    image[:, :] = colour
    image[rng.random(shape) < .3] = (235, 235, 235)
    return image


def feet(center, offset=FEET):
    return (center[0]+offset[0], center[1]+offset[1])


def setup(tmp_path, feature=False, body=False, offset=FEET):
    """自己的名牌在 (180,150)，另一个玩家的同款名牌在 (330,150)。"""
    tmp_path = tmp_path if Path(tmp_path).is_dir() else Path(tmp_path)
    tmp_path.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(456)
    tag = plate((150, 80, 30), (16, 36), rng)
    medal = plate((40, 40, 170), (12, 60), rng)
    for name, image in [('nametag', tag), ('medal', medal)]:
        cv2.imwrite(str(tmp_path/(name+'.png')), image)
    scene = np.full((240, 360, 3), 30, np.uint8)
    scene[142:158, 162:198] = tag
    scene[166:178, 150:210] = medal
    hat = rng.integers(30, 230, (20, 32, 3), dtype=np.uint8)
    scene[90:110, 164:196] = hat
    if feature:
        cv2.imwrite(str(tmp_path/'feature.png'), hat)
        cv2.imwrite(str(tmp_path/'feature_mask.png'), np.full((20, 32), 255, np.uint8))
        (tmp_path/'meta.json').write_text('{"feature":{"offset":[16,60],"facing":"right"}}')
    det = PlayerDetector(tmp_path, {'joint_identity': True, 'medal_offset': [0, 22],
                                    'search_budget_ms': 0, 'feet_offset': list(offset),
                                    'body': {'enabled': body}})
    return det, scene


def only_other(scene, offset=(150, 0)):
    """只有另一个玩家的同款名牌/称号/帽子（自己在主视口被完全遮挡）。"""
    other = np.full_like(scene, 30)
    dx, dy = offset
    for y0, y1, x0, x1 in ((142, 158, 162, 198), (166, 178, 150, 210), (90, 110, 164, 196)):
        other[y0+dy:y1+dy, x0+dx:x1+dx] = scene[y0:y1, x0:x1]
    return other


def region(center, radius, offset=FEET):
    x, y = feet(center, offset)
    return (x, y, radius)


def read_templates(tmp_path):
    def load(name):
        return cv2.imdecode(np.fromfile(str(Path(tmp_path)/name), np.uint8), cv2.IMREAD_COLOR)
    return load('nametag.png'), load('medal.png')


def paste(scene, tag, medal, center):
    """把名牌/称号画到给定名牌中心（与 setup 的布局一致），背景保持有纹理。"""
    out = scene.copy()
    x, y = int(round(center[0]-18)), int(round(center[1]-8))
    out[y:y+16, x:x+36] = tag
    out[y+24:y+36, x-12:x+48] = medal
    return out


def test_without_other_evidence_a_far_identical_player_can_be_acquired(tmp_path):
    """对照组：没有红橙点证据时旧行为不变（他人约束不能变成新的身份门槛）。"""
    det, scene = setup(tmp_path)
    view = det.detect(only_other(scene), 1., world=(0, 0), world_trusted=True)
    assert view.found and view.nametag_center[0] > 280


@pytest.mark.parametrize('offset', [(150, 0), (150, -40)])
def test_other_player_region_prevents_identity_transfer(tmp_path, offset):
    """自己被遮挡、右上方（或右侧）他人匹配分更高时不得转移锁定。"""
    det, scene = setup(tmp_path)
    det.body = SimpleNamespace(learn=lambda *a, **k: pytest.fail('不得学习他人模板'))
    other = only_other(scene, offset)
    det.last_identity = 'unknown'
    view = det.detect(other, 1., world=(0, 0), world_trusted=True,
                      others=(region((180.+offset[0], 150.+offset[1]), 22.),),
                      own=region((180., 150.), 10.))
    assert not view.found
    assert det.last_identity == 'rejected_other'
    assert det._joint_at is None and det._confirmed is None
    assert 'other_player' in det.diag.get('rejected', [])
    assert det.diag.get('projection_conflict') is True


def test_feet_space_comparison_catches_what_nameplate_space_misses(tmp_path):
    """审核 R6 复现：候选名牌中心离他人区域 30px，但脚底只有 17px，必须排除。"""
    det, scene = setup(tmp_path)
    other = only_other(scene)                       # 候选名牌中心 (330,150) → 脚底 (329,137)
    assert det.feet_of((330., 150.)) == pytest.approx((329., 137.))
    assert np.hypot(330-329, 150-120) > 20          # 名牌中心在区域外，旧实现会漏判
    view = det.detect(other, 1., world=(0, 0), world_trusted=True,
                      others=((329., 120., 20.),), own=((179., 107.), 8.))
    assert not view.found
    assert det.last_identity == 'rejected_other'


def test_strong_own_name_contradicting_other_projection_is_paused_not_forced(tmp_path):
    """同名证据落在他人区域内且与自己区域明显分离：记录冲突并暂停（不强行采纳任何一方）。"""
    det, scene = setup(tmp_path)
    view = det.detect(scene, 1., world=(0, 0), world_trusted=True,
                      others=(region((180., 150.), 24.),), own=((60., 190.), 8.))
    assert not view.found
    assert det.last_identity == 'rejected_other' and det.diag.get('projection_conflict') is True


def test_overlapping_regions_block_swap_without_faking_a_new_identity(tmp_path):
    det, scene = setup(tmp_path)
    det.body = SimpleNamespace(learn=lambda *a, **k: pytest.fail('歧义期间不得学习模板'))
    view = det.detect(only_other(scene), 1., world=(0, 0), world_trusted=True,
                      others=((335., 137., 24.),), own=(329., 137., 8.))
    assert not view.found
    assert det.last_identity == 'ambiguous'
    assert 'other_overlap' in det.diag.get('rejected', [])


def test_unrelated_other_region_does_not_block_the_real_candidate(tmp_path):
    det, scene = setup(tmp_path)
    view = det.detect(scene, 1., world=(0, 0), world_trusted=True,
                      others=(region((330., 150.), 22.),), own=region((180., 150.), 10.))
    assert view.found and view.nametag_center[0] == pytest.approx(180, abs=2)
    assert 'other_player' not in det.diag.get('rejected', [])


def test_learning_switch_freezes_dynamic_templates(tmp_path):
    det, scene = setup(tmp_path)
    calls = []
    det.body = SimpleNamespace(learn=lambda *a, **k: calls.append(a))
    det.feature.configured = True
    view = det.detect(scene, 1., world=(0, 0), world_trusted=True, learn=False)
    assert view.found and not calls
    view = det.detect(scene, 1.1, world=(0, 0), world_trusted=True, learn=True)
    assert view.found and calls


def test_invalid_other_regions_are_ignored_instead_of_hard_excluding(tmp_path):
    det, scene = setup(tmp_path)
    view = det.detect(scene, 1., world=(0, 0), world_trusted=True,
                      others=((float('nan'), 150., 20.), (330., 150., 0.), None, ('x', 1, 2)),
                      own=region((180., 150.), 10.))
    assert view.found


def test_occlusion_tracking_also_respects_other_player_regions(tmp_path):
    det, scene = setup(tmp_path, feature=True)
    assert det.detect(scene, 1., world=(0, 0), world_trusted=True).found
    hidden = scene.copy()
    hidden[142:178, 150:210] = 30
    tracked = det.detect(hidden, 1.1, world=(0, 0), world_trusted=True,
                         others=(region((180., 150.), 26.),), own=region((180., 150.), 6.))
    assert not tracked.found
    assert det._joint_at == 1


def test_moving_context_never_learns_a_rejected_candidate(tmp_path):
    """连续两帧都在他人区域内的候选也不能建立或替换锁定。"""
    det, scene = setup(tmp_path)
    other = only_other(scene)
    for ts in (1., 1.1, 1.2):
        view = det.detect(other, ts, world=(0, 0), world_trusted=True,
                          others=(region((330., 150.), 22.),), own=region((180., 150.), 10.))
        assert not view.found
    assert det._joint_at is None and det._confirmed is None and det._challenger is None


def body_setup(tmp_path):
    """整身兜底：自己的名牌确认后整身被遮挡，同一外观出现在别处。"""
    det, scene = setup(tmp_path, body=True)
    rng = np.random.default_rng(17)
    body = rng.integers(40, 220, (48, 32, 3), dtype=np.uint8)
    det.body.add_static(body, np.full((48, 32), 255, np.uint8), (16, 60))
    return det, scene, body


def paint_body(scene, body, center):
    """把整身模板画到给定名牌中心位置（模板偏移 (16,60)）。"""
    frame = np.full_like(scene, 30)
    x, y = int(center[0]-16), int(center[1]-60)
    frame[y:y+48, x:x+32] = body
    return frame


def test_body_fallback_also_respects_other_player_regions(tmp_path):
    """审核 R7 复现：没有帽子 feature 的整身兜底不能把确认位置挪到别人身上。"""
    det, scene, body = body_setup(tmp_path)
    view = det.detect(scene, 1., world=(0, 0), world_trusted=True)
    assert view.found and det._confirmed[0] == pytest.approx((180., 150.), abs=2.)
    own_center = (180., 150.)
    other_center = (219., 150.)                 # 他人脚底 (218,137)：与自己区域明显分离
    frame = paint_body(scene, body, other_center)
    blocked = det.detect(frame, 1.2, world=None, world_trusted=False,
                         others=((218., 120., 20.),), own=(feet(own_center)[0], feet(own_center)[1], 8.),
                         learn=False)
    assert not blocked.found
    assert det._confirmed[0] == pytest.approx(own_center, abs=2.)   # 确认位置没有被挪走
    # 同一画面没有他人证据时旧行为保留：整身兜底照旧命中
    det2, scene2, body2 = body_setup(tmp_path/'plain')
    det2.detect(scene2, 1., world=(0, 0), world_trusted=True)
    allowed = det2.detect(paint_body(scene2, body2, other_center), 1.2, world=None)
    assert allowed.found and allowed.source == 'body'
