"""真实定位进展与巡逻接入回放；不会执行游戏输入。"""
from types import SimpleNamespace
import pytest

from src.combat.loop import CombatLoop
from tests.test_combat import graph, perception
from tests.test_combat_integration import TestCore


def moving_loop(tmp_path,monkeypatch):
    c=TestCore(tmp_path)
    pose=SimpleNamespace(ok=True,t=10.,x=100.,feet_y=100.,raw_y=80.,platform_id=1,rope_id=None)
    c.motion.get_pose=lambda:pose
    monkeypatch.setattr('src.combat.loop.time.perf_counter',lambda:pose.t)
    l=CombatLoop(c,c.map_doc,hp_reader=lambda:(1344,1344));l.start_session(True)
    l.worker=SimpleNamespace(is_alive=lambda:True)
    l._owner='patrol';l._action_kind='navigate';l._action_platform=2;l._action_x=500.
    l._action_started=10.;l._action_timeout=1000.
    c.snapshot=perception([],ts=10.);l.tick(10.)
    return l,c,pose


def test_fresh_net_movement_prevents_false_thirty_second_stuck_stop(tmp_path,monkeypatch):
    l,c,p=moving_loop(tmp_path,monkeypatch)
    try:
        p.t=41.;p.x=200.;c.snapshot=perception([],x=200.,ts=41.)
        l.tick(41.)
        assert l.running and l._progress==41.
        assert not c.driver.downs
    finally:
        l.worker=None;l.stop_session()


def test_new_action_does_not_inherit_idle_time_but_still_times_out(tmp_path, monkeypatch):
    l, c, p = moving_loop(tmp_path, monkeypatch)
    try:
        # Model a newly dispatched action after a long stationary wait.
        l._action_started = 70.
        p.t = 70.8
        c.snapshot = perception([], ts=p.t)
        l.tick(p.t)
        assert l.running
        assert l._stuck_elapsed(p.t) == pytest.approx(.8)
        # A real stationary action still reaches the unchanged thirty-second limit.
        p.t = 100.1
        c.snapshot = perception([], ts=p.t)
        l.tick(p.t)
        assert not l.running and l.stop_reason == 'possible_stuck'
        event = next(e for e in l.events if e['kind'] == 'possible_stuck')
        assert event['no_progress_s'] == pytest.approx(30.1)
        assert event['action_started'] == 70.
    finally:
        l.worker = None
        l.stop_session()


@pytest.mark.parametrize('case',('stationary','stale','jitter','moving_away'))
def test_no_net_progress_still_stops_at_thirty_seconds(tmp_path,monkeypatch,case):
    l,c,p=moving_loop(tmp_path,monkeypatch)
    try:
        p.t=41. if case!='stale' else 10.
        p.x={'stationary':100.,'stale':300.,'jitter':108.,'moving_away':50.}[case]
        c.snapshot=perception([],x=p.x,ts=41.)
        l.tick(41.)
        assert not l.running and l.stop_reason=='possible_stuck'
    finally:
        l.worker=None;l.stop_session()


def test_duplicate_and_oscillating_pose_do_not_repeatedly_refresh_progress(tmp_path,monkeypatch):
    l,c,p=moving_loop(tmp_path,monkeypatch)
    try:
        p.t=11.;p.x=200.;l._note_motion_progress(11.)
        assert l._progress==11.
        p.x=300.;l._note_motion_progress(11.2)
        assert l._progress==11.  # 同一帧不累计
        p.t=12.;p.x=100.;l._note_motion_progress(12.)
        p.t=13.;p.x=200.;l._note_motion_progress(13.)
        assert l._progress==11.  # 离开再回到旧最好位置不算新进展
    finally:
        l.worker=None;l.stop_session()


def test_entry_on_non_spawn_platform_uses_nearest_reachable_birth_region():
    from src.combat.patrol import PatrolPoint,choose_entry_index
    from src.topology.model import Edge
    from src.common.config import load_config
    g=graph();g.edges.append(Edge(3,3,2,'down_jump','down',(800,900),(800,900),1))
    route=[PatrolPoint(1,100,2,(100,)),PatrolPoint(1,900,2,(900,)),PatrolPoint(2,200,1,(200,))]
    assert choose_entry_index(route,g,load_config(),{'platform':3,'x':900})==2
