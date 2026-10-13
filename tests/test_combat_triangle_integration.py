"""三锚点通过已有动态执行器接入；离线驱动不控制游戏。"""
import json
from email.message import Message
from io import BytesIO
from types import SimpleNamespace

import pytest

from src.combat.loop import CombatLoop
from src.bridge.server import make_handler
from tests.test_combat import perception
from tests.test_combat_integration import TestCore
from tests.test_combat_triangle import config, scene


def test_start_strategy_is_explicit_and_unknown_strategy_is_rejected(tmp_path):
    c=TestCore(tmp_path);l=CombatLoop(c,c.map_doc,hp_reader=lambda:(1344,1344))
    with pytest.raises(ValueError,match='strategy'):l.start_session(True,strategy='four_anchor')
    assert not l.running and not l._owns_control


def test_three_anchor_cannot_start_without_user_approval(tmp_path):
    c=TestCore(tmp_path);l=CombatLoop(c,c.map_doc,hp_reader=lambda:(1344,1344))
    with pytest.raises(ValueError,match='approved'):l.start_session(False,strategy='three_anchor')
    assert not l.running


def test_bridge_passes_explicit_strategy_after_existing_gate():
    calls=[]
    core=SimpleNamespace(allowed=True,start_combat=lambda **kw:calls.append(kw) or {'ok':True})
    h=object.__new__(make_handler(core,'test-token'));h.path='/combat/start'
    body=json.dumps({'approved':True,'strategy':'three_anchor'}).encode()
    h.headers=Message();h.headers['X-Token']='test-token';h.headers['Content-Length']=str(len(body))
    h.rfile=BytesIO(body);responses=[];h._json=lambda code,data:responses.append((code,data))
    h._dispatch('POST')
    assert calls==[{'approved':True,'strategy':'three_anchor'}] and responses[0][0]==200


def test_triangle_departure_budget_is_checked_without_old_debt_or_local_clear(tmp_path):
    from tests.test_combat_dynamic import scene as old_scene,arrived,frame
    l,c=old_scene(tmp_path)
    try:
        t=l._session_started;site=arrived(l,c,t)
        l.strategy='three_anchor'
        l.scheduler.status=lambda:{}
        decisions=[]
        l.scheduler.select_next=lambda *args:decisions.append(args) or SimpleNamespace(site_id=site.id,reason='main_ring')
        l.memory.observe=lambda *args:None
        l.memory.site_clear=lambda *args:False
        frame(c,t+9.,pid=site.platform_id,x=site.anchor_x)
        l.tick(t+9.)
        assert len(decisions)==1
    finally:l.stop_session()


def test_triangle_execution_window_limits_chase_and_disables_observation_wandering(tmp_path):
    from tests.test_combat_dynamic import scene as old_scene,arrived,frame
    from src.combat.models import CombatAction
    l,c=old_scene(tmp_path)
    try:
        l.cfg['three_anchor']=config()['three_anchor'];l.strategy='three_anchor'
        l.scheduler.status=lambda:{}
        t=l._session_started;site=arrived(l,c,t)
        from dataclasses import replace
        l.sites[site.id]=replace(site,window=(20.,980.))
        assert l.status()['site_window'][1]<=site.anchor_x+120.
        action=l._site_action(CombatAction('walk',site.platform_id,site.anchor_x+400),c.snapshot)
        assert abs(action.x-site.anchor_x)<=120.
        l.memory.site_states[site.id].visible_fraction=0.
        assert l._site_observation_action(site,c.snapshot) is None
    finally:l.stop_session()


