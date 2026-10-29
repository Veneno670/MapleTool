from tests.ui.fakes.demo import DemoBackend


def test_manual_countdown_cancels_pending_resume_immediately(app):
    from src.ui.controller import SessionController
    now=[0.]; b=DemoBackend("running",clock=lambda:now[0])
    b.simulate_m6("active"); b.simulate_m6("idle")
    c=SessionController(b,clock=lambda:now[0])
    try:
        c.observe(b.snapshot()); c.request_start("dynamic")
        assert not b.snapshot().system["anticheat"]["resume"]["pending"]
        now[0]=2
        assert not b.snapshot().combat["running"]
        assert c.state == "countdown"
    finally: c.close(); b.close()
