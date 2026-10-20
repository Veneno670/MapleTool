"""06A §12 #3 建立身份、#5 他人经过、#6 挑战者、#7 歧义、#13 矛盾——用合成画面跑真实 SelfTracker。"""

import math

import pytest

from src.player.tracker import SelfTracker
from tests._player_synth import Actor, Scene, ctx, dot, params, template_dir

ME = (1200., 700.)


class Run:
    def __init__(self, tmp_path, scene, mode='stationary', body=False, **cfg):
        self.tracker = SelfTracker(template_dir(tmp_path, body=body), params(**cfg), 1.)
        self.scene, self.mode, self.t, self.i = scene, mode, 0., 0

    def step(self, dt=.1, world=None, **pose):
        self.t += dt
        self.i += 1
        world = world or self.scene.actors[0].world
        return self.tracker.update(self.scene.render(), self.scene.pose(self.t, world, **pose),
                                   ctx(self.mode), self.t, self.i)

    def steps(self, n, dt=.1, **pose):
        return [self.step(dt, **pose) for _ in range(n)]

    def truth_of(self, world):
        return world[0]-self.scene.origin[0], world[1]-self.scene.origin[1]

    def truth(self, actor=0):
        a = self.scene.actors[actor]
        return a.world[0]-self.scene.origin[0], a.world[1]-self.scene.origin[1]


def near(obs, point, tol):
    return obs.feet_screen is not None and math.dist(obs.feet_screen, point) <= tol


def test_single_strong_frame_does_not_lock_but_consistent_hits_do(tmp_path):
    run = Run(tmp_path, Scene(actors=[Actor(ME)]))
    first = run.step()
    assert first.identity == 'acquiring' and first.position == 'unusable' and not first.seen
    second = run.step()
    assert second.identity == 'acquiring'
    third = run.step()
    assert third.identity == 'locked' and third.position == 'visual' and third.evidence == 'strong'
    assert near(third, run.truth(), 1.5)


def test_two_strong_names_in_one_frame_do_not_advance(tmp_path):
    scene = Scene(actors=[Actor(ME), Actor((ME[0]+150, ME[1]))])
    run = Run(tmp_path, scene)
    out = run.steps(5)
    assert all(o.identity in ('unknown', 'acquiring') for o in out)
    assert out[-1].reason == 'acquire_multiple_strong'


def test_inconsistent_hits_restart_acquisition(tmp_path):
    scene = Scene(actors=[Actor(ME)])
    run = Run(tmp_path, scene)
    run.step()
    run.step()
    # 名牌在画面上跳了 80 像素，而世界坐标没动：不是同一个人
    scene.actors[0] = Actor((ME[0]+80, ME[1]))
    o = run.tracker.update(scene.render(), scene.pose(run.t+.1, ME), ctx(), run.t+.1, 99)
    assert o.identity == 'acquiring'
    assert len(run.tracker.identity.hits) == 1


def test_only_minimap_never_creates_a_position(tmp_path):
    run = Run(tmp_path, Scene(actors=[Actor(ME, occlude_name=True)]))
    out = run.steps(30)
    assert all(o.identity == 'unknown' and o.position == 'unusable' for o in out)
    assert out[-1].reason == 'no_strong_evidence'


def lock(run, n=4):
    out = run.steps(n)
    assert out[-1].identity == 'locked'
    return out[-1]


@pytest.mark.parametrize('mine_visible', [False, True])
def test_other_player_passing_by_takes_neither_identity_nor_position(tmp_path, mine_visible):
    me = Actor(ME, body=True)
    other = Actor((ME[0]+140, ME[1]), tag='other', body=True)
    scene = Scene(actors=[me, other])
    run = Run(tmp_path, scene, body=True)
    lock(run)
    # 自己的名牌被挡住（只剩勋章+身体，或者什么都不剩）；别人名牌清晰、外观相同，从身边走过
    me.occlude_name = True
    if not mine_visible:
        me.medal, me.body = False, False
    for k in range(28):
        other.world = (ME[0]+140-k*10, ME[1])
        o = run.step()
        assert o.identity in ('locked', 'ambiguous')
        assert 'identity_switched' not in o.reason
        if o.position != 'unusable':
            assert near(o, run.truth(), max(o.error_screen)+1), (k, o.feet_screen, o.reason)
    # 别人走远以后：位置仍在自己身上
    other.world = (ME[0]-200, ME[1])
    final = run.steps(3)[-1]
    assert final.position != 'unusable' and near(final, run.truth(), max(final.error_screen))


def test_challenger_needs_hits_then_quiet_before_switching(tmp_path):
    me = Actor(ME)
    scene = Scene(actors=[me])
    run = Run(tmp_path, scene, mode='patrol', challenger_scan_s=.1, identity_hold_patrol_s=10.,
              patrol_estimate_max_s=10.)
    lock(run)
    # 自己的名牌从原处消失、在 220 px 外出现，而小地图世界坐标没变：
    # 镜头估计仍指向原处，新位置只能作为挑战者
    moved = (ME[0]+220, ME[1])
    scene.actors[0] = Actor(moved)
    out = [run.step(world=ME) for _ in range(16)]
    reasons = [o.reason for o in out]
    assert reasons[0] == 'challenger_rejected_hits'
    assert 'challenger_rejected_quiet' in reasons
    switched = [i for i, r in enumerate(reasons) if r == 'identity_switched']
    assert len(switched) == 1
    # 安静期（challenger_quiet_s = 1 s）之前不切换
    assert (switched[0]+1)*.1 >= 1.
    assert near(out[-1], run.truth_of(moved), 2) and out[-1].evidence == 'strong'


