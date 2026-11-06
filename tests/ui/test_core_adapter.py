"""Synthetic public-core contract doubles. Never construct ConsoleCore or devices."""
from types import SimpleNamespace as NS
import copy
import subprocess
import sys
import threading
import time

import numpy as np
import pytest

from src.ui.core_adapter import CoreBackend


class PerceptionSample:
    def __init__(self):
        self.observation = NS(packet=NS(frame_id=7,timestamp=100.,image=np.zeros((8,12,3),np.uint8)))
        self.data = {"frame_id":7,"timestamp":100.,"stale":False,"pose":{"ok":True,"x":2.,"feet_y":3.},
                     "mobs":[{"fresh":True}],"attack":{"box_screen":[1,2,3,4]},"error":""}
        self.overlays = 0

    def brief(self, now):
        return self.data

    def overlay(self, now):
        self.overlays += 1
        return np.full((8,12,3),7,np.uint8)


class CoreDouble:
    def __init__(self):
        self.calls = []
        self.sinks = []
        self.perception = NS(latest=PerceptionSample())
        self.capture = NS(get_frame=lambda: self.perception.latest.observation.packet)
        self.state = {"allowed":False,"admin":True,"window":{"foreground":True,"client_size_ok":True},
                      "pose":{"ok":True,"x":999.,"feet_y":999.},"anticheat":{"state":"IDLE","arena_roi":(1,2,3,4)}}
        self.combat = {"running":False,"action_running":False,"hp":None,"events":[]}
        self.motion = NS(graph=NS(map_id="103010000",platforms={1:NS(id=1,segments=[NS(x1=0,y1=0,x2=10,y2=0)])},
                                 ropes=[NS(x=5,y1=0,y2=10)],edges=[NS(source=1,target=1)]))
        self.map_error = ""

    def status(self):
        return self.state

    def combat_status(self):
        return self.combat

    def perception_status(self):
        # Newer than latest: only diagnostic rates may be copied across.
        return {"frame_id":99,"timestamp":101.,"fps":12.,"tracking_fps":24.,"error":""}

    def add_sink(self, sink):
        self.sinks.append(sink)

    def set_allowed(self, value):
        self.calls.append(("allow",value))

    def start_combat(self, approved=False,strategy=None):
        self.calls.append(("unsafe_start",approved,strategy))
        return {"running":True}

    def stop_combat(self):
        self.calls.append(("stop",))
        return {"running":False}

    def emergency_stop(self, reason):
        self.calls.append(("emergency",reason))

    def _cancel_lie_detector_resume(self):
        self.calls.append(("private_cancel",))

    def shutdown(self):
        self.calls.append(("shutdown",))


def adapter(core=None, **kwargs):
    return CoreBackend(core or CoreDouble(),clock=lambda:100.1,wall_clock=lambda:123456.,**kwargs)


def test_snapshot_same_frame_pose_pixels_topology_and_mutation_isolation():
    core = CoreDouble()
    backend = adapter(core)
    before = copy.deepcopy(core.state)
    snap = backend.snapshot()
    assert snap.frame.frame_id == snap.frame.overlay_frame_id == snap.perception['frame_id'] == 7
    assert snap.system['pose']['x'] == 2
    assert snap.system['navigation_ready']
    assert snap.perception['fps'] == 12
    assert snap.system['map_id'] == '103010000'
    assert snap.system['anticheat']['arena_roi'] == [1,2,3,4]
    assert snap.combat['hp'] is None
    core.perception.latest.observation.packet.image[:] = 99
    core.motion.graph.platforms[1].segments[0].x1 = -8
    assert not snap.frame.image.any() and (snap.frame.overlay == 7).all()
    assert not snap.frame.image.flags.writeable
    assert snap.topology['platforms'][0]['segments'][0][0] == 0
    assert core.state == before and not core.calls
    backend.close()


def test_stale_data_drops_overlay_targets_and_readiness():
    core = CoreDouble()
    core.perception.latest.data['stale'] = True
    backend = adapter(core)
    snap = backend.snapshot()
    assert snap.frame.overlay is None and core.perception.latest.overlays == 0
    assert not snap.system['navigation_ready']
    assert snap.perception['mobs'] == [] and snap.perception['attack']['box_screen'] is None
    backend.close()


