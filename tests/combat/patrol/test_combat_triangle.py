"""三锚点路线与有界补巡；纯回放不能作实机清空证据。"""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from src.common.config import load_config
from src.combat.sites import WorkSite
from tests.combat.test_combat_sites import real_map


def config():
    cfg = load_config()
    cfg['three_anchor'] = dict(min_coverage=0.75, anchor_dwell_s=8.,
                              supplement_dwell_s=8., max_supplement_s=45.,
                              max_supplement_stops=2, probe_retry_s=60.,
                              main_legs_between_supplements=3, leash_px=120.)
    return cfg


def scene():
    from src.combat.patrol.triangle import TriangleRoute, RouteLeg, ThreeAnchorScheduler
    sites = [WorkSite(i, i+1, 100., (20., 400.), frozenset({i})) for i in range(5)]
    legs = tuple(RouteLeg(a, b, frozenset({a, b}), 10., 1)
                 for a, b in [(0, 1), (1, 2), (2, 0)])
    route = TriangleRoute((0, 1, 2), frozenset({0, 1, 2}), 30., legs, 4)
    states = {i: SimpleNamespace(last_cleared=0., clear_count=0) for i in range(5)}
    memory = SimpleNamespace(spawn_states=states,
                             debt_age=lambda i,t: t-states[i].last_cleared,
                             site_clear=lambda sid,t: True)
    costs = SimpleNamespace(predict_leg=lambda pid,x,gpid,gx: abs(gpid-pid)*2.)
    sched = ThreeAnchorScheduler(sites, config(), route)
    return sched, memory, costs, {'platform': 1, 'x': 100.}


def select(sched, memory, costs, pose, current=None, now=0.):
    return sched.select_next(memory, costs, pose, current, now)


def test_three_anchor_starts_at_nearest_entry_and_keeps_fixed_order():
    s,m,c,p = scene()
    assert select(s,m,c,p).site_id == 0
    s.on_arrived(0,0.)
    assert select(s,m,c,p,0,1.).site_id == 1
    s.on_arrived(1,2.)
    assert select(s,m,c,p,1,3.).site_id == 2
    s.on_arrived(2,4.)
    assert select(s,m,c,p,2,5.).site_id == 0
    assert s.route.anchor_ids == (0,1,2)


def test_initial_supplement_gate_does_not_fake_a_completed_main_cycle():
    s,m,c,p=scene()
    assert select(s,m,c,p,None,120.).reason=='supplement'
    event=next(e for e in s.events if e['kind']=='supplement_batch_start')
    assert s.main_legs==0 and event['main_legs_done']==0
    assert event['main_cycle_complete'] is False and event['initial_entry'] is True


def test_main_anchor_leaves_at_budget_even_when_visibility_never_confirms_empty():
    s,m,c,p = scene(); m.site_clear = lambda *a: False
    select(s,m,c,p); s.on_arrived(0,0.)
    assert select(s,m,c,p,0,7.999).site_id == 0
    assert select(s,m,c,p,0,8.).site_id == 1
    assert all(st.clear_count == 0 for st in m.spawn_states.values())


def test_target_not_replaced_mid_leg_by_new_debt():
    s,m,c,p = scene()
    assert select(s,m,c,p).site_id == 0
    assert select(s,m,c,p,None,140.).site_id == 0


def test_supplement_uses_uncovered_due_spawn_and_keeps_birth_debt():
    s,m,c,p = scene(); select(s,m,c,p); s.on_arrived(0,0.)
    for i in (0,1,2,4): m.spawn_states[i].last_cleared=120.
    d=select(s,m,c,p,0,120.)
    assert (d.site_id,d.reason)==(3,'supplement')
    assert s.owed == {3}
    assert m.spawn_states[3].last_cleared == 0.


def test_supplement_reserves_navigation_time_before_old_fixed_debt_threshold():
    s,m,c,p = scene(); select(s,m,c,p); s.on_arrived(0,0.)
    for i in (0,1,2,4): m.spawn_states[i].last_cleared=100.
    c.predict_leg=lambda pid,x,gpid,gx: 25. if gpid==4 else 2.
    assert select(s,m,c,p,0,100.).reason=='supplement'


def test_supplement_local_empty_finishes_attempt_without_clearing_birth():
    s,m,c,p=scene(); select(s,m,c,p); s.on_arrived(0,0.)
    for i in (0,1,2,4):m.spawn_states[i].last_cleared=120.
    select(s,m,c,p,0,120.); s.on_arrived(3,121.)
    d=select(s,m,c,p,3,122.)
    assert d.site_id in s.route.anchor_ids and d.reason=='main_ring'
    assert m.spawn_states[3].clear_count==0 and m.spawn_states[3].last_cleared==0.
    assert s.tour==[]


