from dataclasses import replace
from m7.demo import DemoBackend
from m7.anticheat_panel import AnticheatPanel


def test_panel_pending_cancel_missing_readonly(app):
    b = DemoBackend("running")
    p = AnticheatPanel()
    b.simulate_m6("active"); b.simulate_m6("idle")
    p.set_snapshot(b.snapshot(), b.capabilities())
    assert "秒后恢复战斗" in p.status.text()
    assert p.cancel_btn.isEnabled()
    s = b.snapshot()
    p.set_snapshot(replace(s, system={}), b.capabilities())
    assert "未接入" in p.status.text()
    assert not p.cancel_btn.isEnabled()
    p.set_snapshot(s, {"cancel_auto_resume": "read_only"})
    assert not p.cancel_btn.isEnabled()
    b.close()


def test_window_m6_does_not_cancel_backend_resume(app, paths):
    from m7.window import M7Window
    b = DemoBackend("running")
    w = M7Window(b, paths)
    w._m6("active"); w._m6("idle")
    assert b.snapshot().system["anticheat"]["resume"]["pending"]
    w.apply_snapshot(b.snapshot())
    w.anticheat.cancel_btn.click()
    assert not b.snapshot().system["anticheat"]["resume"]["pending"]
    w.close()
