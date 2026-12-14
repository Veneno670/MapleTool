"""运行时文件（截图、实验、日志）总量上限：超出时按修改时间删除最旧文件。"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

# 参与清理的子目录；logs 由 LogRetention 统一带保护管理，避免并发争抢删除
MANAGED_SUBDIRS = ("shots", "experiments")


class StorageManager:
    def __init__(self, root: Path, limit_bytes: int):
        self.root = Path(root)
        self.limit_bytes = int(limit_bytes)
        self._lock = threading.Lock()
        self._usage_lock = threading.Lock()
        self._cached_usage: int | None = None
        self._usage_checked_at = float('-inf')
        self._usage_refreshing = False

    def _files(self) -> list[tuple[float, int, Path]]:
        items = []
        for sub in MANAGED_SUBDIRS:
            base = self.root / sub
            if not base.is_dir():
                continue
            for path in base.rglob("*"):
                if path.is_file():
                    st = path.stat()
                    items.append((st.st_mtime, st.st_size, path))
        return items

    def usage_bytes(self) -> int:
        return sum(size for _, size, _ in self._files())

    def cached_usage_bytes(self, refresh_s: float = 5.) -> int | None:
        """状态页只读缓存；磁盘遍历由单个后台线程执行，首次统计完成前为未知。"""
        with self._usage_lock:
            if not self._usage_refreshing and time.monotonic() - self._usage_checked_at >= refresh_s:
                self._usage_refreshing = True
                threading.Thread(target=self._refresh_usage, name='StorageUsage', daemon=True).start()
            return self._cached_usage

    def _refresh_usage(self) -> None:
        try:
            usage = self.usage_bytes()
        except OSError:
            log.exception('磁盘占用统计失败，保留上次统计值')
        else:
            with self._usage_lock:
                self._cached_usage = usage
        finally:
            with self._usage_lock:
                self._usage_checked_at = time.monotonic()
                self._usage_refreshing = False

    def prune(self) -> int:
        """删除最旧文件直到总量不超过上限，返回删除的文件数。"""
        with self._lock:
            files = sorted(self._files())
            total = sum(size for _, size, _ in files)
            removed = 0
            for _, size, path in files:
                if total <= self.limit_bytes:
                    break
                try:
                    path.unlink()
                except OSError as exc:  # 被占用的日志文件等
                    log.debug("prune skip %s: %s", path, exc)
                    continue
                total -= size
                removed += 1
            for sub in MANAGED_SUBDIRS:  # 清掉空目录
                base = self.root / sub
                if base.is_dir():
                    for d in sorted(base.rglob("*"), reverse=True):
                        if d.is_dir() and not any(d.iterdir()):
                            d.rmdir()
            if removed:
                log.info("storage prune: removed %d files, usage %.1f MB", removed, total / 2**20)
            return removed
