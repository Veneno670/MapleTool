import json
import threading
import time
from types import SimpleNamespace
from urllib.error import URLError, HTTPError

import pytest
from src.common import bark

URL = 'https://api.day.app/fake-device-key/'


def configure(path, **overrides):
    return bark.save_settings(path, dict(enabled=True, url=URL, manual_stop=True, **overrides))


def test_config_normalizes_copied_example_and_preserves_on_invalid_save(tmp_path):
    path = tmp_path/'bark.local.json'
    assert not bark.load_settings(path)['enabled']
    bark.save_settings(path, dict(enabled=True, url=URL+'示例标题/内容?level=critical', manual_stop=True))
    assert bark.load_settings(path)['url'] == URL
    before = path.read_bytes()
    with pytest.raises(ValueError):
        bark.save_settings(path, dict(enabled=True, url='not-a-url'))
    assert path.read_bytes() == before
    assert list(tmp_path.glob('.bark-*')) == []


@pytest.mark.parametrize('url', ['http://api.day.app/device-key', 'https://api.day.app/',
    'https://user:pass@api.day.app/device-key', 'https://api.day.app:bad/device-key'])
def test_bad_addresses_rejected_without_exposing_key(url):
    with pytest.raises(ValueError) as error:
        bark.parse_url(url)
    assert 'device-key' not in str(error.value) and 'user:pass' not in str(error.value)


def test_push_uses_post_json_and_checks_api_result(monkeypatch):
    seen = []
    class Response:
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def read(self, size): return b'{"code":200}'
    def open_request(req, timeout):
        seen.append((req, timeout))
        return Response()
    monkeypatch.setattr(bark, 'build_opener', lambda *_: SimpleNamespace(open=open_request))
    bark.send_push(URL, '停止', '脱困失败')
    request, timeout = seen[0]
    assert request.full_url == 'https://api.day.app/push'
    assert request.get_method() == 'POST' and timeout == 3
    assert json.loads(request.data)['device_key'] == 'fake-device-key'
    assert json.loads(request.data)['body'] == '脱困失败'
    Response.read = lambda *_: b'{"code":400,"message":"fake-device-key"}'
    with pytest.raises(bark.PushError) as error:
        bark.send_push(URL, 'test', 'test')
    assert not error.value.retryable and 'fake-device-key' not in str(error.value)


@pytest.mark.parametrize('error', [URLError(URL), HTTPError(URL, 503, URL, {}, None)])
def test_network_error_redacts_secrets_and_is_retryable(monkeypatch, error):
    def fail(*_, **__): raise error
    monkeypatch.setattr(bark, 'build_opener', lambda *_: SimpleNamespace(open=fail))
    with pytest.raises(bark.PushError) as caught:
        bark.send_push(URL, 'test', 'test')
    assert caught.value.retryable and 'fake-device-key' not in str(caught.value)


@pytest.mark.parametrize('code,retryable', [(429, True), (500, True), (503, True), (400, False), (401, False)])
def test_api_error_codes_classify_retry_delay(monkeypatch, code, retryable):
    class Response:
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def read(self, _): return json.dumps({'code': code}).encode()
    monkeypatch.setattr(bark, 'build_opener', lambda *_: SimpleNamespace(open=lambda *a, **k: Response()))
    with pytest.raises(bark.PushError) as caught:
        bark.send_push(URL, 'test', 'test')
    assert caught.value.retryable is retryable


def test_session_stop_is_nonblocking_and_emergency_followup_not_duplicated(tmp_path, monkeypatch):
    path = tmp_path/'bark.local.json'
    configure(path)
    entered, release = threading.Event(), threading.Event()
    sent = []
    def send(*args):
        entered.set()
        assert release.wait(3)
        sent.append(args)
    monkeypatch.setattr(bark, 'send_push', send)
    notifier = bark.BarkNotifier(path)
    try:
        notifier.submit({'kind': 'session_stop', 'reason': 'recovery_failed'}, character='角色', map_id='100')
        assert entered.wait(2)  # submit already returned while HTTP is blocked
        notifier.submit({'type': 'stop', 'reason': '急停'})
        notifier.submit({'kind': 'session_pause', 'reason': 'focus_lost'})
    finally:
        release.set()
        notifier.close()
    assert len(sent) == 1
    assert '自动脱困失败' in sent[0][2] and '地图：100' in sent[0][2]
    assert not notifier._thread.is_alive()


