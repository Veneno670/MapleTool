from types import SimpleNamespace as NS
from pathlib import Path
import time
import pytest
from PySide6.QtCore import QCoreApplication
from PySide6.QtTest import QTest
from src.ui.host import serve, existing_console
from src.ui.core_adapter import CoreBackend
from src.ui.workspace.window import WorkspaceWindow
from tests.ui.test_core_adapter import CoreDouble


def _wait_until(predicate, timeout_s=1.0):
    """轮询 Qt 事件循环直到条件成立，避免 PySide6 QTest.qWait 短时间占住 GIL 导致后台采样偶发超窗。"""
    deadline = time.monotonic() + timeout_s
    while not predicate() and time.monotonic() < deadline:
        QCoreApplication.processEvents()
        time.sleep(0.01)
    QCoreApplication.processEvents()


class LiveCore(CoreDouble):
    def __init__(self):
        super().__init__()
        self.state['allowed']=True
        self.state['window']['foreground']=False
        self.state['anticheat']['resume']={'pending':False,'in_s':None}
    def cancel_auto_resume(self): return {'cancelled':True}
    def cancel_start(self,rid): self.calls.append(('cancel',rid))
    def start_combat_request(self,rid,**kw):
        self.calls.append(('start',rid,kw)); self.combat['running']=True
        return dict(self.combat)
    def patrol_routes(self):return {'routes':[{'name':'有效路线','executable':True},{'name':'坏路线','executable':False,'error':'不可达'}]}
    def set_allowed(self,value):self.state['allowed']=value


def test_live_explicit_connection_controls_routes_and_close(app,paths,tmp_path):
    core=LiveCore(); backend=CoreBackend(core,commands_enabled=True,clock=lambda:100.1,focus=lambda *a,**k:False)
    w=WorkspaceWindow(paths,root=tmp_path,backend=backend,startup={})
    w.show(); QTest.qWait(150)
    live=w.live_binding
    assert not w.connected and w.preview.frame is None and not w.start_btn.isEnabled()
    assert len([c for c in core.calls if c[0]=='start'])==0
    w.connect_btn.click()
    _wait_until(lambda: w.connected and w.preview.frame is not None and w.preview.frame.frame_id == 7
                and w.routes.findData('有效路线') >= 0, timeout_s=3.0)
    assert w.connected and w.preview.frame.frame_id==7
    w.routes.setCurrentIndex(w.routes.findData('坏路线')); live.controls()
    assert not w.start_btn.isEnabled()
    w.routes.setCurrentIndex(w.routes.findData('有效路线')); live.controls()
    assert w.start_btn.isEnabled()  # UI foreground is not a start blocker.
    w.start_btn.click(); assert live.controller.state=='countdown'
    w.stop_btn.click(); assert live.controller.state=='idle'
    assert not any(c[0]=='start' for c in core.calls)
    QTest.qWait(150)
    w.start_btn.click(); live.controller.deadline=0
    live.tick()
    _wait_until(lambda: any(c[0]=='start' and c[2]['route']=='有效路线' for c in core.calls))
    assert any(c[0]=='start' and c[2]['route']=='有效路线' for c in core.calls)
    w.close(); backend.close()
    assert live.closed and any(c[0]=='emergency' for c in core.calls)


@pytest.mark.parametrize('fail', [False,True])
def test_host_owns_shutdown_and_reserves_port_before_core(tmp_path,fail):
    trace=[]
    class Bridge:
        def __init__(self,*a):trace.append('bind'); self.httpd=NS(server_close=lambda:trace.append('unbind'))
        def start(self):trace.append('bridge start')
        def stop(self):trace.append('bridge stop')
    class Core:
        def __init__(self,cfg):trace.append('core create')
        def start(self):trace.append('core start')
        def shutdown(self):trace.append('core shutdown')
    class Backend:
        def __init__(self,*a,**kw):pass
        def close(self):trace.append('backend close')
    class Window:
        def __init__(self,*a,**kw):
            if fail:raise RuntimeError('UI creation failed')
        def show(self):pass
        def close_live(self):trace.append('window stop')
    kwargs=dict(core_factory=Core,bridge_factory=Bridge,window_factory=Window,backend_factory=Backend,paths_factory=lambda p:p)
    if fail:
        with pytest.raises(RuntimeError):serve({'bridge':{'enabled':True,'host':'localhost','port':1}},tmp_path,NS(exec=lambda:0),tmp_path,**kwargs)
    else:assert serve({'bridge':{'enabled':True,'host':'localhost','port':1}},tmp_path,NS(exec=lambda:0),tmp_path,**kwargs)==0
    assert trace.index('bind')<trace.index('core create')<trace.index('core start')
    assert trace[-3:]==['backend close','bridge stop','core shutdown']


def test_single_instance_probe_does_not_contact_remote(tmp_path,monkeypatch):
    import json
    import src.ui.host as host
    path=tmp_path/'bridge.json'
    path.write_text(json.dumps({'url':'http://example.org','token':'test'}))
    monkeypatch.setattr(host,'call',lambda *a,**kw:pytest.fail('remote URL contacted'))
    assert not existing_console(path)
    path.write_text(json.dumps({'url':'http://127.0.0.1:47815','token':'test'}))
    monkeypatch.setattr(host,'call',lambda *a,**kw:(200,b'{}'))
    assert existing_console(path)


