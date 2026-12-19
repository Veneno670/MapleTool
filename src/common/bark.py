"""Optional phone notifications. No network or disk IO on the control thread."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from queue import Empty, Full, Queue
import re
import tempfile
import threading
import time
from datetime import datetime
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from src.common.profiles import BEIJING, atomic_write

log = logging.getLogger(__name__)
DEFAULTS = {'enabled': False, 'url': '', 'manual_stop': True}
REASONS = {
    'user_stop': '手动停止', 'core_shutdown': '工具关闭',
    'recovery_failed': '自动脱困失败',
    'external_stop_or_focus_lost': '控制许可关闭或游戏画面中断超时',
    'lie_detector_active': '检测到测谎，巡逻已停止',
    'lie_confirm_unconfirmed': '测谎通过弹窗未能自动关闭，已安全停止巡逻',
    'character_immobile_alert': '角色疑似死亡或界面锁死无法行动，已紧急停止巡逻',
    'auto_resume_cancelled': '已取消自动恢复',
    'all_patrol_points_unreachable': '所有巡逻点均不可达',
    'empty_patrol_route': '巡逻路线为空',
    'status_sampling_failed': '连接或状态采样失败，已保护停止',
    'game_disconnected': '游戏掉线：与服务器连接发生错误，已停止巡逻',
}


def describe_reason(reason: str) -> str:
    return REASONS.get(reason, '运行报错' if reason.startswith('combat_error:') else reason)


def format_duration(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return '未知'
    total = int(round(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f'{hours}小时{minutes}分' if secs == 0 else f'{hours}小时{minutes}分{secs}秒'
    if minutes:
        return f'{minutes}分{secs}秒' if secs else f'{minutes}分'
    return f'{secs}秒'


def format_stop_summary(duration_s: float | None, reason: str,
                        lie_detectors: int = 0, recoveries: int = 0) -> str:
    return (f'挂机 {format_duration(duration_s)}，原因：{describe_reason(reason)}，'
            f'测谎 {int(lie_detectors)} 次，脱困 {int(recoveries)} 次')


def parse_url(value: str) -> tuple[str, str]:
    """Accept Bark's copied example URL; discard its sample body/query."""
    try:
        parsed = urlsplit(value.strip())
        key = parsed.path.strip('/').split('/')[0]
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or
                parsed.password or not re.fullmatch(r'[A-Za-z0-9_-]{8,256}', key) or
                any(c.isspace() for c in parsed.netloc)):
            raise ValueError
        _ = parsed.port
        return f'https://{parsed.netloc}', key
    except (ValueError, AttributeError, IndexError):
        raise ValueError('请粘贴 Bark 的 HTTPS 推送地址，格式：https://api.day.app/你的设备密钥/') from None


def validate_settings(values):
    if not isinstance(values, dict):
        raise ValueError('通知配置格式错误')
    result = {**DEFAULTS, **{k: values[k] for k in DEFAULTS if k in values}}
    if any(type(result[k]) is not bool for k in ('enabled', 'manual_stop')) or not isinstance(result['url'], str):
        raise ValueError('通知配置格式错误')
    result['url'] = result['url'].strip()
    if result['url']:
        base, key = parse_url(result['url'])
        result['url'] = f'{base}/{key}/'
    elif result['enabled']:
        raise ValueError('启用通知前请填写 Bark 推送地址')
    return result


def load_settings(path: Path):
    if not path.exists():
        return dict(DEFAULTS)
    try:
        return validate_settings(json.loads(path.read_text(encoding='utf-8')))
    except (ValueError, UnicodeError):
        raise ValueError('通知配置无法读取，请重新填写并保存') from None


def save_settings(path: Path, values):
    values = validate_settings(values)
    atomic_write(path, json.dumps(values, ensure_ascii=False, indent=2).encode('utf-8'))
    return values


class PushError(ValueError):
    def __init__(self, message, *, retryable=False):
        super().__init__(message)
        self.retryable = retryable


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def send_push(url, title, body):
    base, key = parse_url(url)
    payload = json.dumps({'device_key': key, 'title': title, 'body': body,
                          'group': 'MapleTool', 'sound': 'bell', 'level': 'active'},
                         ensure_ascii=False).encode('utf-8')
    request = Request(base + '/push', data=payload,
                      headers={'Content-Type': 'application/json; charset=utf-8'})
    try:
        with build_opener(NoRedirect()).open(request, timeout=3) as response:
            data = json.loads(response.read(65536))
    except HTTPError as exc:
        raise PushError(f'Bark 服务返回 HTTP {exc.code}', retryable=exc.code >= 500 or exc.code == 429) from None
    except (URLError, OSError):
        raise PushError('无法连接 Bark 服务，请检查网络', retryable=True) from None
    except (ValueError, UnicodeError):
        raise PushError('Bark 服务返回了无效响应') from None
    if not isinstance(data, dict) or data.get('code') != 200:
        # Never echo remote response bodies or exceptions containing the device key.
        code = data.get('code') if isinstance(data, dict) else None
        raise PushError('Bark 未接受通知，请检查推送地址和设备密钥',
                        retryable=type(code) is int and (code == 429 or code >= 500))


def is_manual(reason):
    # 主界面急停 is also used for failed sampling, so it must still alert.
    return (reason in ('user_stop', 'core_shutdown', 'auto_resume_cancelled', '关闭允许控制',
                       '关闭 MAPLETOOL', '控制台急停按钮', '桥接 /stop', '急停') or
            re.fullmatch(r'[A-Z0-9+_-]+ 急停', reason) is not None)