def test_hot_settings_manual_filter_and_retry(tmp_path, monkeypatch):
    path = tmp_path/'bark.local.json'
    notifier = bark.BarkNotifier(path)
    sent = []
    monkeypatch.setattr(bark, 'send_push', lambda *args: sent.append(args))
    notifier._send_stop(('recovery_failed', '', '', 0))
    assert not sent
    bark.save_settings(path, dict(enabled=True, url=URL, manual_stop=False))
    for reason in ('user_stop', 'core_shutdown', '关闭 MAPLETOOL', 'F12 急停', 'start_cancelled'):
        notifier._send_stop((reason, '', '', 0))
    assert not sent
    notifier._send_stop(('recovery_failed', '', '', 0))
    assert len(sent) == 1
    notifier._send_stop(('主界面急停', '', '', 0))
    assert len(sent) == 2  # Sampling failures must alert even with manual alerts off.
    attempts = []
    def flaky(*args):
        attempts.append(args)
        if len(attempts) == 1:
            raise bark.PushError('network', retryable=True)
    monkeypatch.setattr(bark, 'send_push', flaky)
    monkeypatch.setattr(bark.time, 'sleep', lambda *_: None)
    notifier._send_stop(('recovery_failed', '', '', 0))
    assert len(attempts) == 2


def test_core_routes_real_stop_once_and_preserves_other_sinks(tmp_path, monkeypatch):
    from src.core import ConsoleCore
    from tests.combat.test_combat_integration import sweep_loop
    combat, core = sweep_loop(tmp_path)
    sent = []
    monkeypatch.setattr(bark, 'send_push', lambda *args: sent.append(args))
    path = tmp_path/'bark.local.json'
    configure(path)
    core.bark_notifier = bark.BarkNotifier(path)
    core._sinks = [core.events.append]
    core.emit = lambda event: ConsoleCore.emit(core, event)
    try:
        combat.start_session(True, strategy='sweep')
        combat.stop_session('recovery_failed')
        combat.stop_session('core_shutdown')
        core.emit({'type': 'stop', 'reason': '急停'})
    finally:
        core.bark_notifier.close()
    assert len(sent) == 1
    assert any(event.get('kind') == 'session_stop' for event in core.events)


@pytest.mark.parametrize('mode', ['anchor', 'single'])
def test_real_fall_alerts_while_recovering_before_failure(tmp_path, monkeypatch, mode):
    from src.core import ConsoleCore
    from tests.combat.patrol.test_patrol_occluded_return import setup_return, fall
    combat, core = setup_return(tmp_path, mode)
    path = tmp_path/'bark.local.json'
    bark.save_settings(path, dict(enabled=True, url=URL, manual_stop=False))
    sent, accepted = [], threading.Event()
    def send(*args):
        sent.append(args)
        accepted.set()
    monkeypatch.setattr(bark, 'send_push', send)
    notifier = core.bark_notifier = bark.BarkNotifier(path)
    core._sinks = [core.events.append]
    core.emit = lambda event: ConsoleCore.emit(core, event)
    try:
        fall(combat, core, time.perf_counter())
        assert combat.running and combat.recovery.state == 'active'
        assert accepted.wait(2), 'Must send before recovery has failed or patrol stops'
        assert not any(e.get('kind') == 'session_stop' for e in core.events)
        combat.stop_session('recovery_failed')
    finally:
        combat.stop_session()
        notifier.close()
    assert len(sent) == 1
    assert sent[0][1] == 'MapleTool 跌落平台，开始恢复'
    assert '已开始自动恢复' in sent[0][2] and '北京时间' in sent[0][2]


def test_fall_during_existing_recovery_still_alerts(tmp_path, monkeypatch):
    from src.core import ConsoleCore
    from src.recovery.contract import Clue
    from tests.combat.patrol.test_patrol_occluded_return import setup_return, tick
    combat, core = setup_return(tmp_path)
    path = tmp_path/'bark.local.json'
    bark.save_settings(path, dict(enabled=True, url=URL, manual_stop=False))
    sent, accepted = [], threading.Event()
    def send(*args):
        sent.append(args)
        accepted.set()
    monkeypatch.setattr(bark, 'send_push', send)
    notifier = core.bark_notifier = bark.BarkNotifier(path)
    core._sinks = [core.events.append]
    core.emit = lambda event: ConsoleCore.emit(core, event)
    try:
        t = time.perf_counter()
        tick(combat, core, t)
        combat.recovery.report(Clue('navigation_failed', t, {'platform_id': 2, 'x': 500.}))
        tick(combat, core, t+.1)
        episode = combat.recovery.status().episode
        assert combat.recovery.state == 'active'
        for i in range(2, 20):
            tick(combat, core, t+i*.1, pid=1, x=50., found=False)
        assert accepted.wait(2)
        assert combat.recovery.status().episode == episode
        assert 'off_route' in combat.recovery.status().clues
        assert len(sent) == 1
    finally:
        combat.stop_session()
        notifier.close()


