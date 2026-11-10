"""按地图构造与实机相同配置的 MobDetector；支持评测时临时覆盖参数。"""
from __future__ import annotations

import copy
import json

import yaml

from src.common.config import ROOT, load_config
from src.perception.mobs import MobDetector

TEMPLATES = ROOT/'data'/'templates'/'mobs'


def map_mob_ids(map_id: str) -> list[str]:
    doc = json.loads((ROOT/'data'/'maps'/str(map_id)/'map.json').read_text(encoding='utf-8'))
    return sorted({str(life['id']).zfill(7) for life in doc.get('life', []) if life.get('type') == 'm'})


def detector_cfg(cfg=None, overrides=None) -> dict:
    """实机用的检测配置（perception.mobs + perception.exclude），再叠加 overrides。"""
    cfg = cfg or load_config()
    perception = cfg.get('perception', {})
    result = {**copy.deepcopy(perception.get('mobs', {})), 'exclude': copy.deepcopy(perception.get('exclude', []))}
    for key, value in (overrides or {}).items():
        set_path(result, key, value)
    return result


def set_path(target: dict, dotted: str, value) -> None:
    keys = dotted.split('.')
    for key in keys[:-1]:
        target = target.setdefault(key, {})
    target[keys[-1]] = value


def parse_overrides(items) -> dict:
    """命令行 ``key=value``（value 按 YAML 解析，如 match_threshold=0.8、part_grid_by_id.1210102=[4,3]）。"""
    result = {}
    for item in items or ():
        key, sep, raw = item.partition('=')
        if not sep or not key.strip():
            raise ValueError(f'覆盖参数格式应为 key=value: {item!r}')
        result[key.strip()] = yaml.safe_load(raw)
    return result


def relaxed_cfg(cfg: dict) -> dict:
    """标注提示用的宽松门限：多给候选，让人工更容易发现漏检；不用于评测。

    11-09 试过只放宽匹配分/可见比例，几乎不多出候选（卡在局部像素核验）；
    这一档会把背包图标等也提出来，标注页可按 H 隐藏。"""
    relaxed = copy.deepcopy(cfg)
    relaxed.update({'match_threshold': .7, 'coarse_threshold': .6, 'part_probe_fraction': .5,
                    'part_pixel_tolerance': 28, 'part_seed_tolerance': 6, 'visible_pixel_tolerance': 56,
                    'part_support_fraction': .6,
                    'min_visible_fraction': float(cfg.get('min_visible_fraction', .6)) * .6,
                    'part_visible_fraction': float(cfg.get('part_visible_fraction', .12)) * .6,
                    'max_candidates': int(cfg.get('max_candidates', 12)) * 3})
    relaxed['min_visible_fraction_by_id'] = {k: float(v)*.6 for k, v in cfg.get('min_visible_fraction_by_id', {}).items()}
    return relaxed


class DetectorCache:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self._cache = {}

    def get(self, mob_ids) -> MobDetector:
        key = tuple(sorted(mob_ids))
        if key not in self._cache:
            detector = MobDetector(TEMPLATES, key, self.cfg)
            if detector.last_error:
                raise RuntimeError(f'怪物模板加载失败 {key}: {detector.last_error}')
            self._cache[key] = detector
        return self._cache[key]
