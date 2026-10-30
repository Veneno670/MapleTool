"""Real dialog pixels, fresh-frame confirmation, and the actual stop/push pipeline."""
import json
import threading
from types import SimpleNamespace as NS

import cv2
import numpy as np
import pytest

from src.capture.capture import FramePacket
from src.common.config import ROOT
from src.common.connection_monitor import ConnectionMonitor, DisconnectDialog, MESSAGE
from src.common.stop_snapshot import StopSnapshot

TEMPLATE = ROOT/'data/templates/connection/server_connection_error.png'


def scene():
    image = np.full((768, 1366, 3), (80, 140, 100), dtype=np.uint8)
    # The panel is cropped from the user's real disconnect capture, not generated text.
    panel = cv2.imdecode(np.fromfile(str(TEMPLATE), np.uint8), 1)
    image[255:459, 519:861] = panel
    return image


@pytest.mark.parametrize('scale', [1., .8, 1.25])
def test_real_dialog_at_supported_ui_scales(scale):
    detector = DisconnectDialog(TEMPLATE)
    image = cv2.resize(scene(), None, fx=scale, fy=scale)
    result = detector.detect(image)
    assert result and result['message'] == MESSAGE


@pytest.mark.parametrize('region', ['text', 'button', 'black', 'chat'])
def test_shared_panel_or_text_alone_is_not_disconnect(region):
    image = scene()
    if region == 'text':
        image[309:344, 621:766] = (160, 200, 240)
    elif region == 'button':
        image[404:439, 664:741] = (160, 200, 240)
    elif region == 'black':
        image[:] = 0
    else:
        image = np.roll(image, 300, axis=0)  # Quoted text in the lower chat/HUD area.
    assert DisconnectDialog(TEMPLATE).detect(image) is None


@pytest.mark.parametrize('fixture', ['m6/sky_false_notice.png', 'm5-hp.png'])
def test_unrelated_real_game_frames(fixture):
    image = cv2.imdecode(np.fromfile(str(ROOT/'tests/fixtures'/fixture), np.uint8), 1)
    assert DisconnectDialog(TEMPLATE).detect(image) is None


def monitor():
    capture = NS(latest=None)
    info = NS(minimized=False, foreground=True)
    token = [1]
    calls = []
    m = ConnectionMonitor(capture, NS(info=lambda: info), lambda: token[0],
                          lambda *args: calls.append(args), TEMPLATE)
    return m, capture, info, token, calls


def offer(m, capture, timestamp, fid=None, image=None, *, now=None, backend='wgc'):
    capture.latest = FramePacket(scene() if image is None else image,
                                 timestamp, timestamp if fid is None else fid, backend)
    m.tick(timestamp if now is None else now)


def test_requires_three_fresh_frames_and_notifies_once():
    m, capture, _, _, calls = monitor()
    offer(m, capture, 10)
    m.tick(11)  # Same frame does not count.
    offer(m, capture, 12)
    assert not calls
    offer(m, capture, 13)
    offer(m, capture, 14)
    assert len(calls) == 1
    assert calls[0][2].timestamp == 13


def test_fast_frames_still_need_duration():
    m, capture, _, _, calls = monitor()
    for t in [10, 10.1, 10.2, 10.3]:
        offer(m, capture, t)
    assert not calls
    offer(m, capture, 12)
    assert len(calls) == 1


@pytest.mark.parametrize('break_kind', ['stale', 'missing', 'minimized', 'screen_occluded', 'no_match', 'session'])
def test_invalid_frame_or_new_session_breaks_confirmation(break_kind):
    m, capture, info, token, calls = monitor()
    offer(m, capture, 10)
    offer(m, capture, 11)
    if break_kind == 'stale':
        offer(m, capture, 8, now=12)
    elif break_kind == 'missing':
        capture.latest = None
        m.tick(12)
    elif break_kind == 'minimized':
        info.minimized = True
        offer(m, capture, 12)
        info.minimized = False
    elif break_kind == 'screen_occluded':
        info.foreground = False
        offer(m, capture, 12, backend='screen')
        info.foreground = True
    elif break_kind == 'no_match':
        offer(m, capture, 12, image=np.zeros_like(scene()))
    else:
        token[0] = 2
    offer(m, capture, 13)
    offer(m, capture, 14)
    assert not calls
    offer(m, capture, 15)
    assert len(calls) == 1


def test_paused_background_wgc_session_is_still_checked():
    m, capture, info, _, calls = monitor()
    info.foreground = False
    for t in (10, 11, 12):
        offer(m, capture, t)
    assert len(calls) == 1


def test_idle_does_not_alert_or_load_detector():
    m, capture, _, token, calls = monitor()
    token[0] = None
    for t in (10, 11, 12):
        offer(m, capture, t)
    assert not calls and m.detector is None


def test_confirmed_disconnect_stops_saves_exact_frame_and_pushes_once(tmp_path, monkeypatch):
    from src.common import bark
    from src.core import ConsoleCore
    from tests.combat.test_combat_integration import sweep_loop

    combat, core = sweep_loop(tmp_path)
    core.combat = combat
    core._sinks = [core.events.append]
    core.emit = lambda event: ConsoleCore.emit(core, event)
    core._resume_lock = threading.RLock()
    core._resume_pending = True
    core._resume_cancel_event = threading.Event()
    resume_cancel = core._resume_cancel_event
    core._cancel_lie_detector_resume = lambda: ConsoleCore._cancel_lie_detector_resume(core)
    core.mouse = NS(interrupt=lambda *_: None)
    core._allow = NS(clear=lambda: setattr(core, 'allowed', False))
    core.emergency_stop = lambda reason: ConsoleCore.emergency_stop(core, reason)
    capture = NS(latest=FramePacket(np.zeros_like(scene()), 99, 99, 'wgc'))
    core.connection_snapshots = StopSnapshot(tmp_path/'evidence', capture)
    path = tmp_path/'bark.local.json'
    bark.save_settings(path, dict(enabled=True, manual_stop=False, url='https://api.day.app/fake-device-key/'))
    sent = []
    monkeypatch.setattr(bark, 'send_push', lambda *args: sent.append(args))
    core.bark_notifier = bark.BarkNotifier(path)
    combat.start_session(True, strategy='sweep')
    session = ConsoleCore._connection_session(core)
    packet = FramePacket(scene(), 12, 12, 'wgc')
    match = DisconnectDialog(TEMPLATE).detect(packet.image)
    try:
        assert ConsoleCore._on_game_disconnected(core, session, match, packet)
        assert not ConsoleCore._on_game_disconnected(core, session, match, packet)
        assert not combat.running and not core.allowed
        assert core.executor.cancel.is_set() and resume_cancel.is_set()
        assert not core._resume_pending
        assert combat.stop_reason == 'game_disconnected'
        stops = [e for e in core.events if e.get('kind') == 'session_stop']
        assert len(stops) == 1
        assert core.connection_snapshots.flush()
        data = json.loads(next((tmp_path/'evidence').glob('*.json')).read_text(encoding='utf-8'))
        assert data['frame_id'] == 12 and data['source'] == 'observed_game_frame'
        saved = cv2.imdecode(np.fromfile(data['image_path'], np.uint8), 1)
        assert np.array_equal(saved, packet.image)
        # A late result from the old session cannot stop a manually restarted patrol.
        core.allowed = True
        combat.start_session(True, strategy='sweep')
        assert not ConsoleCore._on_game_disconnected(core, session, match, packet)
        assert combat.running
    finally:
        core.bark_notifier.close()
        combat.stop_session()
    assert len(sent) == 1 and '游戏掉线' in sent[0][2]
