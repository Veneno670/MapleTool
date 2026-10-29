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
    skill = cfg['skills']['thunderbolt']
    # Right boundary is x=270. Overlap height=50, width straddles threshold.
    x = 270 - (threshold + delta) / 50
    box = (x, 60, 100, 50)
    track = SimpleNamespace(world=(x, 100), world_bbox=box, fresh=True, track_id=1)
    attack = evaluate_attack((100, 100), [track], skill, min_overlap_area=threshold)
    assert bool(attack.in_range) is expected
    mob = dict(track_id=1, world=(x, 100), world_bbox=box, fresh=True,
               in_range=bool(attack.in_range), min_overlap_area=attack.min_overlap_area)
    assert bool(coverage_at([mob], 100, 100, skill, 0)) is expected
    view = sweep_cast_view(perception([mob]), cfg)
    assert view['mobs'][0]['in_range'] is expected
    assert CastController(Driver(), cfg, wait=lambda _: False).cast(view)['ok'] is expected
    # Directional cast recomputes geometry independently of in_range.
    skill['needs_facing'] = True
    assert CastController(Driver(), cfg, wait=lambda _: False).cast(view, 'right')['ok'] is expected
