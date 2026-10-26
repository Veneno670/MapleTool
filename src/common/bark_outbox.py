"""Disk-first delivery for disconnect alerts. Called only by the Bark worker."""
from datetime import datetime, timedelta, timezone
import json
import logging
import math
import os
from pathlib import Path
import tempfile
import time
import uuid

log = logging.getLogger(__name__)
BEIJING = timezone(timedelta(hours=8))


class DisconnectOutbox:
    def __init__(self, directory, settings, sender, *, clock=None):
        self.directory = Path(directory)
        self.settings, self.sender = settings, sender
        self.clock = clock or time.time
        self._reported_bad = set()
        self._accepted = set()

    def _save(self, path, record):
        self.directory.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.directory,
                                             prefix='.pending-', suffix='.tmp', delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(record, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def enqueue(self, title, body, occurred_at):
        path = self.directory/(uuid.uuid4().hex+'.json')
        record = dict(title=title, body=body, occurred_at=occurred_at,
                      attempts=0, next_attempt=0.)
        self._save(path, record)  # Durable before the first HTTP request.
        log.info('Bark 掉线通知已保存，等待发送')
        try:
            self._deliver(path, record)
        except OSError:
            log.warning('Bark 掉线通知状态保存失败，原待发文件已保留，请检查磁盘')

    def retry_due(self):
        # An absent directory is normal until the first disconnect.
        due = []
        for path in sorted(self.directory.glob('*.json')):
            if path.name in self._accepted:
                continue
            try:
                record = json.loads(path.read_text(encoding='utf-8'))
                if (not isinstance(record, dict)
                        or not all(isinstance(record.get(k), str) for k in ('title', 'body'))
                        or type(record.get('attempts')) is not int or record['attempts'] < 0
                        or not all(type(record.get(k)) in (int, float) and math.isfinite(record[k])
                                   for k in ('occurred_at', 'next_attempt'))):
                    raise ValueError('Invalid pending notification')
            except (ValueError, OSError):
                if path.name not in self._reported_bad:
                    self._reported_bad.add(path.name)
                    log.warning('Bark 待发通知无法读取，已保留原文件供检查：%s', path.name)
                continue
            if record['next_attempt'] <= self.clock():
                due.append((record['next_attempt'], record['occurred_at'], path, record))
        # At most one HTTP attempt per tick, so a backlog cannot block new events or shutdown.
        if due:
            _, _, path, record = min(due, key=lambda row: row[:2])
            self._deliver(path, record)

    def _deliver(self, path, record):
        now = self.clock()
        try:
            cfg = self.settings()
        except (ValueError, OSError):
            self._defer(path, record, now, 300., '通知配置暂不可用')
            return
        if not cfg['enabled']:
            return  # Pause pending delivery while the user's master switch is off.
        body = record['body']
        if record['attempts'] or now-record['occurred_at'] >= 30:
            body += ('\n【延迟补发】以上时间为原始掉线时间。'
                     f'\n补发时间：{datetime.fromtimestamp(now, BEIJING):%Y-%m-%d %H:%M:%S}（北京时间）')
        try:
            self.sender(cfg['url'], record['title'], body)
        except Exception as exc:
            # Never persist or echo request errors: they can contain the device key.
            retryable = bool(getattr(exc, 'retryable', False))
            delay = (5., 15., 30., 60.)[min(record['attempts'], 3)] if retryable else 300.
            self._defer(path, record, now, delay,
                        '网络或服务暂不可用' if retryable else '服务拒绝或发送异常，请检查通知设置')
            return
        # If cleanup fails, retain the file (at-least-once delivery, not silent loss).
        self._accepted.add(path.name)
        try:
            path.unlink(missing_ok=True)
        except OSError:
            log.warning('Bark 掉线通知已发送，但待发文件清理失败；本次运行不再重复发送')
        log.info('Bark 掉线通知已被服务接受%s', '（延迟补发）' if record['attempts'] else '')

    def _defer(self, path, record, now, delay, message):
        record['attempts'] += 1
        record['next_attempt'] = max(now, self.clock())+delay
        self._save(path, record)
        log.warning('Bark 掉线通知暂未发出：%s；已保留，%s 秒后重试', message, int(delay))