def test_real_triangle_session_constructs_scheduler_and_preserves_45_birth_status(tmp_path):
    from tests.test_combat_sites import real_map
    from src.combat.triangle import ThreeAnchorScheduler
    doc,g,cfg=real_map()
    c=TestCore(tmp_path);c.cfg=cfg;c.map_doc=doc;c.motion.graph=g
    c.cfg['patrol']['mode']='dynamic'
    l=CombatLoop(c,doc,hp_reader=lambda:(1344,1344))
    try:
        status=l.start_session(True,strategy='three_anchor')
        assert isinstance(l.scheduler,ThreeAnchorScheduler)
        assert status['strategy']=='three_anchor' and status['planned_spawn_count']==45
        assert len(status['three_anchor']['anchor_ids'])==3
        assert status['three_anchor']['static_coverage_fraction']>=.75
        assert status['spawn_cleared_count']==0 and len(status['debt'])==45
        assert not c.driver.downs
        with pytest.raises(Exception,match='strategy'):l.start_session(True,strategy='dynamic')
    finally:l.stop_session()


@pytest.mark.parametrize('before,after',[('main_ring','supplement'),('supplement','main_ring')])
def test_same_site_phase_switch_starts_new_arrival_confirmation(tmp_path,before,after):
    from tests.test_combat_dynamic import scene as old_scene,arrived,frame
    l,c=old_scene(tmp_path)
    try:
        t=l._session_started;site=arrived(l,c,t)
        l.strategy='three_anchor';l.sched_reason=before;l.scheduler.status=lambda:{}
        l.memory.observe=lambda *args:None;l.memory.site_clear=lambda *args:False
        l.scheduler.select_next=lambda *args:SimpleNamespace(site_id=site.id,reason=after)
        selected=[];original=l._select_site
        def record(*args):selected.append(args);return original(*args)
        l._select_site=record
        frame(c,t+1.,pid=site.platform_id,x=site.anchor_x);l.tick(t+1.)
        assert len(selected)==1 and selected[0][0]==site.id
        assert selected[0][3]==after
        assert l.memory.spawn_states[0].clear_count==0
    finally:l.stop_session()


def test_route_preparation_time_is_not_live_session_time(tmp_path,monkeypatch):
    import src.combat.loop as module
    from tests.test_combat_sites import real_map
    doc,g,cfg=real_map();c=TestCore(tmp_path);c.cfg=cfg;c.motion.graph=g
    clock=[100.];monkeypatch.setattr(module.time,'perf_counter',lambda:clock[0])
    original=module.build_triangle_route
    def prepare(*args):
        route=original(*args);clock[0]+=10.;return route
    monkeypatch.setattr(module,'build_triangle_route',prepare)
    l=CombatLoop(c,doc,hp_reader=lambda:(1344,1344))
    try:
        l.start_session(True,strategy='three_anchor')
        assert l._session_started==110. and l._last_valid==110.
        assert all(st.last_cleared==110. for st in l.memory.spawn_states.values())
    finally:l.stop_session()


def test_same_phase_same_anchor_retry_reconfirms_arrival_and_can_recover(tmp_path):
    from tests.test_combat_dynamic import scene as old_scene,frame
    l,c=old_scene(tmp_path)
    try:
        s,m,costs,p=scene();t=l._session_started
        for st in m.spawn_states.values():st.last_cleared=t
        m.observe=lambda *args:None;m.site_clear=lambda *args:False
        from collections import deque
        m.events=deque();costs.save=lambda:None
        l.strategy='three_anchor';l.scheduler=s;l.memory=m;l.costs=costs
        l.sites=list(s.sites.values());l._dynamic_status=lambda:{}
        s.select_next(m,costs,p,None,t)
        l._select_site(0,p,t,'main_ring');frame(c,t,pid=1,x=100.)
        l._dynamic_arrived(t)
        s.cooldown_until={1:t+30.,2:t+30.}
        selected=[];original=l._select_site
        def record(*args):selected.append(args);return original(*args)
        l._select_site=record
        frame(c,t+8.,pid=1,x=100.);l.tick(t+8.)
        assert len(selected)==1 and selected[0][0]==0
        assert s._arrived==0
        frame(c,t+31.,pid=1,x=100.);l.tick(t+31.)
        assert selected[-1][0]==1
    finally:l.stop_session()