def test_challenger_with_inconsistent_motion_is_rejected(tmp_path):
    me = Actor(ME)
    scene = Scene(actors=[me])
    run = Run(tmp_path, scene, mode='patrol', challenger_scan_s=.1, identity_hold_patrol_s=10.,
              patrol_estimate_max_s=10.)
    lock(run)
    scene.actors[0] = Actor((ME[0]+220, ME[1]))
    out = []
    for k in range(16):
        # 小地图显示自己在走，而挑战者在画面上原地不动：不是自己
        out.append(run.step(world=(ME[0]+k*4, ME[1])))
    assert all(o.reason != 'identity_switched' for o in out)
    assert 'challenger_rejected_motion' in [o.reason for o in out]


def test_challenger_inside_trusted_other_region_is_rejected(tmp_path):
    me = Actor(ME)
    scene = Scene(actors=[me])
    run = Run(tmp_path, scene, mode='stationary', challenger_scan_s=.1)
    lock(run)
    # 自己被挡住；200 px 外一个“同名”强证据恰好在一个可信红点位置上
    me.occlude_name, me.medal = True, False
    impostor = (ME[0]+200, ME[1])
    scene.actors.append(Actor(impostor))
    scene.dots = (dot(impostor),)
    out = run.steps(20)
    assert all(o.reason != 'identity_switched' for o in out)
    assert any(o.reason == 'challenger_rejected_other_region' for o in out)
    assert out[-1].position == 'estimated' and near(out[-1], run.truth(), max(out[-1].error_screen))


def test_overlapping_other_region_makes_identity_ambiguous_but_keeps_position(tmp_path):
    me = Actor(ME, body=True)
    scene = Scene(actors=[me])
    run = Run(tmp_path, scene, body=True)
    lock(run)
    me.occlude_name = True                 # 只剩勋章+身体（弱簇）
    scene.dots = (dot((ME[0]+6, ME[1])),)  # 他人点位与自己重叠
    out = run.steps(5)
    assert all(o.identity == 'ambiguous' for o in out[1:])
    assert all(o.evidence == 'none' for o in out[1:])          # 歧义期间不接受弱簇
    assert all(o.position == 'estimated' for o in out[1:])     # 位置仍由镜头模型给出
    assert all(o.diag.get('learn') is None for o in out)       # 也不学习
    scene.dots = ()
    later = run.steps(8)
    assert later[-1].identity == 'locked'
    assert later[-1].evidence == 'weak'


def test_two_separated_weak_clusters_are_ambiguous(tmp_path):
    me = Actor(ME, body=True, occlude_name=True)
    twin = Actor((ME[0]+18, ME[1]), tag='none', body=True)
    scene = Scene(actors=[Actor(ME, body=True)])
    run = Run(tmp_path, scene, body=True)
    lock(run)
    scene.actors = [me, twin]
    out = run.steps(3)
    assert out[-1].identity == 'ambiguous' and out[-1].reason == 'ambiguous_clusters'
    assert out[-1].position == 'estimated'


def test_other_region_separate_from_me_rejects_the_candidate(tmp_path):
    me = Actor(ME, body=True)
    other = Actor((ME[0]+70, ME[1]), tag='none', body=True)
    scene = Scene(actors=[me])
    run = Run(tmp_path, scene, body=True, gate_min_px=90)
    lock(run)
    me.occlude_name, me.medal, me.body = True, False, False
    scene.actors.append(other)
    scene.dots = (dot(other.world),)
    out = run.steps(3)
    assert any(r['why'] == 'other_player' for o in out for r in o.diag.get('rejected', ()))
    assert all(o.evidence == 'none' and near(o, run.truth(), max(o.error_screen)) for o in out)


def test_persistent_visual_conflict_voids_the_estimate(tmp_path):
    me = Actor(ME, body=True)
    scene = Scene(actors=[me])
    run = Run(tmp_path, scene, body=True)
    lock(run)
    # 自己完全被挡；门控内、但离估计 20 px（超出 误差+一致余量）的位置持续出现像自己的弱簇
    me.occlude_name, me.medal, me.body = True, False, False
    scene.actors.append(Actor((ME[0]+20, ME[1]), tag='none', body=True))
    out = run.steps(4)
    assert out[0].position == 'estimated'
    assert out[-1].position == 'unusable' and out[-1].reason == 'visual_conflict'
    assert out[-1].identity == 'locked'
    # 自己重新露出整牌：重新锚定
    me.occlude_name, me.medal, me.body = False, True, True
    scene.actors.pop()
    back = run.steps(2)
    assert back[-1].position == 'visual' and back[-1].evidence == 'strong'