def test_fall_episode_dedup_merge_resume_and_new_session(tmp_path, monkeypatch):
    path = tmp_path/'bark.local.json'
    configure(path)
    sent = []
    monkeypatch.setattr(bark, 'send_push', lambda *args: sent.append(args))
    notifier = bark.BarkNotifier(path)
    try:
        notifier.submit(dict(kind='session_start'))
        notifier.submit(dict(kind='recovery_started', episode=1, primary='pose_lost', clues=['pose_lost']))
        notifier.submit(dict(kind='recovery_clue_merged', episode=1, primary='pose_lost', added=['off_route']))
        notifier.submit(dict(kind='recovery_resumed', episode=1, primary='off_route', clues=['off_route']))
        notifier.submit(dict(kind='recovery_succeeded', episode=1))
        notifier.submit(dict(kind='recovery_started', episode=2, primary='off_route'))
        notifier.submit(dict(kind='session_stop', reason='recovery_failed'))
        notifier.submit(dict(kind='session_start'))
        notifier.submit(dict(kind='recovery_started', episode=1, primary='off_route'))
        notifier.submit(dict(kind='session_stop', reason='game_disconnected'))
    finally:
        notifier.close()
    assert len(sent) == 4
    assert [x[1] for x in sent[:3]] == ['MapleTool 跌落平台，开始恢复']*3
    assert '游戏掉线' in sent[3][2]


def test_unrelated_recovery_failure_after_successful_fall_still_alerts(tmp_path, monkeypatch):
    path = tmp_path/'bark.local.json'
    configure(path)
    sent = []
    monkeypatch.setattr(bark, 'send_push', lambda *args: sent.append(args))
    notifier = bark.BarkNotifier(path)
    try:
        notifier.submit(dict(kind='recovery_started', episode=1, primary='off_route'))
        notifier.submit(dict(kind='recovery_succeeded', episode=1))
        notifier.submit(dict(kind='recovery_started', episode=2, primary='frame_stale'))
        notifier.submit(dict(kind='session_stop', reason='recovery_failed'))
    finally:
        notifier.close()
    assert len(sent) == 2 and '自动脱困失败' in sent[1][2]


def test_disabled_fall_notification_does_not_suppress_later_enabled_failure(tmp_path, monkeypatch):
    path = tmp_path/'bark.local.json'
    notifier = bark.BarkNotifier(path)
    sent = []
    monkeypatch.setattr(bark, 'send_push', lambda *args: sent.append(args))
    notifier.submit(dict(kind='recovery_started', episode=1, primary='off_route'))
    notifier.queue.join()
    assert not sent
    configure(path)
    notifier.submit(dict(kind='session_stop', reason='recovery_failed'))
    notifier.close()
    assert len(sent) == 1 and '自动脱困失败' in sent[0][2]


def test_failed_fall_push_does_not_suppress_stop_notification(tmp_path, monkeypatch):
    path = tmp_path/'bark.local.json'
    configure(path)
    sent = []
    def send(url, title, body):
        if '跌落平台' in title:
            raise bark.PushError('test failure')
        sent.append((url, title, body))
    monkeypatch.setattr(bark, 'send_push', send)
    notifier = bark.BarkNotifier(path)
    notifier.submit(dict(kind='recovery_started', episode=1, primary='off_route'))
    notifier.submit(dict(kind='session_stop', reason='recovery_failed'))
    notifier.close()
    assert len(sent) == 1 and '自动脱困失败' in sent[0][2]


def test_session_stop_logs_and_pushes_plain_chinese_summary(tmp_path, monkeypatch, caplog):
    import logging
    from src.core import ConsoleCore
    from tests.combat.test_combat_integration import sweep_loop

    combat, core = sweep_loop(tmp_path)
    sent = []
    monkeypatch.setattr(bark, 'send_push', lambda *args: sent.append(args))
    path = tmp_path/'bark.local.json'
    configure(path)
    core.bark_notifier = bark.BarkNotifier(path)
    core._sinks = [core.events.append]
    core.emit = lambda event: ConsoleCore.emit(core, event)
    try:
        with caplog.at_level(logging.INFO, logger='src.combat.loop'):
            combat.start_session(True, strategy='sweep')
            combat._session_started -= 125.0
            combat.pause('lie_detector_pause')
            combat.resume()
            combat._record({'timestamp': time.perf_counter(), 'kind': 'recovery_started', 'episode': 1})
            combat._record({'timestamp': time.perf_counter(), 'kind': 'recovery_started', 'episode': 2})
            combat.stop_session('user_stop')
    finally:
        core.bark_notifier.close()
    stop_event = next(e for e in core.events if e.get('kind') == 'session_stop')
    assert stop_event['lie_detectors'] == 1 and stop_event['recoveries'] == 2
    assert '测谎 1 次' in stop_event['summary'] and '脱困 2 次' in stop_event['summary']
    assert any('本次巡逻小结：' in rec.message and '手动停止' in rec.message for rec in caplog.records)
    assert len(sent) == 1
    assert '小结：挂机' in sent[0][2] and '测谎 1 次' in sent[0][2] and '脱困 2 次' in sent[0][2]
