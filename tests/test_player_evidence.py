"""视觉证据与候选簇（06A §5）：强证据区分度、弱簇规则、真实夹具。"""
import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from src.common.config import ROOT, load_config
from src.player.evidence import Cluster, Evidence, EvidenceExtractor
from src.player.templates import PlayerTemplates
from src.player.tracker import SelfParams

PLATE = (40, 40, 160)      # BGR：高饱和蓝紫底板（不属于字形像素）
TEXT = (255, 255, 255)


def params():
    return SelfParams.from_cfg(load_config()['perception']['self_tracking'])


def nametag(text='AB', plate=PLATE, size=(48, 18)):
    width, height = size
    tag = np.full((height, width, 3), plate, np.uint8)
    cv2.putText(tag, text, (4, height - 5), cv2.FONT_HERSHEY_SIMPLEX, .45, TEXT, 1, cv2.LINE_AA)
    return tag


def medal(size=(36, 20), seed=3):
    rng = np.random.default_rng(seed)
    return rng.integers(0, 255, (size[1], size[0], 3), dtype=np.uint8)


def templates_dir(tmp_path, *, tag=None, medal_image=None):
    directory = tmp_path / 'player'
    directory.mkdir(exist_ok=True)
    cv2.imwrite(str(directory / 'nametag.png'), tag if tag is not None else nametag())
    cv2.imwrite(str(directory / 'medal.png'), medal_image if medal_image is not None else medal())
    (directory / 'meta.json').write_text(json.dumps(
        {'character': '测试', 'medal_offset': [0., 18.], 'feet_offset': [-4., -14.]}),
        encoding='utf-8')
    return directory


def extractor(tmp_path, **kwargs):
    templates = PlayerTemplates(templates_dir(tmp_path, **kwargs), load_config()['perception']['self_tracking'])
    return templates, EvidenceExtractor(templates, params())


def frame_with(tag, position=(20, 20), size=(200, 120), medal_image=None, plate_offset=(0, 18)):
    image = np.full((size[1], size[0], 3), 90, np.uint8)
    height, width = tag.shape[:2]
    x, y = position
    image[y:y + height, x:x + width] = tag
    if medal_image is not None:
        mh, mw = medal_image.shape[:2]
        mx = x + width // 2 - mw // 2 + plate_offset[0]
        my = y + height // 2 + plate_offset[1] - mh // 2
        image[my:my + mh, mx:mx + mw] = medal_image
    return image


# ---- 强证据 ----

def test_own_nameplate_is_strong_evidence_with_correct_feet(tmp_path):
    _, extractor_ = extractor(tmp_path)
    template = nametag()
    frame = frame_with(template)
    clusters = extractor_.clusters(frame, (0, 0, frame.shape[1], frame.shape[0]))
    assert len(clusters) == 1
    cluster = clusters[0]
    assert cluster.strong and cluster.valid
    # 名牌中心 = (20+24, 20+9) → 加 feet_offset(-4,-14) → (40, 15)
    assert cluster.feet == pytest.approx((40., 15.), abs=.6)
    assert cluster.nametag_box is not None


def test_other_text_on_the_same_plate_fails_the_strong_threshold(tmp_path):
    _, extractor_ = extractor(tmp_path)
    threshold = params().name_strong_score - params().name_strong_margin
    frame = frame_with(nametag('XYZ'))
    clusters = extractor_.clusters(frame, (0, 0, frame.shape[1], frame.shape[0]))
    assert all(not cluster.strong for cluster in clusters)
    # 直接看整牌证据的分数：必须明显低于阈值
    evidences = extractor_._name_full(frame, (0, 0, frame.shape[1], frame.shape[0]))
    assert all(item.score < threshold for item in evidences)


def test_different_plate_colour_is_rejected_even_with_identical_text(tmp_path):
    _, extractor_ = extractor(tmp_path)
    frame = frame_with(nametag(plate=(30, 160, 40)))     # 同字不同底板颜色
    evidences = extractor_._name_full(frame, (0, 0, frame.shape[1], frame.shape[0]))
    assert evidences == []


def test_two_identical_plates_are_both_reported_not_merged(tmp_path):
    """同一帧两块一样的名牌都要如实报出来；“多强簇不推进”由身份状态机决定（06A §6.2）。"""
    _, extractor_ = extractor(tmp_path)
    tag = nametag()
    frame = frame_with(tag, position=(10, 20))
    height, width = tag.shape[:2]
    frame[20:20 + height, 130:130 + width] = tag          # 同一块名牌出现两次
    evidences = extractor_._name_full(frame, (0, 0, frame.shape[1], frame.shape[0]))
    assert len(evidences) == 2 and all(item.score >= params().name_strong_score
                                       for item in evidences)


