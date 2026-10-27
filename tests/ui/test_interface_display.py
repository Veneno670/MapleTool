from dataclasses import replace
from src.ui.demo import DemoBackend
from src.ui.event_mapping import normalize_event, CombatEvents, stop_reason


def test_event_wall_clock_and_repeated_combat_poll():
    e = normalize_event({"ts":"23:59:59.123","type":"lie_detector_resume","ok":False,"error":"lost focus"}, 10.)
    assert e.timestamp == 10.
    assert e.payload["ts"] == "23:59:59.123"
    assert "lost focus" in e.payload["message"]
    stream = CombatEvents()
    data = {"event_log":"one", "events":[{"ts":"a","type":"cast"}]}
    assert len(stream.consume(data,10)) == 1
    assert not stream.consume(data,11)
    assert len(stream.consume(dict(data,event_log="two"),12)) == 1
    assert stop_reason("hp_below_threshold") == "血量过低"
    assert stop_reason("future_reason") == "future_reason"


def test_overview_hp_admin_and_stopping(app):
    from src.ui.overview import OverviewPanel
    b=DemoBackend(); s=b.snapshot(); p=OverviewPanel()
    assert "HP" not in p.system_info.text()
    s=replace(s,system=dict(s.system,admin=False),combat=dict(s.combat,hp=None,action_running=True))
    p.set_snapshot(s,b.config)
    assert "管理员" in p.system_info.text()
    assert "HP" not in p.system_info.text()
    assert "正在停止" in p.detail_label.text()
    b.close()


def test_m6_overlay_requires_frame_binding():
    import numpy as np
    from src.ui.contracts import FrameView
    from src.ui.preview import anticheat_overlay
    frame=FrameView(2,1.,np.zeros((40,40,3),dtype=np.uint8))
    ac={"target":[20,20],"arena_roi":[5,5,30,30]}
    assert anticheat_overlay(frame,ac,None,False) is frame
    assert anticheat_overlay(frame,ac,1,False) is frame
    assert anticheat_overlay(frame,ac,2,True) is frame
    result=anticheat_overlay(frame,ac,2,False)
    assert result.overlay.any()
    assert not frame.image.any()
