"""地图怪物的移动资料（离线，只读 Bundle）：python scripts/diagnostics/mob_movement.py [--map-id ID ...]

给追怪设计用（docs/backlog/MOB_CHASE.md §4.1.1、阶段 0）：
- 每张地图刷了哪些怪、各几只、刷新点在哪个平台（按刷新点 ``fh`` 找拓扑平台）、``rx0/rx1``、``mobTime``；
- 每种怪的 ``info`` 原样字段（速度 speed / flySpeed、bodyAttack、firstAttack、pushed、noFlip ……），
  以及有哪些动作（move / stand / jump / fly / chase / attack…），每个动作的帧数和总时长；
- 由动作推出的移动方式：会不会飞（有 ``fly`` 动作或 ``flySpeed``）、会不会跳（有 ``jump`` 动作）。

``speed`` 等是客户端原始数值，换算成每秒多少像素要用怪物轨迹记录（mob_tracks）实测，这里不换算。
不指定 ``--map-id`` 时处理 ``data/maps`` 下所有有巡逻路线的地图。结果写到 ``.runtime/analysis/mob_movement/``。
"""
import argparse
from collections import defaultdict
from datetime import datetime
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MOVE_ACTIONS = ('move', 'stand', 'jump', 'fly', 'chase', 'regen', 'hit1', 'die1')


def default_source():
    catalog = ROOT / 'data' / 'mobs' / 'client-timing.json'
    return json.loads(catalog.read_text(encoding='utf-8')).get('source') if catalog.is_file() else None


def route_maps():
    return sorted(p.parent.name for p in (ROOT / 'data' / 'maps').glob('*/patrol_routes') if any(p.glob('*.json')))


def action_summary(node):
    """动作节点：帧数与总时长（ms）；delay 缺失或非法时时长记 None，不做部分求和。"""
    frames = [node[k] for k in node if str(k).isdigit()]
    total = 0
    for frame in frames:
        delay = frame.get('delay') if isinstance(frame, dict) else None
        if type(delay) not in (int, float) or not math.isfinite(delay) or delay < 0:
            total = None
            break
        total += delay
    return {'frames': len(frames), 'duration_ms': total or None,
            'extra': sorted(str(k) for k in node if not str(k).isdigit())}


def mob_profile(mob_id, load):
    """动画经 info.link 复用时取被引用怪物的动作；info 字段取怪物自己的。"""
    mob = load(mob_id)
    info = mob.get('info', {}) if isinstance(mob.get('info'), dict) else {}
    animation, chain = mob, [mob_id]
    while isinstance(animation.get('info'), dict) and animation['info'].get('link') is not None:
        link = str(animation['info']['link']).zfill(7)
        if link in chain or len(chain) >= 64:
            raise ValueError(f'怪物动画引用异常: {mob_id}')
        chain.append(link)
        animation = load(link)
    actions = {k: action_summary(v) for k, v in animation.items() if k != 'info' and isinstance(v, dict)}
    plain = {k: v for k, v in info.items() if not isinstance(v, (dict, list))}
    return {'mob_id': mob_id, 'link_chain': chain, 'info': plain,
            'nested_info': sorted(k for k, v in info.items() if isinstance(v, (dict, list))),
            'actions': actions,
            'can_fly': 'fly' in actions or 'flySpeed' in info,
            'can_jump': 'jump' in actions,
            'has_chase': 'chase' in actions,
            'speed': info.get('speed'), 'fly_speed': info.get('flySpeed'),
            'body_attack': info.get('bodyAttack'), 'first_attack': info.get('firstAttack'),
            'pushed': info.get('pushed'), 'no_flip': info.get('noFlip')}


def platform_of_foothold(map_id):
    path = ROOT / 'data' / 'maps' / map_id / 'topology.json'
    if not path.is_file():
        return {}
    graph = json.loads(path.read_text(encoding='utf-8'))['graph']
    return {seg['id']: p['id'] for p in graph['platforms'] for seg in p['segments']}


