import json
import threading
from pathlib import Path

from src.common import bark
from src.common.bark_outbox import DisconnectOutbox

URL = 'https://api.day.app/fake-device-key/'


def rig(tmp_path):
    now = [1000.]
    cfg = dict(enabled=True, url=URL, manual_stop=False)
    sent = []
    offline = [True]
    attempts = []
    def send(*args):
        # Every request must already have a durable record, without the device key.
        files = list((tmp_path/'outbox').glob('*.json'))
        assert files and all('fake-device-key' not in p.read_text(encoding='utf-8') for p in files)
        attempts.append(args)
        if offline[0]:
            raise bark.PushError('offline', retryable=True)
        sent.append(args)
    outbox = DisconnectOutbox(tmp_path/'outbox', lambda: cfg, send, clock=lambda: now[0])
    return outbox, now, cfg, offline, sent, attempts


def test_outage_retries_until_online_with_original_time_and_delayed_label(tmp_path):
    outbox, now, _, offline, sent, attempts = rig(tmp_path)
    outbox.enqueue('MapleTool 已停止巡逻', '原始掉线时间：06:01:38', now[0])
    for delay in (5, 15, 30, 60, 60, 60):
        before = len(attempts)
        now[0] += delay-1
        outbox.retry_due()
        assert len(attempts) == before
        now[0] += 1
        outbox.retry_due()
        assert len(attempts) == before+1 and not sent
    offline[0] = False
    now[0] += 60
    outbox.retry_due()
    assert len(sent) == 1
    assert '06:01:38' in sent[0][2] and '延迟补发' in sent[0][2] and '补发时间' in sent[0][2]
    assert list(outbox.directory.glob('*.json')) == []
    outbox.retry_due()
    assert len(sent) == 1


def test_restart_recovers_queue_without_new_patrol_event(tmp_path, monkeypatch):
    path = tmp_path/'bark.local.json'
    bark.save_settings(path, dict(enabled=True, url=URL, manual_stop=False))
    monkeypatch.setattr(bark, 'send_push', lambda *_: (_ for _ in ()).throw(bark.PushError('offline', retryable=True)))
    first = bark.BarkNotifier(path)
    first.submit(dict(kind='session_stop', reason='game_disconnected'), character='角色', map_id='200010111')
    first.close()
    assert not first._thread.is_alive()
    pending = list(first.outbox.directory.glob('*.json'))
    assert len(pending) == 1
    record = json.loads(pending[0].read_text(encoding='utf-8'))
    sent, accepted = [], threading.Event()
    def send(*args):
        sent.append(args)
        accepted.set()
    monkeypatch.setattr(bark, 'send_push', send)
    second = bark.BarkNotifier(path)
    second.outbox.clock = lambda: record['next_attempt']+1
    try:
        second.start()
        assert accepted.wait(2), 'Restart must retry without a new combat event'
    finally:
        second.close()
    assert len(sent) == 1 and '地图：200010111' in sent[0][2] and '延迟补发' in sent[0][2]
    assert not list(second.outbox.directory.glob('*.json'))


def test_running_worker_retries_after_network_returns_without_new_events(tmp_path, monkeypatch):
    path = tmp_path/'bark.local.json'
    bark.save_settings(path, dict(enabled=True, url=URL, manual_stop=False))
    offline = [True]
    failed, accepted = threading.Event(), threading.Event()
    sent = []
    def send(*args):
        if offline[0]:
            failed.set()
            raise bark.PushError('offline', retryable=True)
        sent.append(args)
        accepted.set()
    monkeypatch.setattr(bark, 'send_push', send)
    notifier = bark.BarkNotifier(path)
    now = [1000.]
    notifier.outbox.clock = lambda: now[0]
    try:
        notifier.submit(dict(kind='session_stop', reason='game_disconnected'))
        assert failed.wait(1)
        notifier.queue.join()  # The failed attempt and its persisted schedule are complete.
        offline[0] = False
        now[0] += 60
        assert accepted.wait(3), 'Background retry must run even with no new events'
    finally:
        notifier.close()
    assert len(sent) == 1 and not list(notifier.outbox.directory.glob('*.json'))


