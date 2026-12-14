"""角色档案与公共基础工具：北京时间、深合并、原子写入、角色路径校验。配置加载、感知与 UI 共用，不依赖 Qt。"""
import copy
from datetime import timedelta, timezone
import os
from pathlib import Path
import tempfile

BEIJING = timezone(timedelta(hours=8), 'Asia/Shanghai')


def character_name(value):
    if not isinstance(value,str) or not 1<=len(value.strip())<=32:
        raise ValueError('角色名称须为1–32个字符')
    value=value.strip()
    reserved={'CON','PRN','AUX','NUL',*(f'COM{i}' for i in range(1,10)),*(f'LPT{i}' for i in range(1,10))}
    if (any(c in value for c in '<>:"/\\|?*') or any(ord(c)<32 for c in value)
            or value.endswith(('.', ' ')) or value.split('.')[0].upper() in reserved):
        raise ValueError('角色名称包含无效文件名字符')
    return value


def deep_merge(base, extra):
    result = copy.deepcopy(base) if isinstance(base, dict) else {}
    for key, value in (extra or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


merge = deep_merge


def atomic_write(path,payload):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    temporary=None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
            temporary=Path(f.name); f.write(payload); f.flush(); os.fsync(f.fileno())
        os.replace(temporary,path)
    finally:
        if temporary and temporary.exists():temporary.unlink()


def profile_path(root,name):
    """``<root>/config/characters/<name>.yaml``，拒绝越界路径。"""
    directory=(Path(root).resolve()/'config/characters').resolve()
    path=(directory/(character_name(name)+'.yaml')).resolve()
    if not path.is_relative_to(directory):raise ValueError('角色配置路径越界')
    return path