class BarkNotifier:
    def __init__(self, path: Path, *, outbox_dir: Path | None = None):
        self.path = path
        self.queue = Queue(maxsize=16)
        self._lock = threading.Lock()
        self._closed = False
        self._thread = None
        # Worker-owned state; episode numbers restart with each patrol session.
        self._recovery_episode = None
        self._fall_episode = None
        from src.common.bark_outbox import DisconnectOutbox
        target_outbox = Path(outbox_dir) if outbox_dir is not None else path.parent / 'bark-outbox'
        self.outbox = DisconnectOutbox(target_outbox, lambda: load_settings(self.path),
                                       lambda *args: send_push(*args))

    def start(self):
        """Resume saved disconnect alerts even before the next patrol session starts."""
        with self._lock:
            if not self._closed and self._thread is None:
                self._thread = threading.Thread(target=self._run, name='BarkNotifier', daemon=True)
                self._thread.start()

    def submit(self, event, *, character='', map_id=''):
        if event.get('kind') not in ('session_start', 'session_stop', 'recovery_started',
                'recovery_clue_merged', 'recovery_resumed', 'recovery_succeeded'):
            return
        # Copy only notification fields; never retain mutable combat state.
        payload = {k: event.get(k) for k in ('kind', 'reason', 'episode', 'primary',
                                             'duration_s', 'lie_detectors', 'recoveries', 'summary')}
        for key in ('clues', 'added'):
            payload[key] = tuple(event.get(key) or ())
        item = (payload, str(character), str(map_id), time.time())
        with self._lock:
            if self._closed:
                return
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name='BarkNotifier', daemon=True)
                self._thread.start()
            try:
                self.queue.put_nowait(item)
            except Full:
                log.warning('Bark 通知队列已满，本次通知跳过')

    def _run(self):
        next_retry = 0.
        while True:
            try:
                item = self.queue.get(timeout=.1)
            except Empty:
                if self._closed:
                    return
            else:
                try:
                    self._process(item)
                except PushError as exc:
                    log.warning('Bark 通知失败：%s', exc)
                except Exception:
                    log.warning('Bark 通知失败，请检查通知设置或网络')
                finally:
                    self.queue.task_done()
            if not self._closed and time.monotonic() >= next_retry:
                try:
                    self.outbox.retry_due()
                except Exception:
                    log.warning('Bark 待发通知处理失败，稍后重试；请检查配置目录是否可写')
                next_retry = time.monotonic()+1.

    def _process(self, item):
        event, character, map_id, occurred_at = item
        kind, episode = event['kind'], event['episode']
        if kind == 'session_start':
            self._recovery_episode = self._fall_episode = None
        elif kind == 'session_stop':
            reason = str(event.get('reason') or 'unknown')
            summary_line = ''
            if event.get('duration_s') is not None:
                summary_line = (f"挂机 {format_duration(event.get('duration_s'))} · "
                                f"测谎 {int(event.get('lie_detectors') or 0)} 次 · "
                                f"脱困 {int(event.get('recoveries') or 0)} 次")
            elif event.get('summary'):
                summary_line = str(event['summary'])
            try:
                # Move this episode's alert to its beginning. Other stops still notify.
                if not (reason == 'recovery_failed' and self._fall_episode is not None
                        and self._fall_episode == self._recovery_episode):
                    self._send_stop((reason, character, map_id, occurred_at, summary_line))
            finally:
                self._recovery_episode = self._fall_episode = None
        elif kind == 'recovery_succeeded':
            self._recovery_episode = None
        elif type(episode) is int:
            self._recovery_episode = episode
            fallen = (event.get('primary') == 'off_route' or 'off_route' in event['clues']
                      or 'off_route' in event['added'])
            if fallen and self._fall_episode != episode:
                cfg = load_settings(self.path)
                if cfg['enabled']:
                    self._send_message(cfg, 'MapleTool 跌落平台，开始恢复',
                                       '状态：检测到跌落平台，已开始自动恢复。',
                                       character, map_id, occurred_at)
                    # Mark only after accepted: disabled/failed pushes must not suppress a stop alert.
                    self._fall_episode = episode

    def _send_stop(self, item):
        cfg = load_settings(self.path)
        reason, character, map_id, stopped_at, *extra = item
        summary_line = str(extra[0]) if extra and extra[0] else ''
        if not cfg['enabled'] or reason == 'start_cancelled' or (not cfg['manual_stop'] and is_manual(reason)):
            return
        text = describe_reason(reason)
        headline = f'原因：{text}\n小结：{summary_line}' if summary_line else f'原因：{text}'
        if reason == 'game_disconnected':
            body = self._body(headline, character, map_id, stopped_at)
            try:
                self.outbox.enqueue('MapleTool 已停止巡逻', body, stopped_at)
            except OSError:
                log.warning('Bark 掉线通知持久保存失败，请检查磁盘；尝试直接发送')
                self._send_message(cfg, 'MapleTool 已停止巡逻', headline, character, map_id, stopped_at)
            return
        self._send_message(cfg, 'MapleTool 已停止巡逻', headline, character, map_id, stopped_at)

    @staticmethod
    def _body(text, character, map_id, occurred_at):
        return (f'{text}\n角色：{character or "未指定"}\n地图：{map_id or "未知"}\n'
                f'时间：{datetime.fromtimestamp(occurred_at, BEIJING):%Y-%m-%d %H:%M:%S}（北京时间）')

    def _send_message(self, cfg, title, text, character, map_id, occurred_at):
        body = self._body(text, character, map_id, occurred_at)
        for attempt in range(2):
            try:
                send_push(cfg['url'], title, body)
                log.info('Bark 通知已被服务接受：%s', title)
                return
            except PushError as exc:
                if not exc.retryable or attempt:
                    raise
                time.sleep(.5)

    def close(self, timeout=7):
        with self._lock:
            self._closed = True
            thread = self._thread
        if thread is not None:
            thread.join(timeout)
