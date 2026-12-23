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


def test_die1_is_suspect_while_visible_and_confirmed_only_after_vanishing():
    """死亡动作只算迹象：怪还在画面里就当受击的活怪（新鲜、跟随位置）；消失满 death_vanish_s 才确认。"""
    mot = tracker()
    mot.update([det()], 0)
    dying, = mot.update([det(ts=.1, action="die1")], .1)
    assert dying.action == "hit_suspect" and dying.raw_action == "die1" and dying.fresh and dying.last_seen == .1
    for t in (.3, .5, .9):        # 连续挨打：受击僵直被连续认成死亡，只要还在画面里就不确认（11-25）
        assert mot.update([det(ts=t, action="die1")], t)[0].action == "hit_suspect"
    assert mot.predict(1.3)[0].action == "hit_suspect"     # 消失 0.4s
    dead, = mot.predict(1.41)                               # 消失满 0.5s
    assert dead.action == "die1" and dead.last_seen == .9
    assert mot.predict(2.4)[0].action == "die1"     # 保持期内一直发布
    assert mot.predict(2.42) == ()


def test_hit_stagger_read_as_die_never_publishes_death():
    """11-25 打不死一击：受击僵直被认成 die1，1~6 帧后又站起来——不能算死，也不能当新刷的怪。"""
    mot = tracker()
    mot.update([det()], 0)
    for t in (.08, .16, .24):
        assert mot.update([det(ts=t, action="die1")], t)[0].action == "hit_suspect"
    alive, = mot.update([det(ts=.32, action="stand")], .32)
    assert alive.action == "stand" and alive.first_seen == 0


def test_mob_that_vanishes_while_suspect_is_confirmed_dead():
    mot = tracker()
    mot.update([det()], 0)
    mot.update([det(ts=.1, action="die1")], .1)
    assert mot.predict(.5)[0].action == "hit_suspect"
    assert mot.predict(.6)[0].action == "die1"


def test_confirmed_death_stays_published_through_hold_even_past_drop_time():
    """确认死亡后连续发布到保持期结束再删：只发布一帧时战斗层会错过击杀（11-25：691 次里 189 次没记上）。"""
    mot = tracker(death_hold_s=1.)
    mot.update([det()], 0)
    mot.update([det(ts=.1, action="die1")], .1)
    for t in (.9, 1.2, 1.8):                 # .9 时越过删除时限：确认，并保持到 1.9
        assert mot.predict(t)[0].action == "die1"
    assert mot.predict(1.91) == ()


def test_confirmed_death_never_absorbs_a_new_detection():
    """确认死亡的怪已从画面消失：原处再出现的是别的怪，新开活轨迹；死轨迹只留着发布死亡到保持期结束。
    11-25 22:12 实测：保持期内接新检测，把旁边的活怪当死怪藏了 1 秒（139 次）。"""
    mot = tracker(death_hold_s=1.)
    mot.update([det()], 0)
    mot.update([det(ts=.1, action="die1")], .1)
    dead, = mot.predict(.7)
    assert dead.action == "die1"
    out = mot.update([det(ts=1., action="stand")], 1.)
    by_id = {m.track_id: m for m in out}
    assert by_id[dead.track_id].action == "die1"                        # 死轨迹照样发布死亡
    (new,) = [m for m in out if m.track_id != dead.track_id]
    assert new.action == "stand" and new.first_seen == 1. and new.fresh  # 活怪是新轨迹、可以打
    mot.update([det(ts=1.5, action="stand")], 1.5)
    assert [m.track_id for m in mot.predict(1.71)] == [new.track_id]     # 保持期过后死轨迹删掉


def test_empty_hp_bar_is_a_death_sign_confirmed_on_vanishing():
    mot = tracker()
    mot.update([det()], 0)
    track, = mot.update([det(ts=.1, action="die1")], .1)
    mot.mark_killed([track.track_id], .1, 1.5)
    assert mot.predict(.15)[0].action == "hit_suspect"
    dead, = mot.predict(.6)
    assert dead.action == "die_hp" and dead.killed_by_hp


def test_hp_bar_false_alarm_on_a_living_mob_is_dropped_after_hold():
    """多段血时清空血条会误报：怪一直活着在画面里，保持期过后读到活体就撤销。"""
    mot = tracker()
    mot.update([det()], 0)
    mot.mark_killed([1], 0, 1.2)
    for t in (.3, .6, .9):        # 一直在画面里、读成活体：保持期内仍是死亡迹象
        assert mot.update([det(ts=t, action="stand")], t)[0].action == "hit_suspect"
    alive, = mot.update([det(ts=1.25, action="stand")], 1.25)
    assert alive.action == "stand" and not alive.killed_by_hp and not alive.hp_empty


def test_empty_hp_bar_is_flagged_until_death_is_confirmed():
    mot = tracker()
    mot.update([det()], 0)
    assert not mot.predict(0)[0].hp_empty
    mot.mark_killed([1], .1, 1.5)
    suspect, = mot.predict(.15)
    assert suspect.action == "hit_suspect" and suspect.hp_empty
    dead, = mot.predict(.6)
    assert dead.killed_by_hp and not dead.hp_empty


