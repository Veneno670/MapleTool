"""06A §12 #2 强证据区分度、#4 弱簇规则、#20 真实夹具，以及模板工具。"""

import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from src.player.evidence import Evidence, EvidenceExtractor, cluster
from src.player.templates import PlayerTemplates, foreground_mask, glyph_mask, polygon_mask
from src.player.tracker import SelfTrackingParams
from tests._player_synth import LEGACY, other_tag, params, tag_images

ROOT = Path(__file__).resolve().parents[1]


def extractor():
    p = SelfTrackingParams.from_cfg(params())
    t = PlayerTemplates(LEGACY, p.glyph_s_max, p.glyph_v_min)
    return EvidenceExtractor(t, p), p


def canvas_with(tag, bg=(90, 120, 140)):
    image = np.full((60, 120, 3), bg, np.uint8)
    image[20:20+tag.shape[0], 30:30+tag.shape[1]] = tag
    return image


def test_glyph_mask_drops_decoration_touching_the_border():
    tag, _, _ = tag_images()
    mask = glyph_mask(tag, 60, 170)
    # 两端云朵贴着模板边界，不算字形；中间的“林皇”保留
    assert not mask[:, :8].any() and not mask[:, -6:].any()
    assert mask[:, 12:36].sum() > 40


def test_strong_name_is_discriminative_against_other_text_on_same_plate():
    ex, p = extractor()
    tag, _, _ = tag_images()
    mine = canvas_with(tag)
    feet = (30+22.5+ex.t.feet_offset[0], 20+7.5+ex.t.feet_offset[1])
    names = ex.local_names(cv2.cvtColor(mine, cv2.COLOR_BGR2GRAY), mine, feet, 10)
    assert names and names[0].strong and names[0].score >= p.name_strong_score
    other = canvas_with(other_tag(tag))
    gray = cv2.cvtColor(other, cv2.COLOR_BGR2GRAY).astype(np.float32)
    best = float(cv2.matchTemplate(gray, ex.name.image, cv2.TM_CCOEFF_NORMED).max())
    assert best < p.name_strong_score-p.name_strong_margin


def test_plate_color_check_rejects_same_text_on_a_different_plate():
    ex, p = extractor()
    tag, _, _ = tag_images()
    recolored = tag.copy()
    plate = ~glyph_mask(tag, 60, 170)
    recolored[plate] = (20, 20, 20)        # 默认黑底名牌
    image = canvas_with(recolored)
    feet = (30+22.5+ex.t.feet_offset[0], 20+7.5+ex.t.feet_offset[1])
    names = ex.local_names(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), image, feet, 10)
    assert names and not any(e.strong for e in names)


def test_two_equally_good_names_are_not_strong():
    ex, p = extractor()
    tag, _, _ = tag_images()
    image = np.full((60, 200, 3), (90, 120, 140), np.uint8)
    image[20:35, 30:75] = tag
    image[20:35, 120:165] = tag
    found, complete = ex.wide_scan(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), image, 1000,
                                   ex.coarse_inputs(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)))
    assert complete
    good = [e for e in found if e.score >= p.name_strong_score]
    assert len(good) == 2 and not any(e.strong for e in found)


def ev(kind, feet, score=.9, strong=False, part=''):
    return Evidence(kind, score, feet, (0, 0, 1, 1), part, strong)


def test_weak_cluster_rules():
    r = 6
    # 单一类型不构成候选（勋章三块也只是一种）
    assert cluster([ev('medal', (0, 0), part='whole'), ev('medal', (1, 0), part='left')], r) == []
    assert cluster([ev('name_part', (0, 0), part='0'), ev('name_part', (1, 0), part='1')], r) == []
    # 两种不同部位指向同一脚底才构成弱簇
    got = cluster([ev('name_part', (0, 0)), ev('medal', (2, 1))], r)
    assert len(got) == 1 and not got[0].strong and got[0].kinds == {'name_part', 'medal'}
    # 不同位置露出的部位不会被拼成一个簇
    assert cluster([ev('name_part', (0, 0)), ev('medal', (20, 0))], r) == []
    # 强证据单独就是候选
    strong = cluster([ev('name_full', (5, 5), 1., True)], r)
    assert len(strong) == 1 and strong[0].strong


