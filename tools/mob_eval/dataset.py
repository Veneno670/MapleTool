"""评测集读写：每帧 ``<name>.png`` + ``<name>.json``。

标注 JSON::

    {"name", "source", "map_id", "mob_ids": [...], "reviewed": bool, "tags": [...],
     "labels": [{"mob_id", "bbox": [x, y, w, h], "state": "alive"|"dead",
                 "ignore": bool, "tags": [...], "from": "pred"|"hint"|"manual", "score"?}],
     "hints": [... 宽松门限下的额外候选，只供标注参考，不参与评测 ...]}

bbox 用屏幕坐标 XYWH，和 MobDetection.bbox 一致（模板整身框，半出屏时可越界）。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re

from src.common.config import ROOT

DEFAULT_ROOT = ROOT/'.runtime'/'datasets'/'mob_eval'
NAME_RE = re.compile(r'^[\w.-]+$')

# 单只怪的情况（标注页快捷键见 annotate.html）
LABEL_TAGS = {'occluded': '遮挡', 'flash': '受击闪白', 'frozen': '冰冻', 'clipped': '半出屏', 'overlap': '叠怪'}
# 整帧的情况
FRAME_TAGS = {'effects': '技能特效/飘字', 'players': '其他玩家', 'window': '游戏窗口遮挡',
              'empty_bg': '空图背景', 'dark': '过图/暗屏'}


def frames_dir(root=DEFAULT_ROOT) -> Path:
    return Path(root)/'frames'


def valid_name(name: str) -> bool:
    return bool(NAME_RE.match(name or '')) and not name.startswith('.')


def list_names(root=DEFAULT_ROOT) -> list[str]:
    directory = frames_dir(root)
    if not directory.is_dir():
        return []
    return sorted(p.stem for p in directory.glob('*.json') if (p.with_suffix('.png')).is_file())


def load(name: str, root=DEFAULT_ROOT) -> dict:
    if not valid_name(name):
        raise ValueError(f'帧名不合法: {name!r}')
    return json.loads((frames_dir(root)/f'{name}.json').read_text(encoding='utf-8'))


def save(doc: dict, root=DEFAULT_ROOT) -> None:
    name = doc['name']
    if not valid_name(name):
        raise ValueError(f'帧名不合法: {name!r}')
    path = frames_dir(root)/f'{name}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding='utf-8')
    os.replace(tmp, path)


def image_path(name: str, root=DEFAULT_ROOT) -> Path:
    if not valid_name(name):
        raise ValueError(f'帧名不合法: {name!r}')
    return frames_dir(root)/f'{name}.png'


def clean_label(raw: dict) -> dict:
    """标注页提交的标签：只留已知字段，校验数值。"""
    bbox = [float(v) for v in raw['bbox']]
    if len(bbox) != 4 or bbox[2] <= 0 or bbox[3] <= 0:
        raise ValueError('bbox 必须是正宽高的 XYWH')
    state = raw.get('state', 'alive')
    if state not in ('alive', 'dead'):
        raise ValueError('state 只能是 alive / dead')
    label = {'mob_id': str(raw['mob_id']), 'bbox': [round(v, 1) for v in bbox], 'state': state,
             'ignore': bool(raw.get('ignore', False)),
             'tags': sorted({str(t) for t in raw.get('tags', []) if t in LABEL_TAGS}),
             'from': str(raw.get('from', 'manual'))}
    if raw.get('score') is not None:
        label['score'] = float(raw['score'])
    return label
