"""06A §12 #8–#12、#14–#16、#21：SelfTracker 在合成画面上的位置估计、时限、重置与学习门禁。"""

import math
import time

import numpy as np
import pytest

from src.player.contract import TrackingContext
from tests._player_synth import Actor, Scene, ctx, dot, params
from tests.test_player_identity import ME, Run, lock, near


def test_stationary_long_occlusion_keeps_identity_and_error(tmp_path):
    me = Actor(ME)
    scene = Scene(actors=[me])
    run = Run(tmp_path, scene)
    locked = lock(run)
    strong_ts = locked.last_strong_ts
    me.occlude_name, me.medal = True, False
    first = run.step()
    errors = []
    for _ in range(300):                      # 600 秒模拟时间（2 s/帧）
        o = run.step(dt=2.)
        assert o.identity == 'locked' and o.position == 'estimated', o.reason
        errors.append(o.error_screen)
    assert errors[-1] == pytest.approx(first.error_screen)        # 静止背景：误差不增长
    assert o.last_strong_ts == strong_ts and o.last_seen_ts == locked.last_seen_ts
    assert near(o, run.truth(), max(o.error_screen))


@pytest.mark.parametrize('mode', ['stationary', 'patrol'])
def test_camera_motion_moves_the_estimate_within_its_error(tmp_path, mode):
    me = Actor(ME)
    scene = Scene(actors=[me])
    run = Run(tmp_path, scene, mode=mode)
    lock(run)
    me.occlude_name, me.medal = True, False
    for k in range(12):
        # 镜头跟随：人物与镜头一起右移；以及只有镜头在动
        scene.origin = (scene.origin[0]+3, scene.origin[1]+(1 if k % 2 else 0))
        if k < 6:
            me.world = (me.world[0]+3, me.world[1])
        o = run.step()
        assert o.position == 'estimated', o.reason
        assert abs(o.feet_screen[0]-run.truth()[0]) <= o.error_screen[0]
        assert abs(o.feet_screen[1]-run.truth()[1]) <= o.error_screen[1]


def test_textureless_scene_makes_the_estimate_unusable(tmp_path):
    me = Actor(ME)
    scene = Scene(actors=[me])
    run = Run(tmp_path, scene)
    lock(run)
    me.occlude_name, me.medal = True, False
    scene.texture = False
    o = run.step()
    assert o.position == 'unusable' and o.reason == 'scene_unmeasured'
    assert o.identity == 'locked'


@pytest.mark.parametrize('bad', [dict(confidence=.3), dict(ambiguous=True), dict(held=True)])
def test_untrusted_dot_blocks_estimate_but_not_visual(tmp_path, bad):
    me = Actor(ME)
    scene = Scene(actors=[me])
    run = Run(tmp_path, scene)
    lock(run)
    visible = run.step(**bad)
    assert visible.position == 'visual'           # 有视觉证据且 Pose.ok：照常 visual
    me.occlude_name, me.medal = True, False
    hidden = run.step(**bad)
    assert hidden.position == 'unusable' and hidden.reason == 'dot_untrusted'


def test_missing_pose_keeps_seen_but_no_position(tmp_path):
    run = Run(tmp_path, Scene(actors=[Actor(ME)]))
    lock(run)
    o = run.step(ok=False)
    assert o.seen and o.evidence == 'strong' and o.position == 'unusable' and o.reason == 'pose_unavailable'


def test_patrol_time_limits(tmp_path):
    me = Actor(ME)
    run = Run(tmp_path, Scene(actors=[me]), mode='patrol')
    lock(run)
    me.occlude_name, me.medal = True, False
    out = run.steps(40)                               # 4 秒
    usable = [o for o in out if o.position == 'estimated']
    assert usable and len(usable) <= 20               # patrol_estimate_max_s = 2
    assert any(o.reason == 'estimate_expired' for o in out)
    assert out[-1].identity == 'lost' and out[-1].position == 'unusable'   # identity_hold_patrol_s = 3
    # 定点模式没有这两个时限
    run2 = Run(tmp_path/'s', Scene(actors=[Actor(ME, occlude_name=True, medal=False)]), mode='stationary')
    run2.scene.actors[0] = Actor(ME)
    lock(run2)
    run2.scene.actors[0].occlude_name = True
    run2.scene.actors[0].medal = False
    assert all(o.position == 'estimated' and o.identity == 'locked' for o in run2.steps(40))


def test_world_jump_is_unusable(tmp_path):
    me = Actor(ME)
    run = Run(tmp_path, Scene(actors=[me]))
    lock(run)
    me.occlude_name, me.medal = True, False
    assert run.step().position == 'estimated'
    jumped = run.step(world=(ME[0]+80, ME[1]))
    assert jumped.position == 'unusable' and jumped.reason == 'world_jump'


def test_session_and_map_changes_reset(tmp_path):
    run = Run(tmp_path, Scene(actors=[Actor(ME)]))
    lock(run)
    t = run.t+.1
    o = run.tracker.update(run.scene.render(), run.scene.pose(t, ME), TrackingContext('stationary', 2, (1, 0., 8.)), t, 50)
    assert o.identity == 'acquiring' and o.position == 'unusable'
    lock(run)
    run.tracker.reset('map_changed')
    o = run.step()
    assert o.identity in ('unknown', 'acquiring') and o.diag.get('note') == 'map_changed'