def test_real_fixtures_put_the_best_cluster_on_the_annotated_feet():
    ex, p = extractor()
    labels = json.loads((ROOT/'tests/fixtures/m4-annotations.json').read_text(encoding='utf-8'))
    for name in ('standing', 'pets', 'rope'):
        image = cv2.imread(str(ROOT/f'tests/fixtures/m4-player-{name}.png'))
        label = labels[f'm4-player-{name}.png']
        truth = label.get('visible_feet') or label['template_feet_anchor']
        names, weak = ex.track(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), image, truth, 40)
        clusters = cluster(names+weak, p.cluster_px)
        best = max(clusters, key=lambda c: (c.strong, c.score))
        assert best.strong, name
        assert np.hypot(best.feet[0]-truth[0], best.feet[1]-truth[1]) <= 4, name
    # 柱子挡住名牌、勋章只露两端：只剩勋章边缘块（单一类型，不构成候选），但位置仍对得上
    image = cv2.imread(str(ROOT/'tests/fixtures/m4-player-pillar.png'))
    truth = labels['m4-player-pillar.png']['template_feet_anchor']
    names, weak = ex.track(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), image, truth, 40)
    medals = [e for e in weak if e.kind == 'medal']
    assert medals and not names
    assert min(np.hypot(e.feet[0]-truth[0], e.feet[1]-truth[1]) for e in medals) <= 4
    assert cluster(names+weak, p.cluster_px) == []


def test_polygon_and_foreground_masks():
    mask = polygon_mask([(1, 1), (20, 1), (20, 20), (1, 20)], 24, 24)
    assert mask.shape == (24, 24) and mask[10, 10] == 255 and mask[0, 0] == 0
    for points in ([(1, 1), (5, 5)], [(1, 1), (30, 1), (5, 5)], [(0, 0), (10, 10), (10, 0), (0, 10)],
                   [(1, 1), (2, 1), (2, 2)]):
        with pytest.raises(ValueError):
            polygon_mask(points, 24, 24)
    image = np.full((80, 80, 3), 30, np.uint8)
    cv2.circle(image, (40, 40), 14, (40, 200, 230), -1)
    fg = foreground_mask(image, (20, 20, 40, 40))
    assert fg.shape == (40, 40) and fg[20, 20] == 255 and fg[1, 1] == 0
    with pytest.raises(ValueError):
        foreground_mask(image, (70, 70, 40, 40))


def test_missing_or_textless_templates_are_not_ready(tmp_path):
    assert not PlayerTemplates(tmp_path, 60, 170).ready
    cv2.imwrite(str(tmp_path/'nametag.png'), np.full((15, 45, 3), 40, np.uint8))
    cv2.imwrite(str(tmp_path/'medal.png'), np.full((15, 80, 3), 40, np.uint8))
    (tmp_path/'meta.json').write_text(json.dumps({'feet_offset': [0, -14], 'medal_offset': [0, 18]}))
    t = PlayerTemplates(tmp_path, 60, 170)
    assert not t.ready and 'nametag_glyph' in t.missing