def test_empty_hp_bar_flag_expires_while_the_mob_is_still_alive():
    """11-29 实测：剩一丝血读成空条、挨打一直读成 hit1，原来就一直不打；第一次空条后 hp_release_s 内才标空，
    之后每帧再读到空条也不重新开始。"""
    mot = tracker(hp_release_s=.6)
    mot.update([det()], 0)
    flags = []
    for t in (.1, .3, .5, .7, .9):
        mot.mark_killed([1], t, 1.5)
        flags.append(mot.update([det(ts=t, action="hit1")], t)[0].hp_empty)
    assert flags == [True, True, True, False, False]


def test_hp_release_ms_samples_per_track_lognormal_window():
    mot = tracker(hp_release_ms=[450, 580, 850])
    durs = []
    for i in range(1, 40):
        t0 = float(i)
        mot.update([det(x=100 + i * 200, ts=t0)], t0)
        tid = max(mot._tracks)
        mot.mark_killed([tid], t0, 1.5)
        tr = mot._tracks[tid]
        durs.append((tr.hp_release_until - tr.hp_since) * 1000)
    assert min(durs) >= 450 and max(durs) <= 850 and len({round(d, 1) for d in durs}) > 15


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


def test_coordinate_mode_change_preserves_identity_with_reprojection():
    mot = tracker()
    first, = mot.update([det()], 0)
    second, = mot.update([det(ts=.1)], .1, Projection())
    assert second.track_id == first.track_id and second.world == (910, 320)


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
    assert tracks[0].brief()["velocity_coordinates"] == "screen"
    assert evaluate_attack((1000, 500), tracks, THUNDER).in_range == ()


def test_hit_label_while_suspect_keeps_pending_death():
    """模板识别会把将死的怪读成 hit1（11-04）：挂起中读到受击不撤销，照样按时确认。"""
    mot = tracker()
    mot.update([det()], 0)
    mot.update([det(ts=.1, action="die1")], .1)
    assert mot.update([det(ts=.3, action="hit1")], .3)[0].action == "hit_suspect"
    assert mot.predict(.8)[0].action == "die1"


def test_die_vanished_triggers_early_for_release_while_keeping_death_confirm_at_half_second():
    """12-22 方案A：见过视觉死亡动作且消失满 die_release_vanish_s（0.15s）即标 die_vanished，
    但正式死亡确认仍等满 death_vanish_s（0.5s），未见死亡动作的活怪和仅空血条怪不受影响。"""
    mot = tracker(die_release_vanish_s=.15, death_vanish_s=.5)
    mot.update([det()], 0)
    dying, = mot.update([det(ts=.1, action="die1")], .1)
    assert dying.action == "hit_suspect" and not dying.die_vanished     # 还在画面里，不触发

    still_waiting, = mot.predict(.24)                                    # 消失 0.14s < 0.15s
    assert still_waiting.action == "hit_suspect" and still_waiting.fresh and not still_waiting.die_vanished

    vanished, = mot.predict(.25)                                         # 消失满 0.15s：触发松键标记，仍未正式判死
    assert vanished.action == "hit_suspect" and vanished.fresh and vanished.die_vanished

    confirmed, = mot.predict(.61)                                        # 消失满 0.5s：正式确认死亡
    assert confirmed.action == "die1" and not confirmed.die_vanished


def test_die_vanished_ignores_live_occlusion_and_hp_only_and_resets_on_comeback():
    """未见死亡动作的活怪遮挡、仅血条判空不触发 die_vanished；误报死亡后怪重新露头立即清除且不裂轨。"""
    mot = tracker(die_release_vanish_s=.15, death_vanish_s=.5)
    # 1. 纯活怪被特效遮挡 0.25s：绝不触发 die_vanished
    mot.update([det(x=0, ts=0)], 0)
    occluded, = mot.predict(.25)
    assert occluded.fresh and not occluded.die_vanished

    # 2. 仅空血条（从未见过视觉 die 动作）消失 0.25s：不触发 die_vanished
    mot.mark_killed([1], .25, 1.5)
    hp_only, = mot.predict(.45)
    assert hp_only.action == "hit_suspect" and not hp_only.die_vanished

    # 3. 见过 die1 后消失触发 die_vanished，但在 0.5s 前又重新识别为 die1/hit1 或站起来：立即清零不裂轨
    mot2 = tracker(die_release_vanish_s=.15, death_vanish_s=.5)
    first, = mot2.update([det(x=0, ts=0)], 0)
    mot2.update([det(x=0, ts=.1, action="die1")], .1)
    assert mot2.predict(.26)[0].die_vanished is True
    # 再次看到 hit1/die1 刷新 last_seen：计时归零
    seen_again, = mot2.update([det(x=0, ts=.28, action="hit1")], .28)
    assert seen_again.track_id == first.track_id and not seen_again.die_vanished
    assert mot2.predict(.44)[0].die_vanished is True
    # 误报恢复成活怪 stand：保持原 track_id 与 first_seen，彻底撤销 die_vanished
    recovered, = mot2.update([det(x=0, ts=.46, action="stand")], .46)
    assert recovered.track_id == first.track_id and recovered.first_seen == 0
    assert recovered.action == "stand" and not recovered.die_vanished

    # 4. die_release_vanish_s=0 关闭该功能
    mot_off = tracker(die_release_vanish_s=0, death_vanish_s=.5)
    mot_off.update([det(ts=0)], 0)
    mot_off.update([det(ts=.1, action="die1")], .1)
    assert not mot_off.predict(.4)[0].die_vanished