def test_no_perception_uses_raw_frame_without_fake_readiness():
    core = CoreDouble()
    packet = core.perception.latest.observation.packet
    core.perception.latest = None
    core.capture.get_frame = lambda: packet
    core.motion = None
    core.map_error = "地图加载失败"
    backend = adapter(core)
    snap = backend.snapshot()
    assert snap.frame.overlay is None and snap.perception['stale']
    assert not snap.system['navigation_ready'] and snap.topology == {}
    core.capture.get_frame = lambda: None
    assert backend.snapshot().frame is None
    backend.close()


def test_reject_mismatched_frame_and_malformed_state():
    core = CoreDouble()
    backend = adapter(core)
    core.perception.latest.data['frame_id'] = 8
    with pytest.raises(ValueError,match="同一帧"):
        backend.snapshot()
    core.perception.latest.data['frame_id'] = 7
    core.state['allowed'] = "true"
    with pytest.raises(ValueError,match="布尔"):
        backend.snapshot()
    backend.close()


def test_events_are_bounded_copied_and_stop_after_close():
    core = CoreDouble()
    backend = adapter(core,event_capacity=2)
    event = {"type":"lie_detector_resume","ts":"12:00:00.001","ok":False,"error":"未就绪","nested":{"x":1}}
    for _ in range(4):
        core.sinks[0](event)
    event['nested']['x'] = 2
    assert backend.dropped_events == 2
    events = backend.drain_events(50)
    assert len(events) == 2 and events[0].payload['nested']['x'] == 1
    assert events[0].timestamp == 123456. and events[0].payload['ts'] == '12:00:00.001'
    assert '恢复失败' in events[0].payload['message']
    backend.close()
    core.sinks[0](event)
    assert not backend.drain_events(5) and not core.calls


def test_timeout_has_one_outstanding_read_and_close_is_bounded():
    core = CoreDouble()
    entered,release,exited = threading.Event(),threading.Event(),threading.Event()
    calls = []
    def blocked():
        calls.append(1)
        entered.set()
        release.wait(2)
        exited.set()
        return core.state
    core.status = blocked
    backend = adapter(core,timeout_s=.02)
    try:
        with pytest.raises(TimeoutError):
            backend.snapshot()
        assert entered.is_set()
        for _ in range(10):
            with pytest.raises(TimeoutError,match="上次"):
                backend.snapshot()
        assert len(calls) == 1
        start = time.monotonic()
        backend.close()
        assert time.monotonic()-start < .2
        with pytest.raises(RuntimeError,match="关闭"):
            backend.snapshot()
    finally:
        release.set()
        assert exited.wait(1)


def test_default_read_only_never_dispatches_writes():
    core = CoreDouble()
    backend = adapter(core)
    for operation in [lambda:backend.set_allowed(True),lambda:backend.start_combat('sweep',1),
                      backend.stop_combat,lambda:backend.emergency_stop('test'),backend.cancel_auto_resume]:
        with pytest.raises(PermissionError):
            operation()
    backend.cancel_start(1)
    backend.close()
    assert not core.calls


def test_opt_in_commands_map_public_methods_but_legacy_start_stays_blocked():
    core = CoreDouble()
    backend = adapter(core,commands_enabled=True)
    backend.set_allowed(True)
    assert backend.stop_combat() == {'running':False}
    backend.emergency_stop('人工停止')
    assert core.calls == [('allow',True),('stop',),('emergency','人工停止')]
    for route in (None,'M7离线草稿'):
        with pytest.raises(NotImplementedError,match="可撤销"):
            backend.start_combat('sweep',1,route)
    with pytest.raises(NotImplementedError):
        backend.cancel_auto_resume()
    with pytest.raises(NotImplementedError):
        backend.save_patrol_route({})
    with pytest.raises(NotImplementedError):
        backend.list_patrol_routes()
    assert backend.capabilities()['start_combat'] == 'unavailable'
    assert not backend.readiness()['ui_ready']
    backend.close()
    assert len(core.calls) == 3


def test_optional_resume_only_uses_public_data_and_public_method():
    core = CoreDouble()
    backend = adapter(core,commands_enabled=True)
    assert backend.capabilities()['resume_status'] == 'unavailable'
    assert 'resume' not in backend.snapshot().system['anticheat']
    core.state['anticheat']['resume'] = {'pending':True,'in_s':2.,'strategy':'sweep'}
    core.cancel_auto_resume = lambda: {'cancelled':True}
    assert backend.snapshot().system['anticheat']['resume']['in_s'] == 2
    assert backend.capabilities()['resume_status'] == 'available'
    assert backend.capabilities()['cancel_auto_resume'] == 'available'
    assert backend.cancel_auto_resume() == {'cancelled':True}
    backend.close()
    assert not core.calls


