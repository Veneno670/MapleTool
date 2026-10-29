"""只读地图数据预生成扫荡计划；支持未导入的 Bundle 地图和七图批量评估。"""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.common.config import load_config
from src.combat.costs import CostModel
from src.combat.sites import load_spawns
from src.combat.sweep.cache import load_or_build_route
from src.topology.builder import Physics, BuildParams
from src.topology.cache import load_or_build

EVALUATION_MAPS = ('100040000', '101010100', '102010000', '103000101',
                   '104040000', '104040001', '105040300')


def bundle_document(assets, mid):
    from src.mapimport.importer import flatten_footholds, _num
    data = assets.load_map(mid)
    return {'map_id': mid, 'info': data.get('info', {}),
            'footholds': flatten_footholds(data['foothold']),
            'ladderRopes': [{'id': int(k), **{kk: _num(vv) for kk, vv in v.items()}}
                            for k, v in sorted(data.get('ladderRope', {}).items(), key=lambda i: int(i[0]))],
            'portals': [], 'life': [{'id_in_map': int(k), **v} for k, v in
                                    sorted(data.get('life', {}).items(), key=lambda i: int(i[0]))]}


def evaluate(mid, cfg, args, assets=None):
    if assets is not None:
        doc = bundle_document(assets, mid)
        directory = args.output / 'maps' / mid
        directory.mkdir(parents=True, exist_ok=True)
        (directory / 'map.json').write_text(json.dumps(doc, ensure_ascii=False), encoding='utf-8')
    else:
        directory = args.maps_dir / mid
        doc = json.loads((directory / 'map.json').read_text(encoding='utf-8'))
    graph = load_or_build(directory, Physics.from_cfg(cfg['physics']), BuildParams.from_cfg(cfg['topology']))
    costs = None if args.static_costs or not cfg['sweep'].get('online_costs', False) else CostModel(
        graph, cfg, ROOT / '.runtime/combat' / cfg['costs']['file'], signature=mid)
    start = time.perf_counter()
    route = load_or_build_route(doc, graph, cfg, costs, args.cache_dir, rebuild=args.rebuild)
    elapsed = time.perf_counter() - start
    counts = Counter(s.platform_id for s in load_spawns(doc, graph, cfg))
    status = route.status()
    return {'spawns': sum(counts.values()), 'spawn_platforms': len(counts),
            'main_platforms': list(dict.fromkeys(p.platform_id for p in route.main)),
            'tower_platforms': list(dict.fromkeys(p.platform_id for p in route.tower)),
            'main_static': route.static_spawns, 'total_static': route.total_static_spawns,
            **{key: status.get(key) for key in ('e_main', 'e_total', 'e_reachable',
                'e_max', 'e_max_retained', 'static_coverage_met', 'effective_coverage_met',
                'covered_spawn_ids', 'required_spawn_ids', 'uncovered_spawn_ids', 'excluded_spawns',
                'main_coverage_met', 'main_rate', 'backbone_calibrated')},
            'main_lap_est_s': status.get('T_main'), 'tower_est_s': status.get('T_tower'),
            'unreachable_groups': status.get('unreachable_groups', []),
            'dropped': status.get('dropped', []), 'hazards': status.get('hazards', []),
            'cache_hit': route.cache_hit, 'build_s': round(elapsed, 4),
            'signature': route.signature}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('map_ids', nargs='*', help='地图 ID；可同时评估多个地图')
    parser.add_argument('--all', action='store_true', help='评估约定的七张泛化地图')
    parser.add_argument('--from-bundle', action='store_true', help='直接只读游戏 Bundle')
    parser.add_argument('--source', type=Path, help='游戏 Bundle 目录')
    parser.add_argument('--maps-dir', type=Path, default=ROOT / 'data/maps')
    parser.add_argument('--output', type=Path, default=ROOT / '.runtime/map-eval')
    parser.add_argument('--cache-dir', type=Path, default=ROOT / '.runtime/combat/sweep_plans')
    parser.add_argument('--rebuild', action='store_true', help='忽略已有计划并刷新缓存')
    parser.add_argument('--report', action='store_true', help='输出 summary.json 和 Markdown 评估表')
    parser.add_argument('--static-costs', action='store_true', help='使用旧离线固定开销作为对照')
    parser.add_argument('--backbone', choices=('ratio', 'legacy'), help='覆盖配置中的主环算法')
    args = parser.parse_args(argv)
    mids = list(EVALUATION_MAPS) if args.all else args.map_ids
    if not mids or any(not mid.isdigit() or len(mid) > 9 for mid in mids):
        parser.error('需要数字地图 ID 或 --all')
    assets = None
    if args.from_bundle:
        from src.bundle_parser.map_assets import MapAssets
        from src.bundle_parser.maple_bundle import DEFAULT_SOURCE
        assets = MapAssets(args.source or Path(DEFAULT_SOURCE))
    cfg, results = load_config(), {}
    if args.backbone:
        cfg['sweep']['backbone'] = args.backbone
    for mid in mids:
        mid = mid.zfill(9)
        try:
            results[mid] = evaluate(mid, cfg, args, assets)
        except Exception as exc:
            results[mid] = {'error': f'{type(exc).__name__}: {exc}'}
        print(mid, json.dumps(results[mid], ensure_ascii=False), flush=True)
    if args.report:
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output / 'summary.json').write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
        lines = ['# 扫荡七图离线评估', '', '仅静态覆盖与预测耗时；不代表实机击杀效率。', '',
                 '| 地图 | 静态主环/总量 | 有效E主环/总量 | E_max/剔除后 | 静态完整/有效95% | 主环下限满足 | 主环秒 | 补环秒 | 不可达分组 | 剔除 |',
                 '|---|---:|---:|---:|---|---|---:|---:|---|---|']
        for mid, result in results.items():
            if 'error' in result:
                lines.append(f'| {mid} | {result["error"]} | — | — | — | — | — | — | — | — |')
            else:
                lines.append(f'| {mid} | {result["main_static"]}/{result["total_static"]} | '
                             f'{result["e_main"]:.3f}/{result["e_total"]:.3f} | '
                             f'{result["e_max"]:.3f}/{result["e_max_retained"]:.3f} | '
                             f'{result["static_coverage_met"]}/{result["effective_coverage_met"]} | '
                             f'{result["main_coverage_met"]} | '
                             f'{result["main_lap_est_s"]} | {result["tower_est_s"]} | '
                             f'{json.dumps(result["unreachable_groups"], ensure_ascii=False)} | '
                             f'{json.dumps(result["dropped"], ensure_ascii=False)} |')
        (args.output / 'summary.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return int(any('error' in result for result in results.values()))


if __name__ == '__main__':
    raise SystemExit(main())
