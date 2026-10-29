"""意外挂绳的处理：旧的离绳恢复（一次失败即停）已整体删除。

线索 ``unexpected_rope`` 由统一脱困在 P3 接手；本文件断言新的契约：挂绳期间不停止会话，
也不自行派发离绳动作，更不伪造路线到达。
"""
from types import SimpleNamespace

from src.topology.model import LadderRope, Edge
from tests.combat.test_combat_dynamic import scene, frame, finish


def rope_scene(tmp_path):
    loop,core=scene(tmp_path)
    loop.strategy='three_anchor';loop.scheduler.status=lambda:{}
    loop.memory.observe=lambda *args:None  # 合成画面没有可打证据，只验证挂绳处理本身
    t=loop._session_started
    graph=core.motion.graph
    graph.ropes.append(LadderRope(9,500.,100.,200.,False,True))
    graph.edges.append(Edge(999,2,1,'climb_up','up',(450.,550.),(490.,510.),2.,9))
    frame(core,t,pid=1,x=500.)
    core.snapshot['pose'].update(platform=None,rope=9,feet_y=150.,grounded=False)
    loop._get_pose=lambda:SimpleNamespace(ok=True,platform_id=None,rope_id=9,x=500.,feet_y=150.,t=t)
    return loop,core,t


def test_unexpected_rope_does_not_stop_or_dispatch_rope_recovery(tmp_path):
    l,c,t=rope_scene(tmp_path)
    try:
        l.tick(t)
        assert l.running and not l.stop_reason
        assert not any(owner=='rope_recovery' for _,owner in l.dispatched)
        assert not l.patrol.visited and not l.scheduler._arrived
        assert all(s.clear_count==0 for s in l.memory.spawn_states.values())
    finally:l.stop_session()


def test_rope_without_known_upper_exit_does_not_stop_without_input(tmp_path):
    l,c,t=rope_scene(tmp_path)
    try:
        c.motion.graph.edges=[]
        l.tick(t)
        assert l.running and not l.stop_reason
        assert not c.driver.active
        assert not any(owner=='rope_recovery' for _,owner in l.dispatched)
    finally:l.stop_session()


def test_unconfirmed_m3_rope_pose_does_not_stop(tmp_path):
    l,c,t=rope_scene(tmp_path)
    try:
        l._get_pose=lambda:SimpleNamespace(ok=True,platform_id=None,rope_id=8,x=500.,feet_y=150.,t=t)
        l.tick(t)
        assert l.running and not l.stop_reason
        assert not any(owner=='rope_recovery' for _,owner in l.dispatched)
    finally:l.stop_session()


def test_rope_hang_never_dispatches_repeated_exit_actions(tmp_path):
    l,c,t=rope_scene(tmp_path)
    try:
        for k in range(4):
            frame(c,t+k,pid=1,x=500.)
            c.snapshot['pose'].update(platform=None,rope=9,feet_y=150.,grounded=False)
            l.worker=None
            l.tick(t+k)
        assert l.running and not l.stop_reason
        assert not any(owner=='rope_recovery' for _,owner in l.dispatched)
    finally:l.stop_session()


def test_leaving_the_rope_resumes_planning_without_fake_arrival(tmp_path):
    l,c,t=rope_scene(tmp_path)
    try:
        l.tick(t)
        arrived_before=list(l.patrol.visited)
        # 挂绳结束、重新站回平台：路线规划照常继续，不把离绳当成到达
        frame(c,t+1.,pid=1,x=500.)
        l.tick(t+1.)
        assert l.running
        assert list(l.patrol.visited)==arrived_before
        assert not any(e.get('kind')=='sweep_waypoint' and e.get('source')=='rope_exit' for e in l.events)
    finally:l.stop_session()
