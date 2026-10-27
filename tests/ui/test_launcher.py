from src.ui.launcher import launch


def test_non_admin_requests_elevation_and_does_not_open_ui():
    calls = []
    assert launch(["--demo"], is_admin=lambda: False, elevate=lambda args: calls.append(args) or True, run_ui=lambda args: 9) == 0
    assert calls == [["--demo"]]


def test_cancelled_uac_does_not_fall_back_to_unprivileged_ui():
    assert launch([], is_admin=lambda: False, elevate=lambda args: False, run_ui=lambda args: 9) == 1


def test_elevated_ui_runs_once():
    assert launch(["--demo"], is_admin=lambda: True, elevate=lambda args: (_ for _ in ()).throw(AssertionError()), run_ui=lambda args: 7) == 7