def test_supplement_unconfirmed_point_times_out_and_rejoins_main():
    s,m,c,p=scene(); select(s,m,c,p); s.on_arrived(0,0.)
    for i in (0,1,2,4):m.spawn_states[i].last_cleared=120.
    select(s,m,c,p,0,120.); s.on_arrived(3,121.)
    m.site_clear=lambda *a:False
    assert select(s,m,c,p,3,128.999).site_id==3
    assert select(s,m,c,p,3,129.).site_id in s.route.anchor_ids
    assert m.spawn_states[3].last_cleared==0.


def test_supplement_navigation_failure_returns_to_main_without_fake_clear():
    s,m,c,p=scene(); select(s,m,c,p); s.on_arrived(0,0.)
    for i in (0,1,2,4):m.spawn_states[i].last_cleared=120.
    select(s,m,c,p,0,120.); s.on_nav_failure(3,121.)
    assert select(s,m,c,p,None,122.).site_id in s.route.anchor_ids
    assert s.failures[3]==1 and m.spawn_states[3].clear_count==0


def test_no_unbounded_supplement_chain_when_identity_never_resolves():
    s,m,c,p=scene(); select(s,m,c,p); s.on_arrived(0,0.)
    for i in (0,1,2):m.spawn_states[i].last_cleared=120.
    d=select(s,m,c,p,0,120.); assert d.reason=='supplement'
    for t in (121.,123.):
        s.on_arrived(d.site_id,t)
        d=select(s,m,c,p,d.site_id,t+1.)
    assert d.reason=='main_ring'
    s.on_arrived(d.site_id,125.)
    assert select(s,m,c,p,d.site_id,126.).reason=='main_ring'


def test_supplement_batches_do_not_starve_farther_unconfirmed_births():
    s,m,c,p=scene();d=select(s,m,c,p,None,120.)
    for step in range(60):
        now=121.+step*30.
        site=s.sites[d.site_id]
        p={'platform':site.platform_id,'x':site.anchor_x}
        s.on_arrived(d.site_id,now)
        d=select(s,m,c,p,d.site_id,now+1.)
    probed=set().union(*(set(e['spawn_ids']) for e in s.events if e['kind']=='supplement_probe'))
    assert probed==set(range(5))
    assert all(st.last_cleared==0. for st in m.spawn_states.values())


def test_incomplete_main_ring_does_not_disable_supplements_forever():
    s,m,c,p=scene();s.cooldown_until={1:4000.,2:4000.}
    d=select(s,m,c,p,None,120.)
    for step in range(30):
        now=121.+step*30.;site=s.sites[d.site_id]
        p={'platform':site.platform_id,'x':site.anchor_x}
        s.on_arrived(d.site_id,now);d=select(s,m,c,p,d.site_id,now+1.)
    probed=set().union(*(set(e['spawn_ids']) for e in s.events if e['kind']=='supplement_probe'))
    assert 4 in probed
    assert s.main_legs<3 and m.spawn_states[4].last_cleared==0.


def test_slow_return_to_healthy_ring_requires_real_main_progress():
    s,m,c,p=scene();d=select(s,m,c,p,None,120.)
    for t in (120.,122.):
        s.on_arrived(d.site_id,t)
        d=select(s,m,c,p,d.site_id,t+1.)
    assert d.reason=='main_ring' and s.main_legs==0
    s.on_arrived(d.site_id,200.)
    d=select(s,m,c,p,d.site_id,201.)
    assert (d.reason,d.site_id)==('main_ring',1)
    s.on_arrived(1,300.)
    assert select(s,m,c,p,1,301.).reason=='main_ring'


def test_clear_main_region_does_not_schedule_supplement_for_fresh_debt():
    s,m,c,p=scene(); select(s,m,c,p); s.on_arrived(0,0.)
    for st in m.spawn_states.values():st.last_cleared=120.
    assert select(s,m,c,p,0,120.).reason=='main_ring'


def test_main_anchor_failure_skips_in_fixed_direction():
    s,m,c,p=scene(); select(s,m,c,p); s.on_nav_failure(0,1.)
    assert select(s,m,c,p,None,2.).site_id==1
    assert s.route.anchor_ids==(0,1,2)


def test_cooldown_is_intentional_wait_and_not_unreachable_stop():
    s,m,c,p=scene()
    s.cooldown_until={i:200. for i in s.sites}
    assert select(s,m,c,p,None,100.).reason=='camp'
    assert s.unreachable_since is None


def test_static_coverage_fraction_uses_all_births_not_rounded_required_count():
    s,m,c,p=scene();select(s,m,c,p)
    assert s.status()['static_coverage_fraction']==3/5


