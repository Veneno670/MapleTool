"""Exercise controller cancellation against the real combat stop/event code."""
from types import SimpleNamespace as NS

import pytest
from src.ui.controller import SessionController
from src.ui.workspace.live import WorkspaceLive
from src.common import bark
from src.core import ConsoleCore
from tests.combat.test_combat_integration import sweep_loop


def runtime(tmp_path, monkeypatch, *, manual=False):
    combat, core = sweep_loop(tmp_path)
    core.combat = combat
    core._sinks = [core.events.append]
    core.emit = lambda event: ConsoleCore.emit(core, event)
    core.cancel_start = combat.cancel_start
    core.emergency_stop = lambda reason: ConsoleCore.emergency_stop(core, reason)
    core.stop_combat = lambda: combat.stop_session('user_stop')
    def set_allowed(value):
        core.allowed = value
        if not value:
            core.emergency_stop('关闭允许控制')
    core.set_allowed = set_allowed
    path = tmp_path/'bark.local.json'
    bark.save_settings(path, dict(enabled=True, manual_stop=manual,
                                  url='https://api.day.app/fake-device-key/'))
    sent = []
    monkeypatch.setattr(bark, 'send_push', lambda *args: sent.append(args))
    core.bark_notifier = bark.BarkNotifier(path)
    controller = SessionController(core, live=True)
    controller._generation = 1
    controller.state = 'running'
    combat.start_session(True, strategy='sweep', request_id=1)
    return combat, core, controller, sent


def test_sampling_failure_pushes_once_with_manual_notifications_off(app, tmp_path, monkeypatch):
    combat, core, controller, sent = runtime(tmp_path, monkeypatch)
    widget = NS(setText=lambda *_: None)
    binding = NS(_sampling_failed=False, connecting=True, frame_poller=None,
                 controller=controller, controls=lambda: None,
                 w=NS(set_frame_source=lambda *_: None, connection_message=widget, notice=widget))
    try:
        for _ in range(10):
            WorkspaceLive.failed(binding, '状态采样超时；旧数据已失效')
        stops = [event for event in core.events if event.get('kind') == 'session_stop']
        assert [event['reason'] for event in stops] == ['status_sampling_failed']
        assert not combat.running and not core.allowed
    finally:
        core.bark_notifier.close()
        controller.close()
    assert len(sent) == 1
    assert '连接或状态采样失败，已保护停止' in sent[0][2]


@pytest.mark.parametrize('action,reason', [('stop','user_stop'), ('close','关闭 MAPLETOOL')])
@pytest.mark.parametrize('manual', [True, False])
def test_manual_stop_and_close_keep_reason_and_respect_option(app, tmp_path, monkeypatch, action, reason, manual):
    combat, core, controller, sent = runtime(tmp_path, monkeypatch, manual=manual)
    try:
        getattr(controller, action)()
        stops = [event for event in core.events if event.get('kind') == 'session_stop']
        assert [event['reason'] for event in stops] == [reason]
        assert combat.stop_reason == reason
    finally:
        core.bark_notifier.close()
        controller.close()
    assert len(sent) == int(manual)


def test_cancelling_countdown_remains_silent(app, tmp_path, monkeypatch):
    combat, core, controller, sent = runtime(tmp_path, monkeypatch, manual=True)
    combat.stop_session('start_cancelled')
    core.events.clear()
    controller.state = 'countdown'
    try:
        controller.stop()
    finally:
        core.bark_notifier.close()
        controller.close()
    assert not sent