def test_live_stale_data_cannot_connect_or_start_even_with_inconsistent_ready_flag(app,paths,tmp_path):
    from dataclasses import replace
    core=LiveCore();backend=CoreBackend(core,commands_enabled=True,clock=lambda:100.1,focus=lambda *a,**k:False)
    w=WorkspaceWindow(paths,root=tmp_path,backend=backend,startup={})
    binding=w.live_binding;binding.poller.timer.stop();binding.poller.collect_timer.stop()
    binding.poller.updated.disconnect(binding.observe)
    snap=backend.snapshot()
    stale=replace(snap,perception=dict(snap.perception,stale=True))
    binding.connect();binding.observe(replace(stale,frame=replace(stale.frame,timestamp=80.)))
    assert not w.connected
    binding.observe(snap);assert w.connected
    binding.route_rows={'有效路线':{'name':'有效路线','executable':True}}; w.routes.addItem('有效路线','有效路线'); w.routes.setCurrentIndex(w.routes.count()-1)
    binding.observe(stale)
    assert not w.start_btn.isEnabled()
    binding.controller.request_start('sweep')
    assert binding.controller.state=='idle'
    w.close();backend.close()


def test_death_template_warning_allows_start_but_real_error_blocks(app, paths, tmp_path):
    core = LiveCore()
    core.perception.latest.data['warnings'] = ['4230102/die1_5.png: 锚点梯度能量不足']
    backend = CoreBackend(core, commands_enabled=True, clock=lambda: 100.1, focus=lambda *a, **k: False)
    window = WorkspaceWindow(paths, root=tmp_path, backend=backend, startup={})
    binding = window.live_binding
    binding.poller.timer.stop()
    binding.poller.collect_timer.stop()
    binding.timer.stop()
    try:
        window.connected = True
        binding.route_rows = {'有效路线': {'name': '有效路线', 'executable': True}}; window.routes.addItem('有效路线', '有效路线')
        window.routes.setCurrentIndex(window.routes.count() - 1)
        binding.observe(backend.snapshot())
        assert window.start_btn.isEnabled()
        assert binding.controller.latest.perception['warnings']
        core.perception.latest.data['error'] = '模板文件损坏'
        binding.observe(backend.snapshot())
        assert not window.start_btn.isEnabled()
        assert '模板文件损坏' in window.start_btn.toolTip()
        assert not any(call[0] == 'start' for call in core.calls)
    finally:
        window.close()
        backend.close()


def test_live_controller_close_does_not_wait_for_blocked_preparation(app):
    import threading,time
    from src.ui.controller import SessionController
    entered,release=threading.Event(),threading.Event()
    core=LiveCore();cancelled=[]
    def start(request_id,**kwargs):
        entered.set();release.wait(.8)
        return {'running':request_id not in cancelled}
    core.start_combat_request=start;core.cancel_start=cancelled.append
    backend=CoreBackend(core,commands_enabled=True,clock=lambda:100.1,focus=lambda *a,**kw:False)
    controller=SessionController(backend,clock=lambda:10.,live=True)
    controller.observe(backend.snapshot());controller.request_start('sweep');controller.deadline=9;controller.tick()
    assert entered.wait(1)
    started=time.monotonic()
    try:
        controller.close()
        assert time.monotonic()-started<.25
        assert controller.state=='closed'
    finally:release.set();backend.close()


def test_close_still_emergency_stops_when_cancel_interface_raises(app):
    from src.ui.controller import SessionController
    core=LiveCore();core.cancel_start=lambda rid:(_ for _ in ()).throw(RuntimeError('cancel failed'))
    backend=CoreBackend(core,commands_enabled=True)
    controller=SessionController(backend,live=True)
    controller.close()
    assert controller.state=='closed' and any(call[0]=='emergency' for call in core.calls)
    backend.close()


def test_daemon_background_tasks_do_not_block_interpreter_exit():
    import subprocess,sys
    result=subprocess.run([sys.executable,'-c',
        'import threading; from src.ui.background import DaemonExecutor; p=DaemonExecutor(); e=threading.Event(); entered=threading.Event(); '
        'p.submit(lambda: (entered.set(),e.wait())); entered.wait(1); p.shutdown(wait=False); print("closed")'],
        capture_output=True,text=True,timeout=3)
    assert result.returncode==0 and 'closed' in result.stdout


def test_corrupt_record_source_is_preserved_and_visible_in_tool(app,paths,tmp_path):
    file=paths.logs_dir/'lie-detector-records.json';file.parent.mkdir(parents=True,exist_ok=True)
    file.write_text('broken',encoding='utf-8')
    backend=CoreBackend(LiveCore(),commands_enabled=True,clock=lambda:100.1)
    window=WorkspaceWindow(paths,root=tmp_path,backend=backend,startup={})
    window.nav.setCurrentRow(4);window.tools.open_btn.click()
    assert '读取失败' in window.tools.message.text()
    assert file.read_text()=='broken'
    window.close();backend.close()


