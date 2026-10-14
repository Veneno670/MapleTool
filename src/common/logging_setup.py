from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path


def setup_logging(runtime: Path, level: int = logging.INFO) -> None:
    log_dir = runtime / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    file_handler = logging.handlers.RotatingFileHandler(
        log_dir / "console.log", maxBytes=20 * 2**20, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(level)
    handlers = [file_handler]
    if sys.stderr is not None:
        stream = logging.StreamHandler()
        stream.setFormatter(fmt)
        handlers.append(stream)
    root.handlers[:] = handlers
