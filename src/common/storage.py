"""运行时文件（截图、实验、日志）总量上限：超出时按修改时间删除最旧文件。"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

log = logging.getLogger(__name__)

# 参与清理的子目录；bridge.json 等根目录文件不清理
MANAGED_SUBDIRS = ("shots", "experiments", "logs")


class StorageManager:
    def __init__(self, root: Path, limit_bytes: int):
        self.root = Path(root)
        self.limit_bytes = int(limit_bytes)
        self._lock = threading.Lock()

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
