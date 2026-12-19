"""Bound runtime logs, including long-running sessions, on a background worker."""
from __future__ import annotations

import atexit
import json
import logging
import math
import os
from pathlib import Path
import shutil
import threading
import time

log = logging.getLogger(__name__)


class LogRetention:
    SUBDIRS = ('run_logs', 'logs', 'combat')

    def __init__(self, runtime, *, limit_bytes=12 * 2**30, min_free_bytes=5 * 2**30,
                 headroom_bytes=None, interval_s=30., active_directory=None):
        self.runtime = Path(runtime).resolve()
        self.limit_bytes = int(limit_bytes)
        self.min_free_bytes = int(min_free_bytes)
        self.headroom_bytes = None if headroom_bytes is None else int(headroom_bytes)
        self.interval_s = float(interval_s)
        if (self.limit_bytes < 0 or self.min_free_bytes < 0
                or (self.headroom_bytes is not None and self.headroom_bytes < 0)
                or not math.isfinite(self.interval_s) or self.interval_s <= 0):
            raise ValueError('日志容量与磁盘预留必须非负，清理周期必须为正数')
        self.active = Path(active_directory).resolve() if active_directory else None
        self._halt = threading.Event()
        self._lock = threading.Lock()
        self._thread = None
        self._status = {'limit_bytes': self.limit_bytes, 'min_free_bytes': self.min_free_bytes,
                        'usage_bytes': None, 'free_bytes': None, 'removed_files': 0,
                        'removed_bytes': 0, 'pressure': False, 'last_error': '', 'checked_at': None}

    @classmethod
    def from_config(cls, runtime, cfg=None, **kwargs):
        cfg = (cfg or {}).get('diagnostics', {})
        return cls(runtime, limit_bytes=int(float(cfg.get('storage_limit_gb', 8)) * 2**30),
                   min_free_bytes=int(float(cfg.get('min_free_disk_gb', 5)) * 2**30),
                   interval_s=cfg.get('cleanup_interval_s', 30), **kwargs)

    def status(self):
        # The worker publishes a new dictionary after each pass; UI never waits for disk traversal.
        return dict(self._status)

    def _files(self):
        result = []
        for name in self.SUBDIRS:
            base = self.runtime / name
            if base.is_symlink() or not base.is_dir() or base.resolve() != base:
                continue
            for directory, dirs, names in os.walk(base, followlinks=False):
                parent = Path(directory)
                dirs[:] = [d for d in dirs if not (parent / d).is_symlink()
                           and (parent / d).resolve() == parent / d]
                for name in names:
                    path = parent / name
                    if path.is_symlink() or path.resolve() != path:
                        continue
                    try:
                        stat = path.stat()
                    except FileNotFoundError:
                        continue
                    result.append((stat.st_mtime, stat.st_size, path))
        return result

    def _reconcile(self, pending):
        """A stopped worker may have unlinked the payload but not published its counter."""
        data = json.loads(pending.read_text(encoding='utf-8'))
        name = data['last_removed']
        if not name or Path(name).name != name or pending.is_symlink():
            raise ValueError('无效的待确认日志清理记录')
        try:
            (pending.parent / name).lstat()
        except FileNotFoundError:
            pending.replace(pending.with_name('retention.json'))
        else:
            pending.unlink()

    def _remove_record(self, path, size):
        directory, filename = path.parent, path.name
        marker = directory / 'retention.json'
        if marker.is_symlink():
            raise OSError('retention.json 不允许为链接')
        try:
            data = json.loads(marker.read_text(encoding='utf-8'))
            if not isinstance(data, dict):
                raise ValueError('retention.json 格式非字典')
        except FileNotFoundError:
            data = {}
        except (ValueError, TypeError) as exc:
            log.warning('检测到损坏的 %s，重置计数继续清理：%s', marker, exc)
            data = {}
        data.update(removed_files=data.get('removed_files', 0) + 1,
                    removed_bytes=data.get('removed_bytes', 0) + size,
                    last_removed=filename, updated_at=time.time())
        temporary = directory / 'retention.tmp'
        if temporary.is_symlink():
            raise OSError('retention.tmp 不允许为链接')
        temporary.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        try:
            path.unlink()
        except OSError:
            temporary.unlink(missing_ok=True)
            raise
        return temporary

    def prune(self):
        with self._lock:
            state = dict(self._status, last_error='', checked_at=time.time())
            removed = 0
            try:
                files = self._files()
                pending = [p for _, _, p in files if p.name == 'retention.tmp'
                           and p.is_relative_to(self.runtime / 'run_logs')]
                if pending:
                    for marker in pending:
                        try:
                            self._reconcile(marker)
                        except (ValueError, KeyError, TypeError) as exc:
                            state['last_error'] = f'清理损坏的临时记录 {marker.name}：{exc}'
                            log.warning('检测到损坏的日志清理临时文件 %s，自动移除：%s', marker, exc)
                            try:
                                marker.unlink(missing_ok=True)
                            except OSError as unlink_exc:
                                state['last_error'] = str(unlink_exc)
                        except OSError as exc:
                            state['last_error'] = str(exc)
                    files = self._files()
                total = sum(size for _, size, _ in files)
                free = shutil.disk_usage(self.runtime).free
                protected = {self.runtime / 'logs' / 'console.log'}
                protected.update(path for _, _, path in files
                                 if path.is_relative_to(self.runtime / 'run_logs')
                                 and path.name in ('manifest.json', 'retention.json', 'retention.tmp'))
                if self.active is not None:
                    protected.update(path for _, _, path in files if path.parent == self.active
                                     and (path.name in ('manifest.json', 'retention.json', 'retention.tmp', 'faults.log')
                                          or path.name.startswith(('console.log', 'stdio.log'))))
                    records = [path for _, _, path in files if path.parent == self.active
                               and path.name.startswith('records-') and path.suffix == '.jsonl']
                    if records:
                        protected.add(max(records))
                combat = [path for _, _, path in files if path.parent == self.runtime / 'combat']
                if combat:
                    def segment_order(path):
                        base, marker, number = path.stem.rpartition('-part')
                        return (base, int(number)) if marker and number.isdigit() else (path.stem, 0)
                    protected.add(max(combat, key=segment_order))
                # Previous runs first, then shared log backups, then closed segments in this run.
                files.sort(key=lambda row: (2 if self.active and row[2].parent == self.active
                                            else 0 if row[2].is_relative_to(self.runtime / 'run_logs') else 1,
                                            row[0], str(row[2])))
                # 触发清理时预留 headroom（默认 8% 容量余量与 5% 磁盘空闲余量滞回缓冲），避免贴线时反复触发微删
                need_prune = total > self.limit_bytes or free < self.min_free_bytes
                headroom = (max(0, int(self.limit_bytes * 0.08)) if self.headroom_bytes is None
                            else min(self.limit_bytes, self.headroom_bytes))
                target_limit = max(0, self.limit_bytes - headroom) if total > self.limit_bytes else self.limit_bytes
                target_free = int(self.min_free_bytes * 1.05) if free < self.min_free_bytes else self.min_free_bytes
                for _, size, path in (files if need_prune else ()):
                    if self._halt.is_set():
                        return removed
                    if total <= target_limit and free >= target_free:
                        break
                    if path in protected:
                        continue
                    try:
                        # Recheck containment immediately before deletion; never follow a link.
                        if path.is_symlink() or path.resolve() != path or not path.is_relative_to(self.runtime):
                            continue
                        temporary = None
                        if path.is_relative_to(self.runtime / 'run_logs'):
                            temporary = self._remove_record(path, size)
                        else:
                            path.unlink()
                    except OSError as exc:
                        state['last_error'] = str(exc)
                        continue
                    removed += 1
                    total -= size
                    free += size
                    state['removed_files'] += 1
                    state['removed_bytes'] += size
                    if temporary is not None:
                        try:
                            temporary.replace(path.parent / 'retention.json')
                        except OSError as exc:
                            state['last_error'] = str(exc)
                # Remove the small metadata of runs whose payload was fully reclaimed.
                run_root = self.runtime / 'run_logs'
                if run_root.is_dir() and not run_root.is_symlink() and run_root.resolve() == run_root:
                    for directory in run_root.iterdir():
                        if self._halt.is_set():
                            return removed
                        if (not directory.is_dir() or directory.is_symlink() or directory.resolve() != directory
                                or directory == self.active):
                            continue
                        try:
                            children = list(directory.iterdir())
                            if children and all(p.name in ('manifest.json', 'retention.json', 'retention.tmp')
                                                and p.is_file() and not p.is_symlink() for p in children):
                                for path in children:
                                    path.unlink()
                                directory.rmdir()
                        except OSError as exc:
                            state['last_error'] = str(exc)
                # Recalculate actual usage: metadata updates and concurrent writers also count.
                state['usage_bytes'] = sum(size for _, size, _ in self._files())
                state['free_bytes'] = shutil.disk_usage(self.runtime).free
                state['pressure'] = (state['usage_bytes'] > self.limit_bytes or
                                     state['free_bytes'] < self.min_free_bytes)
            except Exception as exc:
                state.update(last_error=str(exc), pressure=True)
            previous = self._status
            self._status = state
            if removed:
                log.warning('日志容量清理：删除 %d 个旧文件，释放 %.1f MiB',
                            removed, (state['removed_bytes']-previous['removed_bytes'])/2**20)
            if state['pressure'] and not previous['pressure']:
                log.error('日志存储空间不足或活动文件无法清理：%s', state)
            return removed

    def start(self):
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name='LogRetention', daemon=True)
        self._thread.start()
        atexit.register(self.close)

    def _run(self):
        while not self._halt.is_set():
            self.prune()
            self._halt.wait(self.interval_s)

    def close(self):
        self._halt.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=3.)