def test_pause_freezes_and_resume_gate(tmp_path):
    me = Actor(ME)
    scene = Scene(actors=[me])
    run = Run(tmp_path, scene)
    locked = lock(run)
    run.mode = 'paused'
    paused = run.steps(30, dt=1.)                     # 暂停 30 秒（测谎）
    assert all(o.position == 'unusable' and o.reason == 'paused' and o.identity == 'locked' for o in paused)
    run.mode = 'stationary'
    # 恢复后背景参考作废；名牌被挡、只剩一致的小地图：弱证据只在读数相同时才算
    me.occlude_name = True
    first = run.step()
    assert first.identity == 'locked' and first.position == 'unusable'
    # 暂停时长不计入保持时限：last_seen 被平移
    assert first.last_seen_ts == pytest.approx(locked.last_seen_ts+30., abs=1.1)
    me.occlude_name = False
    back = run.step()
    assert back.position == 'visual' and back.evidence == 'strong'
    # 恢复超时：一直看不到 → 丢失
    run.mode = 'paused'
    run.step()
    run.mode = 'stationary'
    me.occlude_name, me.medal = True, False
    out = run.steps(60)
    assert out[-1].identity == 'lost'


def test_shape_change_resets(tmp_path):
    scene = Scene(actors=[Actor(ME)])
    run = Run(tmp_path, scene)
    lock(run)
    scene.width = 600
    o = run.step()
    assert o.identity in ('unknown', 'acquiring') and o.diag.get('note') == 'shape_changed'


def test_learning_gates(tmp_path):
    me = Actor(ME, body=True)
    scene = Scene(actors=[me])
    run = Run(tmp_path, scene, body=True, learn_interval_s=.1)
    out = run.steps(8)
    assert any(o.diag.get('learn') in ('learned', 'refreshed') for o in out)
    # 弱证据帧不学
    me.occlude_name = True
    weak = run.steps(3)
    assert all(o.evidence == 'weak' and o.diag.get('learn') is None for o in weak)
    me.occlude_name = False
    # 附近有他人点位（即使不可信）不学
    scene.dots = (dot((ME[0]+50, ME[1]), confirmed=False),)
    near_other = run.steps(3)
    assert all(o.diag.get('learn') == 'others_nearby' for o in near_other)
    scene.dots = ()
    # 脱困中不学
    run.mode = 'recovering'
    assert all(o.diag.get('learn') == 'mode' for o in run.steps(3))


def test_templates_missing(tmp_path):
    from src.player.tracker import SelfTracker
    tracker = SelfTracker(tmp_path, params(), 1.)
    o = tracker.update(np.zeros((100, 100, 3), np.uint8), None, ctx(), 1., 1)
    assert not tracker.ready and o.reason == 'templates_missing' and o.position == 'unusable'


def test_tracking_frame_performance_smoke(tmp_path):
    me = Actor((1400., 900.), body=True)
    scene = Scene(width=1366, height=768, origin=(700., 400.), actors=[me])
    run = Run(tmp_path, scene, body=True, mode='stationary')
    lock(run)
    frames = [scene.render() for _ in range(3)]
    elapsed = []
    for k in range(20):
        run.t += .1
        started = time.perf_counter()
        run.tracker.update(frames[k % 3], scene.pose(run.t, me.world), ctx(), run.t, 100+k)
        elapsed.append((time.perf_counter()-started)*1000)
    # 只防明显退化：平均不超过性能目标（30 ms）的 3 倍
    assert sum(elapsed)/len(elapsed) <= 90


def test_idle_context_uses_stationary_limits(tmp_path):
    """没有运行会话时（只看画面、不控制）按定点规则：遮挡估计不因巡逻时限丢失身份。"""
    me = Actor(ME)
    run = Run(tmp_path, Scene(actors=[me]), mode='idle')
    lock(run)
    me.occlude_name, me.medal = True, False
    out = run.steps(60)                       # 6 秒，超过巡逻的 2 s / 3 s 时限
    assert all(o.identity == 'locked' and o.position == 'estimated' for o in out)


def test_anchor_taken_while_walking_does_not_freeze_the_kalman_lag(tmp_path):
    """实测 200010111：移动中建立的锚点把 Kalman 滞后固化成 12~16 px 偏差。镜头模型改用原始读数。"""
    me = Actor(ME)
    run = Run(tmp_path, Scene(actors=[me]))
    lock(run)
    run.step(lag=14.)                       # 走动中看见名字：Kalman x 落后原始读数 14
    me.occlude_name, me.medal = True, False
    o = run.step()                          # 停下，Kalman 收敛
    assert o.position == 'estimated' and abs(o.feet_screen[0]-run.truth()[0]) <= 1


def test_airborne_visual_does_not_rebuild_the_anchor(tmp_path):
    """空中/绳上脚底 y 是黄点加固定偏移；在那里建立的锚点会让落地后的估计偏几个像素。"""
    me = Actor(ME)
    run = Run(tmp_path, Scene(actors=[me]))
    lock(run)
    jumped = (ME[0], ME[1]-30.)
    run.scene.actors[0] = Actor(jumped)
    seen = run.step(world=(ME[0], ME[1]-24.), airborne=True)    # 空中：读数 y 比画面差 6
    assert seen.position == 'visual' and seen.diag.get('anchor') == 'skipped_airborne'
    assert seen.error_screen[0] > 0
    run.scene.actors[0] = Actor(ME, occlude_name=True, medal=False)
    landed = run.step()
    assert landed.position == 'estimated' and abs(landed.feet_screen[1]-run.truth()[1]) <= 1


def test_airborne_lock_without_anchor_gives_no_estimate_until_grounded(tmp_path):
    me = Actor(ME)
    run = Run(tmp_path, Scene(actors=[me]))
    out = [run.step(airborne=True) for _ in range(4)]
    assert out[-1].identity == 'locked' and out[-1].position == 'visual'
    assert out[-1].error_screen == (3., 3.)
    me.occlude_name, me.medal = True, False
    assert run.step(airborne=True).position == 'unusable'