def test_import_never_loads_production():
    result = subprocess.run([sys.executable,'-c',
        "import src.ui.core_adapter,sys; assert not any(n.startswith('src.') and n != 'src.ui' and not n.startswith('src.ui.') for n in sys.modules)"],capture_output=True,text=True)
    assert result.returncode == 0,result.stderr


def test_cancel_sample_discards_late_result_then_recovers():
    core = CoreDouble()
    entered,release = threading.Event(),threading.Event()
    original = core.status
    def blocked():
        entered.set()
        assert release.wait(2)
        return original()
    core.status = blocked
    backend = adapter(core,timeout_s=1)
    errors = []
    def sample():
        try:
            backend.snapshot()
        except Exception as exc:
            errors.append(exc)
    thread = threading.Thread(target=sample)
    thread.start()
    try:
        assert entered.wait(1)
        backend.cancel_sample()
        release.set()
        thread.join(1)
        assert not thread.is_alive()
        assert len(errors) == 1 and "迟到" in str(errors[0])
        core.status = original
        assert backend.snapshot().frame.frame_id == 7
    finally:
        release.set()
        thread.join(2)
        backend.close()


def test_overlay_failure_keeps_same_raw_frame_and_records_diagnostic():
    core = CoreDouble()
    def fail(_):
        raise RuntimeError("标注失败")
    core.perception.latest.overlay = fail
    backend = adapter(core)
    try:
        snapshot = backend.snapshot()
        assert snapshot.frame.frame_id == snapshot.perception['frame_id'] == 7
        assert snapshot.frame.overlay is None
        assert snapshot.perception['overlay_error'] == '标注失败'
        assert snapshot.system['pose']['x'] == 2
    finally:
        backend.close()


def test_live_start_forwarding_cancel_and_route_copy():
    core = CoreDouble()
    core.start_combat_request = lambda rid, **kw: core.calls.append(('start',rid,kw)) or {'running':True}
    core.cancel_start = lambda rid: core.calls.append(('cancel',rid))
    core.cancel_auto_resume = lambda: {'cancelled':True}
    routes=[{'name':'工地平台巡逻','executable':True}]
    core.patrol_routes = lambda: {'routes':routes}
    core.state['anticheat']['resume']={'pending':False,'in_s':None}
    backend=adapter(core,commands_enabled=True,focus=lambda *a,**k:False)
    backend.cancel_start(1)
    assert not backend.start_combat('sweep',1)['running']
    assert backend.start_combat('sweep',2,'工地平台巡逻')['running']
    assert core.calls == [('cancel',1),('start',2,{'strategy':'sweep','route':'工地平台巡逻'})]
    backend.list_patrol_routes()[0]['name']='changed'
    assert routes[0]['name']=='工地平台巡逻'
    backend.snapshot()
    assert backend.readiness()['ui_ready']
    backend.close()


def test_cancellation_during_foreground_switch_prevents_dispatch():
    core=CoreDouble()
    core.start_combat_request=lambda *a,**kw: pytest.fail('late start dispatched')
    core.cancel_start=lambda rid:None
    backend=adapter(core,commands_enabled=True,focus=lambda *a,**kw:backend.cancel_start(7))
    assert backend.start_combat('sweep',7)['stop_reason']=='start_cancelled'
    backend.close()


def test_live_logging_has_wall_time_module_level_and_detaches_on_close():
    import logging
    logger=logging.getLogger('test.src.ui.live.logs');original=logger.level;logger.setLevel(logging.INFO)
    backend=adapter(commands_enabled=True,capture_logs=True)
    try:
        logger.warning('真实日志 %s','测试')
        event=backend.drain_events(10)[0]
        assert event.kind==logger.name and event.payload['level']=='WARNING'
        assert event.payload['message']=='真实日志 测试' and event.timestamp==event.payload['wall_time']
        backend.close();logger.warning('关闭之后')
        assert backend.drain_events(10)==[]
    finally:backend.close();logger.setLevel(original)


def test_snapshot_can_skip_overlay_drawing():
    core = CoreDouble()
    backend = adapter(core)
    backend.snapshot_overlay = False
    try:
        snap = backend.snapshot()
        assert snap.frame.frame_id == 7 and snap.frame.overlay is None
        assert core.perception.latest.overlays == 0 and not snap.perception['stale']
    finally:
        backend.close()