def map_spawns(map_id):
    doc = json.loads((ROOT / 'data' / 'maps' / map_id / 'map.json').read_text(encoding='utf-8'))
    platforms = platform_of_foothold(map_id)
    spawns = defaultdict(list)
    for life in doc.get('life', ()):
        if life.get('type') != 'm':
            continue
        spawns[str(life['id']).zfill(7)].append({
            'x': life.get('x'), 'cy': life.get('cy'), 'fh': life.get('fh'),
            'platform': platforms.get(life.get('fh')), 'rx0': life.get('rx0'), 'rx1': life.get('rx1'),
            'mob_time': life.get('mobTime'), 'hide': bool(life.get('hide', 0))})
    return dict(spawns)


def mob_name(assets, mob_id):
    try:
        _, _, name = assets.resolve_node('String/CN/Mob', f'{int(mob_id)}/name')
        return name if isinstance(name, str) else None
    except Exception:
        return None


def collect(source, map_ids):
    from src.bundle_parser.map_assets import MapAssets
    assets = MapAssets(Path(source))
    try:
        maps, profiles = {}, {}
        for map_id in map_ids:
            assets.load_map(map_id)
            spawns = map_spawns(map_id)
            maps[map_id] = {mob_id: {'count': len(rows), 'platforms': sorted({r['platform'] for r in rows
                                                                              if r['platform'] is not None}),
                                     'spawns': rows} for mob_id, rows in sorted(spawns.items())}
            for mob_id in spawns:
                if mob_id not in profiles:
                    profiles[mob_id] = mob_profile(mob_id, lambda i: assets.node_root(f'Mob/{i}'))
                    profiles[mob_id]['name'] = mob_name(assets, mob_id)
        return {'version': 1, 'extracted_at': datetime.now().astimezone().isoformat(),
                'source': str(Path(source).resolve()), 'maps': maps, 'mobs': profiles}
    finally:
        assets.close()


def summary(result):
    lines = ['# 地图怪物移动资料', '', f"来源：`{result['source']}`；提取时间 {result['extracted_at']}", '',
             '| 怪物 | 名称 | speed | flySpeed | 会飞 | 会跳 | chase 动作 | bodyAttack | firstAttack | pushed | 动作 |',
             '|---|---|---|---|---|---|---|---|---|---|---|']
    for mob_id, p in sorted(result['mobs'].items()):
        actions = '、'.join(f"{k}({v['frames']}帧/{v['duration_ms']}ms)" for k, v in p['actions'].items()
                           if k in MOVE_ACTIONS)
        lines.append(f"| {mob_id} | {p['name'] or ''} | {p['speed']} | {p['fly_speed']} | "
                     f"{'是' if p['can_fly'] else ''} | {'是' if p['can_jump'] else ''} | "
                     f"{'是' if p['has_chase'] else ''} | {p['body_attack']} | {p['first_attack']} | "
                     f"{p['pushed']} | {actions} |")
    lines += ['', '| 地图 | 怪物 | 数量 | 刷新点平台 | mobTime |', '|---|---|---|---|---|']
    for map_id, mobs in result['maps'].items():
        for mob_id, entry in mobs.items():
            times = sorted({s['mob_time'] for s in entry['spawns']}, key=lambda t: (t is None, t or 0))
            lines.append(f"| {map_id} | {mob_id} {result['mobs'][mob_id]['name'] or ''} | {entry['count']} | "
                         f"{', '.join(f'P{p}' for p in entry['platforms'])} | {times} |")
    return '\n'.join(lines) + '\n'


def main(argv=None):
    sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--source', type=Path, default=default_source(), help='Bundle 目录（默认取 client-timing.json 记录的）')
    parser.add_argument('--map-id', action='append', default=[])
    parser.add_argument('--output', type=Path, default=ROOT / '.runtime' / 'analysis' / 'mob_movement')
    args = parser.parse_args(argv)
    if not args.source:
        parser.error('需要 --source')
    result = collect(args.source, args.map_id or route_maps())
    run = args.output / datetime.now().strftime('%Y%m%d-%H%M%S')
    run.mkdir(parents=True, exist_ok=True)
    (run / 'mob_movement.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    text = summary(result)
    (run / 'summary.md').write_text(text, encoding='utf-8')
    print(text)
    print(f'已写入 {run}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
