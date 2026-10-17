"""全出生区静态巡逻回放，不向游戏发送按键。"""
import threading
from types import SimpleNamespace

from src.common.config import load_config
from src.combat.patrol import build_route, PlatformPatrolFSM, PatrolState
from tests.test_combat import graph, perception, mob


def full_route(xs=(100, 900)):
    cfg=load_config()
    doc={'life':[dict(type='m',x=x,cy=100,fh=1) for x in xs]
                +[dict(type='m',x=200,cy=200,fh=2)]}
    return build_route(doc,graph(),cfg),cfg


def test_static_route_covers_each_spawn_and_retains_platform_density_order():
    route,cfg=full_route((100,150,400,900))
    assert [p.platform_id for p in route]==[1,1,1,2]
    assert [p.density for p in route]==[4,4,4,1]
    assert sorted(x for p in route if p.platform_id==1 for x in p.spawn_xs)==[100,150,400,900]
    assert all(abs(x-p.x)<=80 for p in route for x in p.spawn_xs)


def test_waypoint_configuration_invalidates_cached_route(tmp_path):
    cfg=load_config(); g=graph()
    doc={'life':[dict(type='m',x=x,cy=100,fh=1) for x in (100,200)]}
    cache=tmp_path/'route.json'
    assert len(build_route(doc,g,cfg,cache))==1
    cfg['patrol']['waypoint_span_px']=50
    assert len(build_route(doc,g,cfg,cache))==2


def test_starting_elsewhere_on_same_platform_does_not_count_point_visited():
    route,cfg=full_route(); p=PlatformPatrolFSM(route,cfg,graph())
    p.update(perception(x=500),0)
    assert p.state==PatrolState.MOVE_NEXT and not p.visited_points
    assert p.get_action().x==100


def test_initial_other_platform_mobs_do_not_prevent_entering_static_route():
    route,cfg=full_route(); p=PlatformPatrolFSM(route,cfg,graph())
    p.update(perception([mob(pid=2)],pid=2),0,can_advance=False)
    assert p.state==PatrolState.MOVE_NEXT and not p.visited_points


def test_fresh_mobs_and_busy_combat_cannot_extend_dwell_indefinitely():
    route,cfg=full_route(); p=PlatformPatrolFSM(route,cfg,graph())
    p.update(perception([mob()],x=100),0,can_advance=False)
    p.update(perception([mob()],x=100),19.99,can_advance=False)
    assert p.state==PatrolState.COMBAT
    p.update(perception([mob()],x=100),20,can_advance=False)
    assert p.state==PatrolState.MOVE_NEXT and p.index==1
    assert any(e.reason=='dwell_limit' for e in p.events)


def test_five_second_clear_moves_to_next_birth_region_on_same_platform():
    route,cfg=full_route(); p=PlatformPatrolFSM(route,cfg,graph())
    p.update(perception(x=100),0); p.update(perception(x=100),5)
    action=p.get_action()
    assert action.kind=='walk' and action.x==900
    assert p.visited_points=={0}


def test_failed_point_does_not_skip_other_points_on_same_platform():
    route,cfg=full_route(); p=PlatformPatrolFSM(route,cfg,graph())
    p.update(perception(x=500),0)
    for t in range(3):
        p.get_action(); p.complete_action({'ok':False},t)
    assert p.skipped_points=={0} and p.index==1
    assert 1 not in p.skipped


def test_navigation_success_records_point_and_spawn_coverage():
    route,cfg=full_route((100,150,900)); p=PlatformPatrolFSM(route,cfg,graph())
    p.update(perception(x=500),0); p.get_action()
    p.complete_action({'ok':True},1)
    assert p.visited_points=={0} and p.covered_spawn_count==2


def test_long_static_transition_is_split_without_extending_motion_timeout():
    cfg=load_config(); cfg['combat']['approach_timeout_s']=2
    doc={'life':[dict(type='m',x=x,cy=100,fh=1) for x in (100,900)]}
    route=build_route(doc,graph(),cfg)
    assert any(p.transit for p in route)
    assert sum(len(p.spawn_xs) for p in route)==2
    from src.topology.planner import find_path
    assert all(find_path(graph(),a.platform_id,a.x,b.platform_id,cfg['physics']['walk_speed'],goal_x=b.x).total_time<=2
               for a,b in zip(route,route[1:]+route[:1]))


