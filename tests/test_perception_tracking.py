"""MOT/攻击盒的手算离线序列，不需要捕获或输入驱动。"""
from dataclasses import FrozenInstanceError, dataclass
import json

import pytest

from src.perception.tracker import MobTracker, TrackedMob
from src.perception.attack import evaluate_attack


@dataclass(frozen=True)
class Detection:
    mob_id: str
    bbox: tuple
    score: float
    action: str
    ts: float
    anchor: tuple | None = None


@dataclass(frozen=True)
class Projection:
    player_feet: tuple = (100, 200)
    world_feet: tuple = (1000, 500)
    scale: float = 1.0

    def to_world(self, point):
        return tuple(w + (p - s) * self.scale for p, s, w in
                     zip(point, self.player_feet, self.world_feet))

    def to_screen(self, point):
        return tuple(s + (p - w) / self.scale for p, s, w in
                     zip(point, self.player_feet, self.world_feet))

    def box_to_world(self, box):
        return (*self.to_world(box[:2]), box[2] * self.scale, box[3] * self.scale)

    def box_to_screen(self, box):
        return (*self.to_screen(box[:2]), box[2] / self.scale, box[3] / self.scale)


def det(x=0, y=0, ts=0, mob_id="a", action="move", anchor=None):
    return Detection(mob_id, (x, y, 20, 20), .9, action, ts, anchor)


def tracker(**kw):
    return MobTracker(dict(ema_alpha=1, velocity_alpha=1, damping=1, **kw))


def test_single_hit_is_fresh_and_snapshot_is_frozen():
    item, = tracker().update([det()], 0)
    assert item.fresh and item.last_seen == 0
    assert item.world is None and item.velocity == (0, 0)
    with pytest.raises(FrozenInstanceError):
        item.fresh = False
    assert json.loads(json.dumps(item.brief()))["track_id"] == item.track_id


def test_same_species_crossing_uses_velocity_and_keeps_ids():
    mot = tracker()
    first = mot.update([det(0), det(100)], 0)
    mot.update([det(30, ts=.1), det(70, ts=.1)], .1)
    crossed = mot.update([det(40, ts=.2), det(60, ts=.2)], .2)
    assert [(t.track_id, t.bbox[0]) for t in crossed] == [
        (first[0].track_id, 60), (first[1].track_id, 40)]


def test_different_species_cannot_steal_existing_id():
    mot = tracker()
    first, = mot.update([det()], 0)
    tracks = mot.update([det(ts=.1, mob_id="b")], .1)
    assert len(tracks) == 2
    assert next(t for t in tracks if t.mob_id == "b").track_id > first.track_id


def test_velocity_is_pixels_per_second_and_prediction_is_not_a_hit():
    mot = tracker()
    mot.update([det()], 0)
    item, = mot.update([det(20, ts=.2)], .2)
    assert item.velocity == pytest.approx((100, 0))
    predicted, = mot.predict(.3)
    assert predicted.bbox == pytest.approx((30, 0, 20, 20))
    assert predicted.last_seen == .2 and predicted.ts == .3


def test_projection_removes_camera_motion_from_world_velocity():
    mot = tracker()
    first, = mot.update([det(100, 180)], 0, Projection())
    moved_camera = Projection((60, 240))
    second, = mot.update([det(60, 220, .1)], .1, moved_camera)
    assert second.track_id == first.track_id
    assert second.world == pytest.approx((1010, 500))
    assert second.velocity == pytest.approx((0, 0))
    assert second.world_bbox == pytest.approx((1000, 480, 20, 20))


def test_prediction_projects_world_box_using_current_camera():
    mot = tracker()
    mot.update([det(100, 180)], 0, Projection())
    predicted, = mot.predict(.1, Projection((60, 240)))
    assert predicted.bbox == pytest.approx((60, 220, 20, 20))
    assert predicted.world == pytest.approx((1010, 500))


def test_sprite_anchor_is_absolute_screen_point_and_survives_prediction():
    mot = tracker()
    item, = mot.update([det(100, 180, anchor=(105, 195))], 0, Projection())
    assert item.world == pytest.approx((1005, 495))
    predicted, = mot.predict(.1, Projection((60, 240)))
    assert predicted.world == pytest.approx((1005, 495))


