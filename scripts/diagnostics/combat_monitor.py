"""只读战斗监控：每秒拉取状态，每十秒批量保存；Ctrl+C 不改变游戏状态。

python scripts/diagnostics/combat_monitor.py --duration 600
python scripts/diagnostics/combat_monitor.py --summarize .runtime/combat/SESSION-events.jsonl
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import math
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.bridge import call


def summarize(path):
    events = [json.loads(line) for line in Path(path).read_text(encoding='utf-8').splitlines() if line.strip()]
    casts = [e['cast_time'] for e in events if e.get('kind') == 'action_result'
             and e.get('ok') and 'cast_time' in e]
    intervals = [b-a for a, b in zip(casts, casts[1:])]
    return {'casts': len(casts), 'min_cast_interval_s': min(intervals) if intervals else None,
            'cooldown_violations': sum(v < .870 for v in intervals),
            'estimated_kills': sum(e.get('kind') == 'estimated_kill' for e in events),
            'stops': [e for e in events if e.get('kind') == 'session_stop'],
            'note': '按键/死亡动作估计；实机命中、MP、响应和覆盖需配套录像与状态日志验收'}


def monitor(duration=0., out=None):
    if not math.isfinite(duration) or duration < 0:
        raise ValueError('duration 必须为有限非负数；0 表示持续监控')
    directory = Path(out) if out else ROOT/'.runtime/combat'/f'{datetime.now():%Y%m%d-%H%M%S}-monitor'
    directory.mkdir(parents=True, exist_ok=False)
    started, flushed = time.perf_counter(), time.perf_counter()
    rows, batch = [], 0

    def flush():
        nonlocal rows, batch
        if rows:
            (directory/f'{batch:05d}.json').write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding='utf-8')
            rows, batch = [], batch+1

    try:
        while duration == 0 or time.perf_counter()-started < duration:
            tick = time.perf_counter()
            code, body, _ = call('GET', '/combat/status', timeout=3.)
            if code != 200:
                raise RuntimeError(f'/combat/status HTTP {code}: {body.decode("utf-8", "replace")}')
            status = json.loads(body)
            rows.append({'timestamp': time.time(), 'elapsed_s': tick-started, 'status': status})
            stats = status.get('stats') or {}
            print(f'{tick-started:7.1f}s {status["state"]} '
                  f'{status["combat_state"]}/{status["patrol_state"]} '
                  f'P{status.get("current_platform")} casts={stats.get("total_casts", 0)} '
                  f'kills~{stats.get("total_kills", 0)} hp={status.get("hp")} '
                  f'birth_areas={status.get("visited_spawn_points", 0)}/{status.get("planned_spawn_points", 0)} '
                  f'site={status.get("site_id")} {status.get("site_state", "")} '
                  f'debt_max={status.get("max_debt_age_s", "unknown")} '
                  f'schedule={status.get("schedule_reason", "")} '
                  f'reason={status.get("stop_reason", "")}', flush=True)
            if time.perf_counter()-flushed >= 10.:
                flush(); flushed = time.perf_counter()
            time.sleep(max(0., 1.-(time.perf_counter()-tick)))
    except KeyboardInterrupt:
        pass
    finally:
        flush()
        print(f'日志：{directory}')
    return directory


def main(argv=None):
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--duration', type=float, default=0.)
    p.add_argument('--out', type=Path)
    p.add_argument('--summarize', type=Path)
    p.add_argument('--audit',type=Path,help='只读审计保存目录，输出时间占比、每分钟击杀、导航误差和清怪间隔')
    args = p.parse_args(argv)
    if args.audit:
        from scripts.diagnostics.combat_audit import audit
        result=audit(args.audit)
        print(json.dumps({k:result[k] for k in ('state_fractions','kills_per_minute','minute_observed_s',
            'navigation','max_anchor_deviation_px','max_spawn_uncleared_s','driveby_casts')},ensure_ascii=False,indent=2))
    elif args.summarize:
        print(json.dumps(summarize(args.summarize), ensure_ascii=False, indent=2))
    else:
        monitor(args.duration, args.out)


if __name__ == '__main__':
    main()
