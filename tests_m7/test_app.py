def test_window_controls_remain_simulated(app, paths):
    from m7.demo import DemoBackend
    from m7.window import M7Window
    backend = DemoBackend()
    window = M7Window(backend, paths)
    window.apply_snapshot(backend.snapshot())
    window.allow_box.setChecked(True)
    window.apply_snapshot(backend.snapshot())
    window.start_btn.click()
    assert window.controller.state == "countdown"
    window.stop_btn.click()
    assert not backend.snapshot().combat["running"]
    window.close()
    assert window.controller.state == "closed"
    assert window.poller.closed
