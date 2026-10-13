"""实机R1超时留绳回放；只用内存驱动，不作实机恢复证明。"""
from types import SimpleNamespace

from src.topology.model import LadderRope, Edge
from tests.test_combat_dynamic import scene, frame, finish


def rope_scene(tmp_path):
    loop,core=scene(tmp_path)
    loop.strategy='three_anchor';loop.scheduler.status=lambda:{}
    loop.memory.observe=lambda *args:None  # 本组无空区证据，只检查离绳不会直接清债。
    t=loop._session_started
    graph=core.motion.graph
    graph.ropes.append(LadderRope(9,500.,100.,200.,False,True))
    graph.edges.append(Edge(999,2,1,'climb_up','up',(450.,550.),(490.,510.),2.,9))
    frame(core,t,pid=1,x=500.)
    core.snapshot['pose'].update(platform=None,rope=9,feet_y=150.,grounded=False)
    loop._get_pose=lambda:SimpleNamespace(ok=True,platform_id=None,rope_id=9,x=500.,feet_y=150.,t=t)
    return loop,core,t


def test_rope_without_platform_uses_bounded_m3_exit_without_fake_visit(tmp_path):
    l,c,t=rope_scene(tmp_path)
    try:
        l.tick(t)
        action,owner,_=l.dispatched[-1]
        assert owner=='rope_recovery' and action.kind=='navigate' and action.platform_id==1
        assert abs(action.x-500.)>=l.cfg['motion']['rope_clear_px']
        assert 0<action.timeout_s<=l.cfg['combat']['stuck_timeout_s']
        assert not l.patrol.visited and not l.scheduler._arrived
        assert all(s.clear_count==0 for s in l.memory.spawn_states.values())
        l.tick(t+.2)
        assert len(l.dispatched)==1
    finally:l.stop_session()


def test_failed_rope_exit_stops_instead_of_unbounded_retry(tmp_path):
    l,c,t=rope_scene(tmp_path)
    try:
        l.tick(t)
        finish(l,{'ok':False,'reason':'climb_failed'})
        l.tick(t+.1)
        assert not l.running and l.stop_reason=='rope_recovery_failed'
        assert len(l.dispatched)==1 and not c.driver.active
        assert all(s.clear_count==0 for s in l.memory.spawn_states.values())
    finally:l.stop_session()


def test_rope_without_known_upper_exit_stops_without_input(tmp_path):
    l,c,t=rope_scene(tmp_path)
    try:
        c.motion.graph.edges=[]
        l.tick(t)
        assert not l.running and l.stop_reason=='rope_recovery_unavailable'
        assert not l.dispatched
    finally:l.stop_session()


def test_unconfirmed_m3_rope_pose_cannot_start_exit(tmp_path):
    l,c,t=rope_scene(tmp_path)
    try:
        l._get_pose=lambda:SimpleNamespace(ok=True,platform_id=None,rope_id=8,x=500.,feet_y=150.,t=t)
        l.tick(t)
        assert not l.running and l.stop_reason=='rope_recovery_pose_unconfirmed'
        assert not l.dispatched
    finally:l.stop_session()


def test_rope_exit_timeout_cancels_and_does_not_start_another_action(tmp_path):
    l,c,t=rope_scene(tmp_path)
    try:
        l.tick(t)
        frame(c,t+31,pid=1,x=500.)
        c.snapshot['pose'].update(platform=None,rope=9,feet_y=150.,grounded=False)
        l.tick(t+31)
        assert l._cancel_reason=='action_timeout' and len(l.dispatched)==1
    finally:l.stop_session()


def test_successful_exit_resumes_planning_without_marking_anchor_arrived(tmp_path,monkeypatch):
    l,c,t=rope_scene(tmp_path)
    try:
        l.scheduler.select_next=lambda *args:SimpleNamespace(site_id=l.sites[0].id,reason='main_ring')
        l.tick(t);finish(l,{'ok':True,'reason':''})
        import src.combat.loop as module
        clock=[t+.2];monkeypatch.setattr(module.time,'perf_counter',lambda:clock[0])
        frame(c,t+.2,pid=1,x=460.)
        l._get_pose=lambda:SimpleNamespace(ok=True,platform_id=1,rope_id=None,x=460.,raw_y=100.,feet_y=100.,t=clock[0])
        l.tick(t+.2)
        assert l.running and l.travel.site_id==l.sites[0].id and len(l.dispatched)==1
        clock[0]=t+.6;frame(c,t+.6,pid=1,x=460.);l.tick(t+.6)
        assert l.running and len(l.dispatched)==2
        assert l.dispatched[-1][1]=='travel'
        assert not l.patrol.visited and l.scheduler._arrived is None
        assert all(s.clear_count==0 for s in l.memory.spawn_states.values())
    finally:l.stop_session()


def test_success_result_without_actual_exit_cannot_repeat_recovery(tmp_path):
    l,c,t=rope_scene(tmp_path)
    try:
        l.tick(t);finish(l,{'ok':True,'reason':''});l.tick(t+.1)
        assert not l.running and l.stop_reason=='rope_recovery_unconfirmed'
        assert len(l.dispatched)==1
    finally:l.stop_session()


def test_stale_m3_pose_cannot_start_rope_recovery(tmp_path):
    l,c,t=rope_scene(tmp_path)
    try:
        l._get_pose=lambda:SimpleNamespace(ok=True,platform_id=None,rope_id=9,x=500.,feet_y=150.,t=t-1.)
        l.tick(t)
        assert not l.running and l.stop_reason=='rope_recovery_pose_unconfirmed'
        assert not l.dispatched
    finally:l.stop_session()