def test_disable_pauses_saved_notifications_and_new_key_applies(tmp_path):
    outbox, now, cfg, offline, sent, attempts = rig(tmp_path)
    outbox.enqueue('掉线', '内容', now[0])
    cfg['enabled'] = False
    offline[0] = False
    now[0] += 60
    outbox.retry_due()
    assert len(attempts) == 1 and list(outbox.directory.glob('*.json'))
    cfg.update(enabled=True, url='https://api.day.app/changed-device-key/')
    outbox.retry_due()
    assert len(sent) == 1 and sent[0][0] == cfg['url']


def test_permanent_error_retained_with_slower_retry_and_secret_not_logged(tmp_path, caplog):
    now = [1000.]
    attempts = []
    def send(*args):
        attempts.append(args)
        raise bark.PushError(URL)
    outbox = DisconnectOutbox(tmp_path/'outbox', lambda: dict(enabled=True, url=URL), send, clock=lambda: now[0])
    outbox.enqueue('掉线', '内容', now[0])
    now[0] += 299
    outbox.retry_due()
    assert len(attempts) == 1
    now[0] += 1
    outbox.retry_due()
    assert len(attempts) == 2
    assert 'fake-device-key' not in caplog.text


def test_corrupt_file_preserved_without_blocking_valid_message(tmp_path):
    outbox, now, _, offline, sent, _ = rig(tmp_path)
    outbox.enqueue('掉线', '内容', now[0])
    bad = outbox.directory/'bad.json'
    bad.write_text('not json', encoding='utf-8')
    now[0] += 5
    offline[0] = False
    outbox.retry_due()
    assert len(sent) == 1 and bad.read_text() == 'not json'


def test_cleanup_failure_does_not_resend_in_same_process(tmp_path, monkeypatch):
    outbox, now, _, offline, sent, _ = rig(tmp_path)
    offline[0] = False
    original = Path.unlink
    def unlink(path, **kwargs):
        if path.suffix == '.json':
            raise OSError('busy')
        return original(path, **kwargs)
    monkeypatch.setattr(Path, 'unlink', unlink)
    outbox.enqueue('掉线', '内容', now[0])
    now[0] += 300
    outbox.retry_due()
    assert len(sent) == 1 and list(outbox.directory.glob('*.json'))


def test_event_submit_nonblocking_while_disk_write_waits(tmp_path, monkeypatch):
    path = tmp_path/'bark.local.json'
    bark.save_settings(path, dict(enabled=True, url=URL, manual_stop=False))
    monkeypatch.setattr(bark, 'send_push', lambda *_: None)
    notifier = bark.BarkNotifier(path)
    entered, release = threading.Event(), threading.Event()
    original = notifier.outbox._save
    def save(*args):
        entered.set()
        assert release.wait(2)
        original(*args)
    monkeypatch.setattr(notifier.outbox, '_save', save)
    try:
        notifier.submit(dict(kind='session_stop', reason='game_disconnected'))
        assert entered.wait(1)
        notifier.submit(dict(kind='session_start'))
    finally:
        release.set()
        notifier.close()
    assert not notifier._thread.is_alive()


def test_disk_failure_still_attempts_immediate_delivery(tmp_path, monkeypatch):
    path = tmp_path/'bark.local.json'
    bark.save_settings(path, dict(enabled=True, url=URL, manual_stop=False))
    sent = []
    monkeypatch.setattr(bark, 'send_push', lambda *args: sent.append(args))
    notifier = bark.BarkNotifier(path)
    def fail(*args): raise OSError('disk full')
    monkeypatch.setattr(notifier.outbox, '_save', fail)
    notifier.submit(dict(kind='session_stop', reason='game_disconnected'))
    notifier.close()
    assert len(sent) == 1