def test_unreachable_fresh_birth_does_not_become_immediately_overdue():
    s,m,c,p=scene()
    c.predict_leg=lambda pid,x,gpid,gx:None if gpid in (4,5) else 2.
    select(s,m,c,p,None,0.)
    assert not s.owed


def test_expired_batch_returns_at_safe_arrival_without_extra_dwell():
    s,m,c,p=scene();select(s,m,c,p);s.on_arrived(0,0.)
    for i in (0,1,2,4):m.spawn_states[i].last_cleared=120.
    select(s,m,c,p,0,120.);s.on_arrived(3,170.)
    m.site_clear=lambda *args:False
    assert select(s,m,c,p,3,170.).reason=='main_ring'


def test_no_new_probe_if_outbound_service_and_return_exceed_batch_budget():
    s,m,c,p=scene();select(s,m,c,p);s.on_arrived(0,0.)
    for i in (0,1,2,4):m.spawn_states[i].last_cleared=120.
    c.predict_leg=lambda *args:100.
    assert select(s,m,c,p,0,120.).reason=='main_ring'


def test_real_map_route_has_exactly_three_anchors_and_seventyfive_percent_static_coverage():
    from src.combat.patrol.triangle import build_triangle_route
    from src.combat.sites import load_spawns,build_sites
    from src.combat.costs import CostModel
    doc,g,cfg=real_map(); cfg['three_anchor']=config()['three_anchor']
    spawns=load_spawns(doc,g,cfg); sites=build_sites(spawns,g,cfg)
    route=build_triangle_route(spawns,sites,g,cfg,CostModel(g,cfg))
    assert len(route.anchor_ids)==len(set(route.anchor_ids))==3
    assert route.required_count==34 and len(route.covered)>=34
    assert set().union(*(leg.covered for leg in route.legs))==set(route.covered)
    assert route.predicted_move_s>0
    assert [(leg.source,leg.target) for leg in route.legs]==list(zip(route.anchor_ids,route.anchor_ids[1:]+route.anchor_ids[:1]))


def test_route_rejects_insufficient_candidates_without_adding_fourth_anchor():
    from src.combat.patrol.triangle import build_triangle_route
    from src.combat.sites import load_spawns,build_sites
    from src.combat.costs import CostModel
    doc,g,cfg=real_map();cfg['three_anchor']=config()['three_anchor']
    spawns=load_spawns(doc,g,cfg);sites=build_sites(spawns,g,cfg)
    with pytest.raises(ValueError,match='三'):
        build_triangle_route(spawns,sites[:2],g,cfg,CostModel(g,cfg))


def test_supplement_service_windows_match_actual_chase_radius_and_cover_all_births():
    from src.combat.patrol.triangle import build_service_sites
    from src.combat.sites import load_spawns,build_sites
    doc,g,cfg=real_map();cfg['three_anchor']=config()['three_anchor']
    spawns=load_spawns(doc,g,cfg);base=build_sites(spawns,g,cfg)
    service=build_service_sites(spawns,base,g,cfg)
    assert [s.anchor_x for s in service[:len(base)]]==[s.anchor_x for s in base]
    assert set().union(*(s.hittable for s in service))==set(range(45))
    assert all(s.anchor_x-120.<=s.window[0]<=s.window[1]<=s.anchor_x+120. for s in service)


def test_every_service_hittable_has_a_safe_ground_cast_position():
    from src.combat.patrol.triangle import build_service_sites
    from src.combat.sites import load_spawns,build_sites,_positions,_safe_anchor
    from src.combat.targeting import coverage_at
    doc,g,cfg=real_map();spawns=load_spawns(doc,g,cfg);base=build_sites(spawns,g,cfg)
    service=build_service_sites(spawns,base,g,cfg)
    for site in service:
        p=g.platforms[site.platform_id]
        xs=[x for x in _positions(*site.window,cfg['sites']['sample_step_px'])
            if (safe:=_safe_anchor(x,p,g,cfg)) is not None and abs(safe-x)<1e-6]
        for i in site.hittable:
            s=spawns[i];box={'world_bbox':[s.x-31.,s.cy-51.4,62.,51.4]}
            assert any(coverage_at([box],x,p.surface_y_at(x),cfg['skills']['thunderbolt'],
                                  cfg['combat']['attack_range_margin_px']) for x in xs),(site.id,i)


@pytest.mark.parametrize('value',[0.,1.01,float('nan')])
def test_invalid_coverage_rejected(value):
    from src.combat.patrol.triangle import build_triangle_route
    cfg=config();cfg['three_anchor']['min_coverage']=value
    with pytest.raises(ValueError):build_triangle_route([],[],None,cfg,None)