def test_repeated_sampling_failure_stops_once_until_fresh_snapshot(app,paths,tmp_path,caplog):
    core=LiveCore(); backend=CoreBackend(core,commands_enabled=True,clock=lambda:100.1)
    w=WorkspaceWindow(paths,root=tmp_path,backend=backend,startup={})
    binding=w.live_binding
    binding.poller.timer.stop(); binding.poller.collect_timer.stop()
    snapshot=backend.snapshot()
    try:
        binding.controller.observe(snapshot)
        core.calls.clear()
        for _ in range(10):
            binding.failed('上次核心采样尚未退出，暂停后续采样')
        assert len([c for c in core.calls if c[0]=='emergency']) == 1
        assert not w.connected and core.state['allowed'] is False
        assert '上次核心采样尚未退出' in w.connection_message.text()
        assert '上次核心采样尚未退出' in caplog.text
        binding.observe(snapshot)
        binding.failed('new failure')
        assert len([c for c in core.calls if c[0]=='emergency']) == 2
    finally:
        w.close(); backend.close()


def test_disconnect_stops_patrol_revokes_control_and_allows_reconnect(app,paths,tmp_path):
    core=LiveCore(); backend=CoreBackend(core,commands_enabled=True,clock=lambda:100.1,focus=lambda *a,**k:False)
    w=WorkspaceWindow(paths,root=tmp_path,backend=backend,startup={})
    w.show(); QTest.qWait(150)
    assert not w.disconnect_btn.isEnabled()
    w.connect_btn.click()
    _wait_until(lambda: w.connected and w.disconnect_btn.isEnabled())
    assert w.connected and w.disconnect_btn.isEnabled()
    core.state['allowed']=True
    w.disconnect_btn.click()
    assert not w.connected and w.preview.frame is None
    assert core.state['allowed'] is False
    assert w.connect_btn.isEnabled() and not w.disconnect_btn.isEnabled() and not w.start_btn.isEnabled()
    w.connect_btn.click()
    _wait_until(lambda: w.connected)
    assert w.connected
    w.close(); backend.close()


@pytest.mark.parametrize('remote', [False, True])
def test_window_loss_disconnects_single_pc_but_waits_in_dual_pc_mode(app,paths,tmp_path,monkeypatch,remote):
    """双机：切显示器输入时采集卡会断几秒，界面不断开（核心按失焦暂停巡逻）；超过宽限仍未恢复才断开。"""
    from dataclasses import replace
    import src.ui.workspace.live as live_mod
    core=LiveCore();backend=CoreBackend(core,commands_enabled=True,clock=lambda:100.1,focus=lambda *a,**k:False)
    w=WorkspaceWindow(paths,root=tmp_path,backend=backend,startup={})
    binding=w.live_binding;binding.poller.timer.stop();binding.poller.collect_timer.stop()
    binding.poller.updated.disconnect(binding.observe)
    snap=backend.snapshot()
    if remote:
        snap=replace(snap,system=dict(snap.system,capture={'backend':'card','fps':30.,'remote':{'located':True,'error':''}}))
    binding.connect();binding.observe(snap);assert w.connected
    clock=[1000.]
    monkeypatch.setattr(live_mod.time,'monotonic',lambda:clock[0])
    lost=replace(snap,system=dict(snap.system,window=None))
    if remote:
        lost=replace(lost,system=dict(lost.system,capture={'backend':'card','fps':0.,
                                                         'remote':{'located':False,'error':'采集卡没有新画面'}}))
    binding.observe(lost)
    assert w.connected is remote
    if remote:
        clock[0]+=5;binding.observe(snap)
        assert w.connected and w.connection_message.text()=='已连接游戏窗口'
        binding.observe(lost);clock[0]+=31;binding.observe(lost)
        assert not w.connected
    w.close();backend.close()


def test_duplicate_host_never_migrates_or_starts_logging(app, tmp_path, monkeypatch):
    from PySide6.QtCore import QLockFile
    from src.ui import host
    calls = []
    monkeypatch.setattr('src.ui.launcher.admin', lambda: True)
    monkeypatch.setattr('src.common.os_env.enable_dpi_awareness', lambda: None)
    monkeypatch.setattr('src.common.config.load_config', lambda: {'runtime': {'dir': str(tmp_path)}})
    monkeypatch.setattr('src.ui.character_profiles.CharacterProfiles.migrate_legacy',
                        lambda self: calls.append('migration'))
    monkeypatch.setattr('src.common.logging_setup.setup_logging',
                        lambda *a, **k: calls.append('logging'))
    monkeypatch.setattr('PySide6.QtWidgets.QMessageBox.critical', lambda *args: calls.append('error'))
    monkeypatch.setattr(host, 'serve', lambda *a, **kw: pytest.fail('duplicate started'))
    lock = QLockFile(str(tmp_path / 'mapletool-host.lock'))
    assert lock.tryLock(0)
    try:
        assert host.main([]) == 1
        assert calls == ['error']
        assert lock.isLocked()
    finally:
        lock.unlock()
