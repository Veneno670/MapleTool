"""客户端怪物动画时长（data/mobs/client-timing.json，由 tools.bundle_parser.mob_catalog 生成）。"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "data" / "mobs" / "client-timing.json"


@lru_cache(maxsize=4)
def load(path: str = str(DEFAULT_PATH)) -> dict:
    p = Path(path)
    return json.loads(p.read_text(encoding="utf-8"))["mobs"] if p.is_file() else {}


def regen_ms(mob_id: str, path: str = str(DEFAULT_PATH)) -> float:
    """出生动画（regen）总时长；目录里没有该怪物或时长未知时为 0。"""
    return float(load(path).get(str(mob_id), {}).get("regen_ms") or 0)
