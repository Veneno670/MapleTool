import threading
from types import SimpleNamespace

from src.core import ConsoleCore
from src.input.hotkey import HotkeyWatcher


def test_hotkey_fires_once_per_press():
    pressed, state = [], {'down': False}
    watcher = HotkeyWatcher('F12', lambda: pressed.append(1), is_down=lambda key: state['down'])
    down = False
    for value in (False, True, True, True, False, True):
        state['down'] = value
        down = watcher.poll(down)
    assert len(pressed) == 2


def test_hotkey_handler_error_does_not_kill_watcher():
    watcher = HotkeyWatcher('F12', lambda: 1/0, is_down=lambda key: True)
    assert watcher.poll(False) is True


def test_emergency_hotkey_stops_and_revokes_control():
    calls, events = [], []
    allow = threading.Event(); allow.set()
    core = SimpleNamespace(emergency_key='F12', _allow=allow, emit=events.append,
                           emergency_stop=lambda reason: calls.append(reason))
    ConsoleCore._emergency_hotkey(core)
    assert calls == ['F12 急停'] and not allow.is_set()
    assert events[-1] == {'type': 'allow', 'value': False, 'reason': 'F12 急停'}
