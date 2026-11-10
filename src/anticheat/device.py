"""测谎 YOLO 的运行设备：探测本机有哪些可用，按配置选定后交给跟踪器。

跟踪器（照原版移植）只认环境变量 LIE_YOLO_DEVICE，这里把配置里的选择换成它，不改跟踪器本身。
"""
from __future__ import annotations

import logging
import os

log = logging.getLogger(__name__)
LABELS = {'auto': '自动', 'cuda': '英伟达显卡（CUDA）', 'xpu': 'Intel 显卡（XPU）', 'cpu': '处理器（CPU）'}


def probe():
    """本机各设备是否可用：{'cuda': (可用, 说明), 'xpu': (…), 'cpu': (True, '')}。导入 torch 失败时显卡都不可用。"""
    result = {'cpu': (True, '')}
    try:
        import torch
    except Exception as exc:     # 没装 torch 或装坏了：测谎本身也跑不了，这里只负责如实报告
        return {**result, 'cuda': (False, f'torch 不可用：{exc}'), 'xpu': (False, f'torch 不可用：{exc}')}
    try:
        if torch.cuda.is_available():
            result['cuda'] = (True, torch.cuda.get_device_name(0))
        else:
            built = getattr(torch.version, 'cuda', None)
            result['cuda'] = (False, '没有检测到英伟达显卡' if built else '当前安装的 torch 不带 CUDA，需要换成 CUDA 版')
    except Exception as exc:
        result['cuda'] = (False, str(exc))
    try:
        xpu = getattr(torch, 'xpu', None)
        if xpu is not None and xpu.is_available():
            result['xpu'] = (True, xpu.get_device_name(0))
        else:
            result['xpu'] = (False, '没有检测到可用的 Intel 显卡' if xpu is not None else '当前安装的 torch 不带 XPU')
    except Exception as exc:
        result['xpu'] = (False, str(exc))
    return result


def auto_choice(available):
    """自动时实际会用哪个（与跟踪器内部的顺序一致）。"""
    for name in ('cuda', 'xpu'):
        if available.get(name, (False, ''))[0]:
            return name
    return 'cpu'


def select(requested, *, probe_fn=probe, environ=os.environ):
    """按配置设置 LIE_YOLO_DEVICE，返回 (实际设备, 提示)。

    auto：不动环境变量，由跟踪器自己选。指定的设备不可用时退回自动并给出提示——
    宁可换个设备跑，也不能让测谎因为设备名不对而起不来。
    """
    requested = str(requested or 'auto').lower()
    if requested == 'auto':
        return 'auto', ''
    available = probe_fn()
    ok, detail = available.get(requested, (False, '未知设备'))
    if not ok:
        fallback = auto_choice(available)
        message = f'测谎 YOLO 指定用{LABELS.get(requested, requested)}，但不可用（{detail}），已改用{LABELS[fallback]}'
        log.warning(message)
        environ.pop('LIE_YOLO_DEVICE', None)
        return fallback, message
    environ['LIE_YOLO_DEVICE'] = 'cuda:0' if requested == 'cuda' else requested
    log.info('测谎 YOLO 使用%s%s', LABELS[requested], f'：{detail}' if detail else '')
    return requested, ''