# ---- 弱簇规则 ----

def test_single_evidence_type_is_not_a_candidate():
    extractor_ = EvidenceExtractor(PlayerTemplates.__new__(PlayerTemplates), params())
    only_medal = [Evidence('medal', (100., 100.), .95)]
    assert extractor_._cluster(only_medal) == []
    two_parts = [Evidence('name_part', (100., 100.), .9, detail={'segment': 0}),
                 Evidence('name_part', (100.5, 100.), .9, detail={'segment': 1})]
    assert extractor_._cluster(two_parts) == []
    two_kinds = two_parts + [Evidence('medal', (100., 100.), .9)]
    clusters = extractor_._cluster(two_kinds)
    assert len(clusters) == 1 and clusters[0].weak and not clusters[0].strong
    assert clusters[0].name_parts == 2 and clusters[0].kinds == ('medal', 'name_part')


def test_parts_at_different_positions_are_not_merged():
    extractor_ = EvidenceExtractor(PlayerTemplates.__new__(PlayerTemplates), params())
    far = [Evidence('name_part', (10., 10.), .9),
           Evidence('medal', (200., 10.), .9),
           Evidence('hat', (400., 10.), .9)]
    assert extractor_._cluster(far) == []


def test_occluded_plate_plus_medal_forms_a_weak_cluster(tmp_path):
    _, extractor_ = extractor(tmp_path, tag=nametag('ABCDEF'))
    tag = nametag('ABCDEF')
    frame = frame_with(tag, medal_image=medal())
    height, width = tag.shape[:2]
    # 左半张名牌（含前半段文字）被挡住：整牌证据失效，但右侧分段与勋章还在
    frame[20:20 + height, 20:20 + width // 2] = 90
    assert extractor_._name_full(frame, (0, 0, frame.shape[1], frame.shape[0])) == []
    clusters = extractor_.clusters(frame, (0, 0, frame.shape[1], frame.shape[0]))
    assert len(clusters) == 1
    cluster = clusters[0]
    assert cluster.weak and not cluster.strong
    assert 'medal' in cluster.kinds and 'name_part' in cluster.kinds
    assert cluster.feet[0] == pytest.approx(40., abs=1.)


# ---- 真实夹具（§12 #20） ----

FIXTURES = ROOT / 'tests/fixtures'
EXPECTED = {
    'm4-player-standing.png': (72.5, 81.),
    'm4-player-pets.png': (92., 81.),
    'm4-player-rope.png': (92., 81.),
}


@pytest.mark.parametrize('name,expected', sorted(EXPECTED.items()))
def test_real_fixtures_best_cluster_is_within_four_pixels(name, expected):
    templates = PlayerTemplates(FIXTURES / 'player_legacy', load_config()['perception']['self_tracking'])
    extractor_ = EvidenceExtractor(templates, params())
    image = cv2.imread(str(FIXTURES / name))
    clusters = extractor_.clusters(image, (0, 0, image.shape[1], image.shape[0]))
    assert clusters, '必须能找到候选簇'
    best = clusters[0]
    assert best.valid
    assert abs(best.feet[0] - expected[0]) <= 4. and abs(best.feet[1] - expected[1]) <= 4.


def test_pillar_fixture_only_shows_a_medal_fragment_and_stays_uncertain():
    """柱子里只剩勋章的一小段：单一类型证据不构成候选（06A §5.3），不能凭它定位置。"""
    templates = PlayerTemplates(FIXTURES / 'player_legacy', load_config()['perception']['self_tracking'])
    extractor_ = EvidenceExtractor(templates, params())
    image = cv2.imread(str(FIXTURES / 'm4-player-pillar.png'))
    clusters = extractor_.clusters(image, (0, 0, image.shape[1], image.shape[0]))
    assert clusters == []


def test_cluster_brief_and_properties():
    cluster = Cluster((1.234, 2.345), ('name_full',), 0, .95)
    assert cluster.strong and not cluster.weak and cluster.brief()['strong'] is True
    weak = Cluster((0., 0.), ('hat', 'medal'), 0, .8)
    assert weak.weak and not weak.strong and weak.valid
    single = Cluster((0., 0.), ('hat',), 0, .8)
    assert not single.valid
