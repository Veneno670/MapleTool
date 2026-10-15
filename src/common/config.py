"""YAML 配置加载：config/default.yaml 叠加可选的 config/local.yaml。"""

from __future__ import annotations

import copy
import hashlib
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
    config_dir=Path(config_dir)
    with (config_dir / "default.yaml").open(encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    local = config_dir / "local.yaml"
    local_raw=local.read_bytes() if local.is_file() else b''
    if local.is_file():
        cfg = deep_merge(cfg, yaml.safe_load(local_raw.decode('utf-8')) or {})
    revisions={'local':hashlib.sha256(local_raw).hexdigest()}
    selected=cfg.get('character',{}).get('name')
    if selected:
        from m7.character_profiles import CharacterProfiles
        profile_path=CharacterProfiles(config_dir.parent).path(selected)
        profile_raw=profile_path.read_bytes() if profile_path.exists() else b''
        profile=yaml.safe_load(profile_raw.decode('utf-8')) or {}
        if not isinstance(profile,dict):raise ValueError('角色配置必须是对象')
        revisions['profile']=hashlib.sha256(profile_raw).hexdigest()
        cfg=deep_merge(cfg,profile)
        cfg.setdefault('character',{})['name']=selected
    from src.common.skills import migrate_wz_skill, selected_skill, valid_range
    for skill in cfg.get('skills', {}).values():
        migrate_wz_skill(skill)
    if 'skills' in cfg:
        skill = selected_skill(cfg)
        if not valid_range(skill.get('range')):
            raise ValueError('主攻技能范围无效')
    if "physics" in cfg:
        derive_physics(cfg["physics"])
    cfg['_source_revisions']=revisions
    return cfg


def runtime_dir(cfg: dict) -> Path:
    path = Path(cfg["runtime"]["dir"])
    if not path.is_absolute():
        path = ROOT / path
    path.mkdir(parents=True, exist_ok=True)
    return path
