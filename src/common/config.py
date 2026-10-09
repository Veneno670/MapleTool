"""YAML 配置加载：config/default.yaml 叠加可选的 config/local.yaml。"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = ROOT / "config"


def deep_merge(base: dict, override: dict) -> dict:
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def derive_physics(phys: dict) -> dict:
    """walk_speed = 基础走速 × 移动速度%；jump_vy0 = 基础起跳速度 × 跳跃力%。"""
    if "speed_percent" in phys:
        phys["walk_speed"] = phys["base_walk_speed"] * phys["speed_percent"] / 100.0
    if "jump_percent" in phys:
        phys["jump_vy0"] = phys["base_jump_vy0"] * phys["jump_percent"] / 100.0
    return phys


def load_config(config_dir: Path = CONFIG_DIR) -> dict[str, Any]:
    with (config_dir / "default.yaml").open(encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    local = config_dir / "local.yaml"
    if local.is_file():
        with local.open(encoding="utf-8") as f:
            cfg = deep_merge(cfg, yaml.safe_load(f) or {})
    if "physics" in cfg:
        derive_physics(cfg["physics"])
    return cfg


def runtime_dir(cfg: dict) -> Path:
    path = Path(cfg["runtime"]["dir"])
    if not path.is_absolute():
        path = ROOT / path
    path.mkdir(parents=True, exist_ok=True)
    return path
