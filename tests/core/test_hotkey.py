import threading
from types import SimpleNamespace

from src.core import ConsoleCore, _clear_user_pause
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


def pause_core(running=True):
    events = []
    core = SimpleNamespace(pause_key='F9', _user_paused=threading.Event(), emit=events.append,
                           combat=SimpleNamespace(running=running))
    return core, events


def test_pause_hotkey_toggles_while_patrolling():
    core, events = pause_core()
    ConsoleCore._pause_hotkey(core)
    assert core._user_paused.is_set() and events[-1]['type'] == 'user_pause' and events[-1]['value'] is True
    ConsoleCore._pause_hotkey(core)
    assert not core._user_paused.is_set() and events[-1]['value'] is False


def test_pause_hotkey_ignored_when_not_patrolling_but_still_resumes():
    core, events = pause_core(running=False)
    ConsoleCore._pause_hotkey(core)
    assert not core._user_paused.is_set() and '不起作用' in events[-1]['message']
    core._user_paused.set()            # 暂停中会话被测谎停掉、等待自动恢复：仍能按键解除
    ConsoleCore._pause_hotkey(core)
    assert not core._user_paused.is_set()


def test_manual_start_stop_and_emergency_clear_pause():
    core, _ = pause_core()
    core._user_paused.set()
    _clear_user_pause(core)
    assert not core._user_paused.is_set()
    assert ConsoleCore.user_paused.fget(core) is False


def test_emergency_hotkey_stops_and_revokes_control():
    calls, events = [], []
    allow = threading.Event(); allow.set()
    core = SimpleNamespace(emergency_key='F12', _allow=allow, emit=events.append,
                           emergency_stop=lambda reason: calls.append(reason))
    ConsoleCore._emergency_hotkey(core)
    assert calls == ['F12 急停'] and not allow.is_set()
    assert events[-1] == {'type': 'allow', 'value': False, 'reason': 'F12 急停'}
