"""Reference template-area threshold, including downstream combat recalculation."""
from types import SimpleNamespace

import numpy as np
import pytest

from src.common.config import load_config
from src.perception.mobs import MobDetector
from src.perception.attack import evaluate_attack
from src.combat.targeting import coverage_at
from src.combat.sweep.skills import sweep_cast_view
from src.combat.cast import CastController
from tests.combat.test_combat import Driver, perception


@pytest.mark.parametrize('sizes, expected', [([(20, 30), (100, 100)], 600),
                                           ([(40, 40), (100, 100)], 1500)])
def test_threshold_uses_all_loaded_animation_frames(sizes, expected):
    detector = MobDetector.__new__(MobDetector)
    detector._animation_templates = {
        ('mob', 'stand'): [SimpleNamespace(gray=np.zeros(size)) for size in sizes]}
    assert detector.attack_overlap_area == expected


@pytest.mark.parametrize('threshold', [600, 1500])
@pytest.mark.parametrize('delta, expected', [(-.5, False), (0, True), (.5, True)])
def test_overlap_threshold_agrees_across_perception_sweep_and_cast(threshold, delta, expected):
    cfg = load_config()
    cfg['combat']['hit_mode'] = 'overlap'
    skill = cfg['skills']['thunderbolt']
    # Right boundary is x=270. Overlap height=50, width straddles threshold.
    x = 270 - (threshold + delta) / 50
    box = (x, 60, 100, 50)
    track = SimpleNamespace(world=(x, 100), world_bbox=box, fresh=True, track_id=1)
    attack = evaluate_attack((100, 100), [track], skill, min_overlap_area=threshold, hit_mode='overlap')
    assert bool(attack.in_range) is expected
    mob = dict(track_id=1, world=(x, 100), world_bbox=box, fresh=True,
               in_range=bool(attack.in_range), min_overlap_area=attack.min_overlap_area)
    assert bool(coverage_at([mob], 100, 100, skill, 0, mode='overlap')) is expected
    view = sweep_cast_view(perception([mob]), cfg)
    assert view['mobs'][0]['in_range'] is expected
    assert CastController(Driver(), cfg, wait=lambda _: False).cast(view)['ok'] is expected
    # Directional cast recomputes geometry independently of in_range.
    skill['needs_facing'] = True
    assert CastController(Driver(), cfg, wait=lambda _: False).cast(view, 'right')['ok'] is expected


def test_foot_mode_requires_foot_inside_and_allows_hold_hysteresis():
    cfg = load_config()
    assert cfg['combat']['hit_mode'] == 'foot'
    skill = cfg['skills']['thunderbolt']  # [-170, 170], player at x=100 -> right bound = 270
    # 大怪宽 104（半宽 52）：脚点在 285（框 233~337 擦进 37px），起手不算命中，连打防抖（20px 内，且外框仍重合）保住不松手
    edge_mob = dict(track_id=1, world=(285.0, 100.0), world_bbox=(233.0, 21.0, 104.0, 79.0),
                    fresh=True, in_range=False, min_overlap_area=1500)
    inside_mob = dict(track_id=2, world=(265.0, 100.0), world_bbox=(213.0, 21.0, 104.0, 79.0),
                      fresh=True, in_range=True, min_overlap_area=1500)
    far_mob = dict(track_id=3, world=(295.0, 100.0), world_bbox=(243.0, 21.0, 104.0, 79.0),
                   fresh=True, in_range=False, min_overlap_area=1500)

    start_view = sweep_cast_view(perception([edge_mob, inside_mob, far_mob]), cfg, holding=False)
    assert [m['in_range'] for m in start_view['mobs']] == [False, True, False]

    hold_view = sweep_cast_view(perception([edge_mob, inside_mob, far_mob]), cfg, holding=True)
    assert [m['in_range'] for m in hold_view['mobs']] == [True, True, False]

    # 浮空怪（如火精灵 rb.y=-22）：脚点横向进框 + 纵向身体高度有交集同样命中
    floating = dict(track_id=4, world=(250.0, 100.0), world_bbox=(230.0, 20.0, 40.0, 58.0),
                    fresh=True, in_range=False, min_overlap_area=600)
    float_view = sweep_cast_view(perception([floating]), cfg, holding=False)
    assert float_view['mobs'][0]['in_range'] is True