def test_freshness_exact_boundary_and_drop_use_real_hit():
    mot = tracker()
    mot.update([det()], 0)
    assert mot.predict(.5)[0].fresh
    assert not mot.predict(.500001)[0].fresh
    assert len(mot.predict(.6)) == 1
    assert mot.predict(.600001) == ()


def test_die1_never_refreshes_live_hit_or_resurrects():
    mot = tracker()
    mot.update([det()], 0)
    dying, = mot.update([det(ts=.4, action="die1")], .4)
    assert dying.action == "die1" and dying.last_seen == 0
    assert not mot.update([det(ts=.51, action="die2")], .51)[0].fresh
    assert mot.update([det(ts=.61, action="die1")], .61) == ()


def test_isolated_die_animation_does_not_create_track():
    assert tracker().update([det(action="die1")], 0) == ()


def test_prediction_is_bounded_even_if_drop_buffer_is_long():
    mot = tracker(drop_s=3, max_predict_s=.5)
    mot.update([det()], 0)
    mot.update([det(20, ts=.2)], .2)
    assert mot.predict(2)[0].bbox[0] == pytest.approx(70)


def test_velocity_smoothing_and_speed_cap():
    mot = MobTracker(dict(ema_alpha=.5, velocity_alpha=.5, max_speed=100))
    mot.update([det()], 0)
    item, = mot.update([det(40, ts=.2)], .2)
    assert item.bbox[0] == pytest.approx(20)
    assert item.velocity == pytest.approx((50, 0))


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -.1, None])
def test_invalid_or_backward_time_rejected_without_poisoning_state(bad):
    mot = tracker()
    mot.update([det()], 0)
    with pytest.raises(ValueError):
        mot.predict(bad)
    assert mot.predict(.1)[0].fresh


@pytest.mark.parametrize("box", [(0, 0, 0, 20), (0, 0, -1, 20), (float("nan"), 0, 20, 20)])
def test_invalid_detection_geometry_rejected(box):
    with pytest.raises(ValueError):
        tracker().update([Detection("a", box, .9, "move", 0)], 0)


def test_reset_does_not_reuse_published_ids():
    mot = tracker()
    first, = mot.update([det()], 0)
    mot.reset()
    second, = mot.update([det()], 0)
    assert second.track_id > first.track_id


def target(track_id, box, world=None, fresh=True):
    return TrackedMob(track_id, "a", box, .9, "move", 0, 0, (0, 0),
                      world, box, fresh)


THUNDER = dict(lt=(-170, -70), rb=(170, 70), needs_facing=False)


def test_thunderbolt_is_symmetric_and_world_y_grows_down():
    tracks = [target(1, (820, 450, 20, 20), (830, 470)),
              target(2, (1160, 560, 20, 20), (1170, 580)),
              target(3, (990, 400, 20, 20), (1000, 420))]
    right = evaluate_attack((1000, 500), tracks, THUNDER, "right", Projection())
    left = evaluate_attack((1000, 500), tracks, THUNDER, "left", Projection())
    assert right.box_world == (830, 430, 340, 140)
    assert right.box_screen == (-70, 130, 340, 140)
    assert right.in_range == left.in_range == (1, 2)
    assert right.nearest_outside == 3
    assert json.loads(json.dumps(right.brief()))["in_range"] == [1, 2]


def test_attack_uses_rectangle_overlap_even_when_anchor_is_outside():
    view = evaluate_attack((0, 0), [target(8, (165, 0, 20, 20), (175, 20))], THUNDER)
    assert view.in_range == (8,)


def test_attack_excludes_stale_and_invalid_world_for_nearest_outside():
    tracks = [target(1, (0, 0, 20, 20), (10, 20), False),
              target(2, (180, 0, 20, 20), (190, 20), False),
              target(3, (200, 0, 20, 20), (210, 20)),
              target(4, (180, 0, 20, 20), None),
              target(5, (180, 0, 20, 20), (float("nan"), 20))]
    view = evaluate_attack((0, 0), tracks, THUNDER)
    assert view.in_range == () and view.nearest_outside == 3


def test_facing_skill_mirrors_horizontal_range_and_origin_offset():
    skill = dict(lt=(-20, -30), rb=(100, 10), needs_facing=True, origin_offset=(5, -2))
    assert evaluate_attack((1000, 500), (), skill, "right").box_world == (985, 468, 120, 40)
    assert evaluate_attack((1000, 500), (), skill, "left").box_world == (895, 468, 120, 40)


