"""性能档位：按电脑配置降低各识别环节的频率，保证工具和游戏都跑得动。

档位只改「多久算一次」和「留证采集开不开」，不改识别内容（模板、门限、动作集都一样）。
1 档不覆盖任何配置，等于 default.yaml / local.yaml 原样；2~5 档在配置加载的最后套用下表，
同名项以档位为准。选择保存在 config/local.yaml 的 performance.tier（跟随这台电脑），重启后生效。

各档数值是按 11-10 本机（9800X3D + Arc B580）实测耗时折算的起点，还没有在低配机器上逐档实测。
"""
from __future__ import annotations

import copy

YOLO_DEVICES = ('auto', 'cuda', 'xpu', 'cpu')

# (配置路径, 界面上的名称, 单位)；界面的档位表按这个顺序列出
RATE_FIELDS = (
    (('perception', 'fps'), '怪物识别', '次/秒'),
    (('perception', 'tracking_fps'), '人物识别与跟踪', '次/秒'),
    (('vision', 'fps'), '小地图定位', '次/秒'),
    (('preview', 'fps'), '界面预览', '帧/秒'),
)

_OFF = False
TIERS = (
    {'id': 1, 'name': '最高', 'hint': '当前默认。台式机高端处理器',
     'collect': '全部开启', 'overrides': {}},
    {'id': 2, 'name': '高', 'hint': '近几年的 6 核以上处理器',
     'collect': '全部开启',
     'overrides': {'perception': {'fps': 10, 'tracking_fps': 24}, 'vision': {'fps': 26}, 'preview': {'fps': 12}}},
    {'id': 3, 'name': '中', 'hint': '4 核 8 线程台式机，或较新的笔记本',
     'collect': '关刷新点连续帧、评测集存帧',
     'overrides': {'perception': {'fps': 8, 'tracking_fps': 20}, 'vision': {'fps': 22}, 'preview': {'fps': 10},
                   'diagnostics': {'spawn_capture': {'enabled': _OFF}, 'mob_eval_frames': {'enabled': _OFF}}}},
    {'id': 4, 'name': '低', 'hint': '老款 4 核笔记本，如 i7-7700HQ',
     'collect': '只留异常录像、小地图留证',
     'overrides': {'perception': {'fps': 6, 'tracking_fps': 15}, 'vision': {'fps': 18}, 'preview': {'fps': 6},
                   'diagnostics': {'mob_tracks': _OFF, 'spawn_capture': {'enabled': _OFF},
                                   'mob_eval_frames': {'enabled': _OFF}, 'hp_bar_evidence': {'enabled': _OFF},
                                   'motion_video': {'fps': 5}}}},
    {'id': 5, 'name': '最低', 'hint': '勉强能跑游戏的机器；出手会明显变慢',
     'collect': '只留异常录像（3 帧/秒）',
     'overrides': {'perception': {'fps': 5, 'tracking_fps': 12}, 'vision': {'fps': 15}, 'preview': {'fps': 4},
                   'diagnostics': {'mob_tracks': _OFF, 'spawn_capture': {'enabled': _OFF},
                                   'mob_eval_frames': {'enabled': _OFF}, 'hp_bar_evidence': {'enabled': _OFF},
                                   # 异常录像的开关归「配置」页管（会存进角色配置）：档位只降它的帧率，不替用户关
                                   'minimap_evidence': {'enabled': _OFF}, 'motion_video': {'fps': 3}}}},
)
_BY_ID = {tier['id']: tier for tier in TIERS}


def tier_id(cfg) -> int:
    """配置里选的档位；没写按 1 档。写了不认识的值直接报错，不悄悄当成别的档。"""
    value = (cfg.get('performance') or {}).get('tier', 1)
    if isinstance(value, bool) or not isinstance(value, int) or value not in _BY_ID:
        raise ValueError(f'performance.tier 只能是 1~{len(TIERS)} 的整数，当前为 {value!r}')
    return value


def _merge(target, overrides):
    for key, value in overrides.items():
        if isinstance(value, dict):
            node = target.get(key)
            if not isinstance(node, dict):
                node = target[key] = {}
            _merge(node, value)
        else:
            target[key] = value


def apply_tier(cfg) -> int:
    """把所选档位的覆盖项写进 cfg（就地修改），返回档位。1 档什么都不改。"""
    chosen = tier_id(cfg)
    _merge(cfg, copy.deepcopy(_BY_ID[chosen]['overrides']))
    return chosen


def _lookup(cfg, path, default=None):
    node = cfg
    for part in path:
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def tier_table(base_cfg):
    """界面用：每档一行 {id, name, hint, collect, rates: [数值…]}。

    base_cfg 是当前生效的配置；1 档的数值取 1 档下的真实配置（即不套用任何档位时的值）。
    传进来的配置如果已经套用了别的档位，1 档那一行用 default_rates 兜底。
    """
    rows = []
    for tier in TIERS:
        rates = []
        for path, _, _ in RATE_FIELDS:
            value = _lookup(tier['overrides'], path)
            if value is None and tier_id(base_cfg) == 1:
                value = _lookup(base_cfg, path)
            if value is None:
                value = DEFAULT_RATES[path]
            rates.append(value)
        rows.append({'id': tier['id'], 'name': tier['name'], 'hint': tier['hint'],
                     'collect': tier['collect'], 'rates': rates})
    return rows


# 1 档（不覆盖）时 default.yaml 的数值；只在界面拿不到未套用档位的配置时用来显示
DEFAULT_RATES = {('perception', 'fps'): 12, ('perception', 'tracking_fps'): 30,
                 ('vision', 'fps'): 30, ('preview', 'fps'): 15}


def yolo_device(cfg) -> str:
    """测谎 YOLO 用哪块显卡：auto（有英伟达用英伟达，否则 Intel，再否则处理器）/ cuda / xpu / cpu。"""
    value = str((cfg.get('anticheat') or {}).get('yolo_device', 'auto') or 'auto').lower()
    if value not in YOLO_DEVICES:
        raise ValueError(f'anticheat.yolo_device 只能是 {" / ".join(YOLO_DEVICES)}，当前为 {value!r}')
    return value
