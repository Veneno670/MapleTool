"""YAML 配置加载：config/default.yaml 叠加可选的 config/local.yaml。"""

from __future__ import annotations

import copy
import hashlib
import json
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


DEFAULT_PHYSICS_SNAPSHOT = "data/physics/client-20261022.json"
# 客户端 Physics.wzjson 字段 → physics 配置键；这些键总是由快照覆盖，配置里手写无效。
CLIENT_PHYSICS_KEYS = {"walkSpeed": "base_walk_speed", "jumpSpeed": "jump_speed",
                       "gravityAcc": "gravity", "fallSpeed": "terminal_fall",
                       "walkForce": "walk_force", "walkDrag": "walk_drag",
                       "floatDrag2": "float_drag", "floatCoefficient": "float_coefficient"}


def derive_physics(phys: dict) -> dict:
    """从客户端快照填入运动常量；walk_speed = walkSpeed × 移动速度%，jump_vy0 = -jumpSpeed × 跳跃力%。"""
    snapshot = Path(phys.get("client_snapshot") or DEFAULT_PHYSICS_SNAPSHOT)
    values = json.loads((snapshot if snapshot.is_absolute() else ROOT / snapshot)
                        .read_text(encoding="utf-8-sig"))["values"]
    phys.update({key: float(values[field]) for field, key in CLIENT_PHYSICS_KEYS.items()})
    phys["walk_speed"] = phys["base_walk_speed"] * float(phys.get("speed_percent", 100)) / 100.0
    phys["jump_vy0"] = -phys["jump_speed"] * float(phys.get("jump_percent", 100)) / 100.0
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
        from src.common.profiles import profile_path
        path=profile_path(config_dir.parent,selected)
        profile_raw=path.read_bytes() if path.exists() else b''
        profile=yaml.safe_load(profile_raw.decode('utf-8')) or {}
        if not isinstance(profile,dict):raise ValueError('角色配置必须是对象')
        revisions['profile']=hashlib.sha256(profile_raw).hexdigest()
        cfg=deep_merge(cfg,profile)
        cfg.setdefault('character',{})['name']=selected
    # 性能档位（config/local.yaml 的 performance.tier）：2~5 档在这里覆盖各识别环节的频率，1 档不改
    from src.common.performance import apply_tier, yolo_device
    apply_tier(cfg)
    yolo_device(cfg)        # 只校验取值，写错在启动时就报出来
    # 旧配置里的 localization.backend 已无作用（只剩新版识别），读取时丢弃。
    cfg.get('localization', {}).pop('backend', None)
    from src.common.skills import attack_bounds, migrate_wz_skill, selected_skill, valid_range
    for skill in cfg.get('skills', {}).values():
        migrate_wz_skill(skill)
    if 'skills' in cfg:
        skill = selected_skill(cfg)
        if not valid_range(skill.get('range')):
            raise ValueError('主攻技能范围无效')
        attack_bounds(skill)        # 梯形范围（taper）无效时启动即报错，不等到第一次判定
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