def test_body_template_ignores_the_nametag_and_title_pixels(tmp_path):
    """截取的整身框包含名牌：名字被挡时整身弱证据不能跟着失效，也不能和名字证据重复计数。"""
    import cv2 as _cv2
    from tests._player_synth import Actor, Scene, template_dir
    p = SelfTrackingParams.from_cfg(params())
    directory = template_dir(tmp_path, body=True)
    # 把名牌/称号画进整身模板，模拟真实截取（帽子顶到名牌下沿）
    tag, medal, meta = tag_images()
    body = _cv2.imread(str(directory/'body.png'))
    mask = _cv2.imread(str(directory/'body_mask.png'), _cv2.IMREAD_GRAYSCALE)
    h, w = body.shape[:2]
    canvas = np.zeros((h+40, w+80, 3), np.uint8)
    cmask = np.zeros(canvas.shape[:2], np.uint8)
    canvas[:h, 40:40+w], cmask[:h, 40:40+w] = body, mask
    fo = meta['feet_offset']
    feet = (40+w/2, h)
    cx, cy = feet[0]-fo[0], feet[1]-fo[1]
    canvas[int(cy-7.5):int(cy-7.5)+15, int(cx-22.5):int(cx-22.5)+45] = tag
    cmask[int(cy-7.5):int(cy-7.5)+15, int(cx-22.5):int(cx-22.5)+45] = 255
    _cv2.imwrite(str(directory/'body.png'), canvas)
    _cv2.imwrite(str(directory/'body_mask.png'), cmask)
    meta['body_offset'] = [cx, cy]
    (directory/'meta.json').write_text(json.dumps(meta), encoding='utf-8')
    t = PlayerTemplates(directory, p.glyph_s_max, p.glyph_v_min)
    ex = EvidenceExtractor(t, p)
    body_tpl = next(tpl for tpl in ex.weak if tpl.kind == 'body' and tpl.part == 'normal')
    tx, ty = int(round(cx-22.5)), int(round(cy-7.5))
    assert not body_tpl.mask[ty:ty+15, tx:tx+45].any()
    assert body_tpl.mask.any()
    # 名牌被挡：整身仍然匹配
    scene = Scene(actors=[Actor((1200., 700.), body=True, occlude_name=True)])
    image = scene.render()
    truth = (300., 200.)
    _, weak = ex.track(_cv2.cvtColor(image, _cv2.COLOR_BGR2GRAY), image, truth, 30)
    assert any(e.kind == 'body' and np.hypot(e.feet[0]-truth[0], e.feet[1]-truth[1]) <= 2 for e in weak)


def test_learned_templates_are_matched_only_when_static_evidence_is_not_enough():
    """性能：静态模板在估计位置附近已经凑成候选簇时不再匹配在线学习模板。"""
    from src.player.evidence import _Template
    ex, p = extractor()
    tag, medal, meta = tag_images()
    image = np.full((200, 300, 3), (90, 120, 140), np.uint8)
    fo, mo = meta['feet_offset'], meta['medal_offset']
    feet = (150., 120.)
    cx, cy = feet[0]-fo[0], feet[1]-fo[1]
    image[int(cy-7.5):int(cy-7.5)+15, int(cx-22.5):int(cx-22.5)+45] = tag
    mx, my = cx+mo[0], cy+mo[1]
    image[int(my-7.5):int(my-7.5)+15, int(mx-53):int(mx-53)+106] = medal
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    patch = image[60:120, 130:170].astype(np.float32)
    learned = [[_Template('body', 'learned_normal', patch, np.ones(patch.shape[:2], np.uint8), (20., 60.), .62),
                _Template('body', 'learned_mirror', patch[:, ::-1].copy(), np.ones(patch.shape[:2], np.uint8), (20., 60.), .62)]]
    calls = []
    original = ex._match_weak
    ex._match_weak = lambda tpl, *a: calls.append(tpl.part) or original(tpl, *a)
    names, weak = ex.track(gray, image, feet, 24, learned)
    assert names and not any(c.startswith('learned') for c in calls)
    # 名牌和勋章都被挡住：静态证据凑不成候选，才去匹配学习模板
    hidden = np.full_like(image, (90, 120, 140))
    hidden[60:120, 130:170] = image[60:120, 130:170]
    calls.clear()
    ex.track(cv2.cvtColor(hidden, cv2.COLOR_BGR2GRAY), hidden, feet, 24, learned)
    assert 'learned_normal' in calls
