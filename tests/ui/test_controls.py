import threading
import time
import pytest


def pump(controller):
    deadline = time.monotonic() + 2
    while controller.state == "preparing" and time.monotonic() < deadline:
        controller.tick()
        time.sleep(.005)


def test_countdown_cancel_and_focus_gate(app):
    from tests.ui.fakes.demo import DemoBackend
    from src.ui.controller import SessionController
    now = [0.]
    b = DemoBackend()
    c = SessionController(b, lambda: now[0])
    c.request_start("sweep")
    assert c.state == "idle"
    b.set_allowed(True)
    c.request_start("sweep")
    c.request_start("dynamic")
    now[0] = 2.99
    c.tick()
    assert not b.snapshot().combat["running"]
    c.stop()
    now[0] = 4
    c.tick()
    assert not b.snapshot().combat["running"]
    b.set_scenario("focus_lost")
    c.request_start("sweep")
    now[0] = 8
    c.tick()
    assert c.state == "idle"
    assert not b.snapshot().combat["running"]
    c.close()


def test_success_and_emergency_stop(app):
    from tests.ui.fakes.demo import DemoBackend
    from src.ui.controller import SessionController
    now = [0.]
    b = DemoBackend()
    b.set_allowed(True)
    c = SessionController(b, lambda: now[0])
    c.request_start("sweep")
    now[0] = 3
    c.tick()
    pump(c)
    assert c.state == "running"
    assert b.snapshot().combat["strategy"] == "sweep"
    c.emergency_stop()
    assert c.state == "idle"
    assert not b.snapshot().system["allowed"]
    c.close()


def test_slow_start_cannot_survive_stop_or_close(app):
    from tests.ui.fakes.demo import DemoBackend
    from src.ui.controller import SessionController
    for action in ("stop", "close"):
        entered, release = threading.Event(), threading.Event()
        class Slow(DemoBackend):
            def start_combat(self, strategy, request_id):
                entered.set()
                release.wait(2)
                return super().start_combat(strategy, request_id)
        b = Slow()
        b.set_allowed(True)
        c = SessionController(b, lambda: 10)
        c.request_start("sweep")
        c.deadline = 9
        c.tick()
        assert entered.wait(1)
        if action == "stop":
            c.stop()
            release.set()
        else:
            threading.Timer(.02, release.set).start()
            c.close()
        pump(c)
        time.sleep(.04)
        assert not b.snapshot().combat["running"]
        c.close()


def test_focus_lost_during_active_countdown_cancels(app):
    from tests.ui.fakes.demo import DemoBackend
    from src.ui.controller import SessionController
    now = [0.]
    b = DemoBackend()
    b.set_allowed(True)
    c = SessionController(b, lambda: now[0])
    try:
        c.observe(b.snapshot())
        c.request_start("sweep")
        assert c.state == "countdown"
        b.set_scenario("focus_lost")
        b.set_allowed(True)
        c.observe(b.snapshot())
        now[0] = 3
        c.tick()
        assert c.state == "idle"
        assert "取消" in c.message
        assert not b.snapshot().combat["running"]
    finally:
        c.close()


def test_negative_start_result_does_not_claim_running(app):
    from tests.ui.fakes.demo import DemoBackend
    from src.ui.controller import SessionController
    class Refuses(DemoBackend):
        def start_combat(self, strategy, request_id):
            return {"running": False}
    b = Refuses()
    b.set_allowed(True)
    c = SessionController(b, lambda: 5)
    try:
        c.request_start("sweep")
        c.deadline = 4
        c.tick()
        pump(c)
        assert c.state == "idle"
        assert "未成功" in c.message
    finally:
        c.close()
