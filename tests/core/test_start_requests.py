import threading
from concurrent.futures import ThreadPoolExecutor
import pytest
from tests.combat.test_combat_integration import sweep_loop
from src.core import ConsoleCore


def test_cancel_before_preparation(tmp_path):
    combat, core = sweep_loop(tmp_path)
    core.combat = combat
    ConsoleCore.cancel_start(core, 1)
    combat._prepare_sweep = lambda: pytest.fail('cancelled request prepared a route')
    assert ConsoleCore.start_combat_request(core, 1, strategy='sweep')['stop_reason'] == 'start_cancelled'
    assert not core.driver.downs


@pytest.mark.parametrize('stop', ['cancel', 'stop', 'emergency', 'newer'])
def test_cancel_during_preparation_cannot_commit(tmp_path, stop):
    combat, core = sweep_loop(tmp_path)
    entered, release = threading.Event(), threading.Event()
    real_prepare = combat._prepare_sweep
    def prepare():
        if entered.is_set():
            return real_prepare()   # 较新的请求 2 正常准备路线
        entered.set()
        assert release.wait(3)
        return object()
    combat._prepare_sweep = prepare
    with ThreadPoolExecutor() as pool:
        future = pool.submit(combat.start_session, True, 'sweep', request_id=1)
        assert entered.wait(3)
        if stop == 'cancel': combat.cancel_start(1)
        elif stop == 'newer':
            assert combat.start_session(True, strategy='sweep', request_id=2)['running']
            combat.cancel_start(1)  # Late cancellation must not stop request 2.
            assert combat.running
        else: combat.stop_session(emergency=stop == 'emergency')
        release.set()
        assert future.result(3)['stop_reason'] == 'start_cancelled'
    assert not core.driver.downs
    assert combat.running == (stop == 'newer')
    combat.stop_session()


def test_foreground_and_anticheat_still_gate_start(tmp_path):
    from types import SimpleNamespace
    combat, core = sweep_loop(tmp_path)
    core.foreground = False
    with pytest.raises(RuntimeError): combat.start_session(True, strategy='sweep', request_id=1)
    core.foreground = True
    core.lie_detector = SimpleNamespace(is_active=lambda: True)
    with pytest.raises(RuntimeError, match='测谎'): combat.start_session(True, strategy='sweep', request_id=2)
    assert not core.driver.downs


def test_cancel_resume_is_fast_while_route_is_preparing(tmp_path):
    import time
    from types import SimpleNamespace
    combat,core=sweep_loop(tmp_path);core.combat=combat
    core._resume_lock=threading.RLock();core._resume_at=0.;core._resume_deadline=time.perf_counter()+30
    core._resume_pending=True;core._resume_strategy='sweep';core._resume_route=None;core._paused_by_detector=False
    core.lie_detector=SimpleNamespace(is_active=lambda:False)
    core._cancel_lie_detector_resume=ConsoleCore._cancel_lie_detector_resume.__get__(core)
    entered,release=threading.Event(),threading.Event()
    def prepare():
        entered.set();assert release.wait(3);return object()
    combat._prepare_sweep=prepare
    thread=threading.Thread(target=lambda:ConsoleCore._anticheat_tick(core));thread.start()
    try:
        assert entered.wait(2)
        with ThreadPoolExecutor() as pool:
            cancelled=pool.submit(ConsoleCore.cancel_auto_resume,core)
            try:assert cancelled.result(.2)['cancelled']
            finally:release.set()
        thread.join(2)
        assert not combat.running and not core.driver.downs
    finally:release.set();thread.join(3)
