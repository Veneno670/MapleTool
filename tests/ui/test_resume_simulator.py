from tests.ui.fakes.resume_simulator import ResumeSimulator

def test_delay_strategy_and_once():
    now = [10.]
    r = ResumeSimulator(lambda: now[0])
    r.on_idle()
    assert r.tick(True) == "none"
    r.arm("three_anchor")
    r.on_idle()
    assert r.status()["in_s"] == 2
    now[0] = 11
    r.on_idle()  # duplicate event does not reset
    assert r.tick(True) == "none"
    now[0] = 12
    assert r.tick(True) == "resume"
    assert r.strategy == "three_anchor"
    assert r.tick(True) == "none"

def test_retry_deadline_cancellation_and_next_round():
    now = [0.]
    r = ResumeSimulator(lambda: now[0])
    r.arm("sweep"); r.on_idle()
    now[0] = 2
    assert r.tick(False) == "none"
    assert r.status()["in_s"] == 1
    now[0] = 31
    assert r.tick(False) == "none"
    now[0] = 32
    assert r.tick(False) == "timeout"
    assert r.tick(False) == "none"
    r.arm("dynamic"); r.on_idle(); r.cancel("user")
    now[0] = 99
    assert r.tick(True) == "none"
    r.arm("dynamic"); r.on_idle()
    now[0] = 101
    assert r.tick(True) == "resume"


def test_demo_auto_resume_and_cancel():
    from tests.ui.fakes.demo import DemoBackend
    now = [0.]
    b = DemoBackend("running", clock=lambda: now[0])
    b.simulate_m6("active"); b.simulate_m6("cooldown"); b.simulate_m6("idle")
    assert b.snapshot().system["anticheat"]["resume"]["pending"]
    now[0] = 2
    assert b.snapshot().combat["running"]
    b.simulate_m6("active"); b.simulate_m6("idle")
    b.cancel_auto_resume()
    now[0] = 10
    assert not b.snapshot().combat["running"]
    b.close()