def test_missing_or_invalid_player_world_disables_attack():
    for feet in (None, (float("nan"), 0)):
        view = evaluate_attack(feet, [target(1, (0, 0, 20, 20), (10, 20))], THUNDER)
        assert view.box_world is None and view.in_range == () and view.nearest_outside is None


def test_invalid_skill_range_rejected():
    with pytest.raises(ValueError):
        evaluate_attack((0, 0), (), dict(lt=(10, 0), rb=(0, 1)))


def test_zero_iou_threshold_does_not_associate_arbitrarily_distant_mob():
    mot = tracker(min_iou=0, max_distance=30)
    first, = mot.update([det()], 0)
    tracks = mot.update([det(1000, ts=.1)], .1)
    assert len(tracks) == 2
    assert tracks[1].track_id > first.track_id


def test_predict_frequency_does_not_change_damped_trajectory():
    frequent = MobTracker(dict(ema_alpha=1, velocity_alpha=1, damping=.5))
    sparse = MobTracker(dict(ema_alpha=1, velocity_alpha=1, damping=.5))
    for mot in (frequent, sparse):
        mot.update([det()], 0)
        mot.update([det(20, ts=.2)], .2)
    frequent.predict(.3)
    assert frequent.predict(.4)[0].bbox == pytest.approx(sparse.predict(.4)[0].bbox)
    assert frequent.predict(.4)[0].bbox[0] == pytest.approx(37.411011, abs=.00001)


def test_nested_config_skill_range_and_touching_edge_is_outside():
    skill = dict(range=dict(lt=(-170, -70), rb=(170, 70)), needs_facing=False)
    view = evaluate_attack((0, 0), [target(2, (170, 0, 20, 20), (180, 20))], skill)
    assert view.box_world == (-170, -70, 340, 140)
    assert view.in_range == () and view.nearest_outside == 2


def test_coordinate_mode_change_discards_incompatible_track_without_reusing_id():
    mot = tracker()
    first, = mot.update([det()], 0)
    second, = mot.update([det(ts=.1)], .1, Projection())
    assert second.track_id > first.track_id and second.world == (910, 320)


def test_detection_timestamp_rejects_future_or_out_of_order_observation():
    mot = tracker()
    mot.update([det()], 0)
    mot.predict(.2)
    for timestamp in (.1, .4, float("nan")):
        with pytest.raises(ValueError):
            mot.update([det(ts=timestamp)], .3)
    assert mot.predict(.3)[0].last_seen == 0


def test_published_snapshot_does_not_mutate_after_new_live_hit():
    mot = tracker()
    old, = mot.update([det()], 0)
    mot.update([det(10, ts=.1)], .1)
    assert old.bbox == (0, 0, 20, 20) and old.velocity == (0, 0)


def test_world_speed_uses_projection_scale():
    mot = tracker()
    projection = Projection(scale=2)
    mot.update([det(100, 180)], 0, projection)
    item, = mot.update([det(110, 180, .2)], .2, projection)
    assert item.world_bbox == (1020, 460, 40, 40)
    assert item.world == (1040, 500) and item.velocity == pytest.approx((100, 0))


def test_actual_detection_projection_and_attack_contract_integrate():
    from src.perception.mobs import MobDetection
    from src.perception.projection import WorldProjection

    mot = tracker()
    projection = WorldProjection((100, 200), (1000, 500), 1)
    detections = [MobDetection("0130100", (100, 180, 20, 20), .9, "stand", 0, (105, 195))]
    tracks = mot.update(detections, 0, projection)
    view = evaluate_attack((1000, 500), tracks, THUNDER, projection=projection)
    assert tracks[0].world == (1005, 495)
    assert view.in_range == (tracks[0].track_id,)
    assert tracks[0].brief()["velocity_coordinates"] == "world"


def test_missing_current_projection_suppresses_world_attack_box():
    mot = tracker()
    mot.update([det(100, 180)], 0, Projection())
    tracks = mot.predict(.1)
    assert tracks[0].fresh
    assert tracks[0].world_bbox is None
    assert tracks[0].brief()["velocity_coordinates"] == "world"
    assert evaluate_attack((1000, 500), tracks, THUNDER).in_range == ()
