"""扫荡静态计划缓存；执行游标不落盘，调用方须在会话锁外生成。"""
from dataclasses import asdict
import hashlib
import json
import math
import os
import re
from pathlib import Path
import tempfile
import threading

from src.combat.sites import load_spawns
from src.combat.sweep.route import SweepPoint
from src.combat.sweep.plan import SweepPlan, build_sweep_plan, build_sweep_route

CACHE_VERSION = 2
ROOT = Path(__file__).resolve().parents[3]
_PRUNE_LOCK = threading.Lock()


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     allow_nan=False).encode()).hexdigest()


def plan_signature(map_doc, graph, cfg, costs_digest='', hazards_digest=''):
    """地图、拓扑、技能、路线参数、成本和风险均参与失效判断。"""
    settings = {key: cfg.get(key, {}) for key in
                ('sweep', 'skills', 'motion', 'physics', 'combat', 'sites', 'costs', 'spawn')}
    # 规划代码变化不能继续使用旧算法生成的文件。
    combat = Path(__file__).resolve().parents[1]
    algorithm = hashlib.sha256(b''.join((combat/name).read_bytes()
        for name in ('sweep/route.py', 'sweep/plan.py', 'patrol/platform_plan.py', 'sweep/hazards.py', 'sweep/skills.py', 'sweep/motion.py', 'sweep/cache.py'))).hexdigest()
    algorithm += hashlib.sha256((combat.parent/'common/skills.py').read_bytes()).hexdigest()
    algorithm += hashlib.sha256((combat/'targeting.py').read_bytes()).hexdigest()
    return _digest([CACHE_VERSION, algorithm, map_doc, asdict(graph), settings,
                    costs_digest, hazards_digest])


def _read_plan(path, signature, graph):
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
        if payload['version'] != CACHE_VERSION or payload['signature'] != signature:
            return None
        data = payload['plan']
        for key in ('unreachable_groups', 'dropped', 'hazards', 'hazard_unavoidable', 'jump_segments', 'excluded_spawns'):
            if not isinstance(data.get(key, []), list) or any(not isinstance(v, dict) for v in data.get(key, [])):
                return None
        for key in ('effective_main', 'effective_total', 'effective_reachable', 'main_rate', 'e_max_retained'):
            value = data.get(key, 0.)
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                return None
        if any(type(data.get(key, False)) is not bool for key in ('main_coverage_met', 'backbone_calibrated',
                                                               'static_coverage_met', 'effective_coverage_met')):
            return None
        for key in ('covered_spawn_ids', 'required_spawn_ids', 'uncovered_spawn_ids'):
            if not isinstance(data.get(key), list) or any(type(v) not in (str, int) for v in data[key]):
                return None
        for key in ('main', 'tower'):
            data[key] = [SweepPoint(**p) for p in data[key]]
            if any(p.platform_id not in graph.platforms or not math.isfinite(p.x)
                   or not graph.platforms[p.platform_id].x_min <= p.x <= graph.platforms[p.platform_id].x_max
                   for p in data[key]):
                return None
        if not data['main'] or any(not math.isfinite(data[k]) or data[k] < 0
                                  for k in ('w_main', 'w_total', 'T_main', 'T_tower')):
            return None
        return SweepPlan(**data)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _save_plan(path, signature, plan):
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(dict(version=CACHE_VERSION, signature=signature, plan=asdict(plan)),
                         ensure_ascii=False, indent=2, allow_nan=False)
    # 每个生成线程独占临时文件，replace 保证读方只看到完整内容。
    name = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         suffix='.tmp', delete=False) as stream:
            name = stream.name
            stream.write(payload)
        os.replace(name, path)
    finally:
        if name and os.path.exists(name):
            os.unlink(name)


def _prune_cache(directory, current, limit):
    """仅清理当前目录内本模块命名的旧计划，保留本次使用的计划；0关闭。"""
    if limit <= 0:
        return
    with _PRUNE_LOCK:
        root, current = directory.resolve(), current.resolve()
        candidates = []
        for path in directory.glob('*.json'):
            try:
                if (not path.is_symlink() and path.resolve().parent == root
                        and re.fullmatch(r'[\w-]+-[0-9a-f]{12}\.json', path.name)):
                    candidates.append((path.stat().st_mtime_ns, path.name, path))
            except OSError:
                continue
        keep = {current}
        for _, _, path in sorted(candidates, reverse=True):
            if path.resolve() in keep:
                continue
            if len(keep) < limit:
                keep.add(path.resolve())
                continue
            try:
                path.unlink()
            except OSError:
                pass  # 其它生成线程或外部清理已移除，不影响内存里的执行计划。


def load_or_build_route(map_doc, graph, cfg, costs=None, directory=None, *,
                        rebuild=False, hazards_digest=''):
    """读取或生成路线，始终返回新的执行状态；rebuild 强制刷新静态计划。"""
    cost_digest = '' if costs is None else _digest(
        [costs.signature, costs.actions, costs.corrections])
    map_id = str(map_doc.get('map_id', map_doc.get('id', graph.map_id)))
    # 文件名前缀不接受路径分隔符；地图内容仍完整进入签名。
    map_id = ''.join(c for c in map_id if c.isalnum() or c in '-_') or 'unknown'
    directory = Path(directory or ROOT / '.runtime/combat/sweep_plans')
    store = None
    if cfg['sweep'].get('hazard_enabled', False):
        from src.combat.sweep.hazards import HazardStore
        store = HazardStore(map_id, directory.parent/'map_hazards')
        hazards_digest = _digest([hazards_digest, store.digest])
    signature = plan_signature(map_doc, graph, cfg, cost_digest, hazards_digest)
    path = directory / f'{map_id}-{signature[:12]}.json'
    plan = None if rebuild else _read_plan(path, signature, graph)
    hit = plan is not None
    spawns = load_spawns(map_doc, graph, cfg)
    if plan is None:
        plan = build_sweep_plan(spawns, graph, cfg, cost=costs)
        if store:
            store.adjust_plan(plan, spawns, graph, cfg)
            from src.combat.sweep.plan import refresh_plan_metrics
            refresh_plan_metrics(plan, spawns, graph, cfg, costs)
        plan.signature = signature
        _save_plan(path, signature, plan)
    route = build_sweep_route(spawns, graph, cfg, cost=costs, plan=plan)
    from src.combat.sweep.plan import _static_spawn_ids
    # 覆盖采样也必须在准备阶段完成，启动锁内只装载这些集合。
    main = _static_spawn_ids(spawns, {p.platform_id for p in route.main}, graph, cfg)
    route.tower_spawn_ids = _static_spawn_ids(spawns, {p.platform_id for p in route.tower}, graph, cfg)-main
    route.cache_hit, route.signature = hit, signature
    route.hazard_store = store
    _prune_cache(directory, path, int(cfg['sweep'].get('cache_max_files', 32)))
    return route