def test_transit_arrival_advances_without_five_second_combat_dwell():
    cfg=load_config(); cfg['combat']['approach_timeout_s']=2
    route=build_route({'life':[dict(type='m',x=x,cy=100,fh=1) for x in (100,900)]},graph(),cfg)
    p=PlatformPatrolFSM(route,cfg,graph()); p.index=next(i for i,x in enumerate(route) if x.transit)
    p.complete_action({'ok':True},10)
    old=p.index; p.update(perception([mob()],x=p.current.x),10.2,can_advance=False)
    assert p.index!=old and p.state==PatrolState.MOVE_NEXT


def test_route_travel_is_not_repeatedly_interrupted_by_local_mobs(tmp_path):
    from src.combat.loop import CombatLoop
    from tests.test_combat_integration import TestCore
    c=TestCore(tmp_path); c.cfg['patrol']['full_spawn_route']=True
    c.map_doc={'life':[dict(type='m',x=x,cy=100,fh=1) for x in (100,900)]}
    entered,leave=threading.Event(),threading.Event()
    c.motion.walk_to_x=lambda *a,**k: entered.set() or leave.wait(1) or True
    l=CombatLoop(c,c.map_doc,hp_reader=lambda:(1344,1344)); l.start_session(True)
    try:
        l.patrol.update(perception(x=500),10); action=l.patrol.get_action()
        l._submit(action,'patrol',10); assert entered.wait(1)
        c.snapshot=perception([mob()],x=500,ts=10.2); l.tick(10.2)
        assert not l._action_cancel.is_set() and not c.driver.downs
    finally:
        l.stop_session(); leave.set()
        if l.worker: l.worker.join(1)
        l.tick(10.4)


def test_expired_dwell_leaves_combat_and_dispatches_next_point(tmp_path):
    from src.combat.loop import CombatLoop
    from src.combat.fsm import CombatState
    from tests.test_combat_integration import TestCore
    c=TestCore(tmp_path); c.cfg['patrol']['full_spawn_route']=True
    c.map_doc={'life':[dict(type='m',x=x,cy=100,fh=1) for x in (100,900)]}
    l=CombatLoop(c,c.map_doc,hp_reader=lambda:(1344,1344)); l.start_session(True)
    try:
        l.patrol.update(perception([mob()]),10)
        l.fsm.state=CombatState.ATTACK
        c.snapshot=perception([mob()],ts=30); l.tick(30)
        assert l.patrol.index==1 and l._owner=='patrol'
        l.worker.join(1)
        assert not c.driver.downs
    finally:
        l.stop_session()


def test_departure_waits_for_real_cast_cooldown(tmp_path):
    from src.combat.loop import CombatLoop
    from src.combat.fsm import CombatState
    from tests.test_combat_integration import TestCore
    c=TestCore(tmp_path); c.cfg['patrol']['full_spawn_route']=True
    c.cfg['combat']['attack_mode'] = 'tap'  # This test covers the optional tap-mode cooldown.
    c.map_doc={'life':[dict(type='m',x=x,cy=100,fh=1) for x in (100,900)]}
    l=CombatLoop(c,c.map_doc,hp_reader=lambda:(1344,1344)); l.start_session(True)
    try:
        l.patrol.update(perception([mob()]),10)
        l.caster.last_cast_time=l.fsm.last_cast_time=29.8
        l.fsm.state=CombatState.COOLDOWN
        c.snapshot=perception([mob()],ts=30); l.tick(30)
        assert l.patrol.state==PatrolState.MOVE_NEXT and l.worker is None
        c.snapshot['timestamp']=30.67; l.tick(30.67)
        assert l._owner=='patrol' and not c.driver.downs
        l.worker.join(1)
    finally:
        l.stop_session()


def test_patrol_departure_cancellation_is_not_a_target_failure(tmp_path):
    from src.combat.loop import CombatLoop
    from src.combat.fsm import CombatState
    from src.combat.models import CombatAction
    from tests.test_combat_integration import TestCore
    c=TestCore(tmp_path); l=CombatLoop(c,c.map_doc,hp_reader=lambda:(1344,1344)); l.start_session(True)
    try:
        l.fsm.update(c.snapshot,c.snapshot['timestamp'])
        l.fsm.in_flight=CombatAction('walk',1,900,1)
        l.fsm.state=CombatState.APPROACH
        l.worker=SimpleNamespace(is_alive=lambda:False)
        l._owner='combat'; l._cancel_reason='patrol_departure'
        l._result={'ok':False,'reason':'cancelled'}
        l._poll_worker(c.snapshot['timestamp']+.2)
        assert l.fsm.stats.failed_approaches==0 and not l.fsm.selector.failures
    finally:
        l.stop_session()
