"""离线战斗审计：读取保存目录，输出时间/可见怪/导航/清怪债务证据，不访问桥接。"""
from __future__ import annotations
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import statistics
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from src.common.config import load_config
from src.topology.cache import from_dict
from src.topology.planner import find_path
from src.combat.targeting import mob_platform,coverage_at


def read_lines(path):
    return [json.loads(s) for s in path.read_text(encoding='utf-8').splitlines() if s.strip()]


def audit(directory, graph=None, cfg=None):
    p=Path(directory); summary=json.loads((p/'summary.json').read_text(encoding='utf-8'))
    rows=read_lines(p/'snapshots.jsonl'); final=summary['final']
    events=read_lines(Path(final['event_log']))
    cfg=cfg or load_config(); route=final.get('route',[])
    if graph is None and route:
        map_id=summary.get('map_id','103010000')
        graph=from_dict(json.loads((ROOT/f'data/maps/{map_id}/topology.json').read_text(encoding='utf-8'))['graph'])
    start=rows[0]['timestamp'] if rows else events[0]['timestamp']
    elapsed=summary['elapsed_s']; states=Counter();debt={}; max_drift=0.
    for a,b in zip(rows,rows[1:]):
        s=a['status'];states[f"{s['combat_state']}/{s['patrol_state']}"]+=b['timestamp']-a['timestamp']
    debt_basis={}
    def merge_debt(s):
        debts=s.get('debt') or {}
        values=debts.get('spawns',debts) if isinstance(debts,dict) else debts
        if isinstance(values,list): values={str(d.get('id',d.get('spawn_id'))):d for d in values}
        for sid,v in values.items():
            historical=isinstance(v,dict) and isinstance(v.get('max_interval_s'),(int,float))
            age=v.get('max_interval_s') if historical else v.get('debt_age') if isinstance(v,dict) else v
            if isinstance(age,(int,float)) and str(sid).isdigit():
                debt[str(sid)]=max(debt.get(str(sid),0.),age)
                if historical or sid not in debt_basis:
                    debt_basis[sid]='historical_max' if historical else 'sampled_lower_bound'
    for r in rows:
        s=r['status']; pose=(r.get('perception') or {}).get('pose',{})
        index=s.get('route_index'); window=s.get('site_window')
        anchor=None
        if index is not None and 0<=index<len(route):anchor=route[index]['x']
        if window and s.get('site_anchor_x') is not None:anchor=s['site_anchor_x']
        if anchor is not None and pose.get('ok') and s.get('site_state','engage')!='travel' and s.get('patrol_state')!='move_next':
            max_drift=max(max_drift,abs(pose['x']-anchor))
        merge_debt(s)
    merge_debt(final)
    casts=[e for e in events if e['kind']=='action_result' and e.get('ok') and 'cast_time' in e]
    kills=[e for e in events if e['kind']=='estimated_kill']
    bins=Counter(int((e['timestamp']-start)//60) for e in kills)
    candidate_counts=Counter(len(e.get('track_ids',[])) for e in casts)
    intervals=[b['cast_time']-a['cast_time'] for a,b in zip(casts,casts[1:])]
    bands={};active='entry';last=events[0]['timestamp']
    for e in events:
        if e['kind']=='patrol_point_arrived':
            i=int(e['reason']); point=route[i]
            active='transit' if point.get('transit') else f"P{point['platform_id']}"
        bucket=bands.setdefault(active,{'seconds':0.,'casts':0,'kills':0})
        bucket['seconds']+=e['timestamp']-last;last=e['timestamp']
        bucket['casts']+=e['kind']=='cast';bucket['kills']+=e['kind']=='estimated_kill'
    same=other=unmapped=0; pairs=Counter();dx=Counter(); widths=[]; heights=[]; best=[]; eligible_frames=frames_with_live=0
    for r in rows:
        per=r.get('perception') or {};pose=per.get('pose') or {}
        if not pose.get('ok'):continue
        alive=[m for m in per.get('mobs',[]) if m.get('fresh') and not str(m.get('action','')).startswith('die') and m.get('world')]
        eligible_frames+=1;frames_with_live+=bool(alive)
        for m in alive:
            pid=mob_platform(m,graph,cfg['combat']['platform_tolerance_px']) if graph else m.get('platform_id')
            unmapped+=pid is None
            if pid==pose.get('platform'):
                same+=1;dx[min(int(abs(m['world'][0]-pose['x'])//200)*200,1000)]+=1
            else:other+=1;pairs[(pose.get('platform'),pid)]+=1
        for m in per.get('mobs',[]):
            if m.get('world_bbox'):widths.append(m['world_bbox'][2]);heights.append(m['world_bbox'][3])
        if graph and not per.get('stale') and pose.get('platform') in graph.platforms and alive:
            P=graph.platforms[pose['platform']]
            xs=range(int(P.x_min+20),int(P.x_max-20),20)
            if xs:best.append(max(coverage_at(alive,x,P.surface_y_at(x),cfg['skills']['thunderbolt'],20) for x in xs))
    legs=[];mv=None;timeouts=0
    for e in events:
        if e['kind']=='patrol_transition' and e.get('state')=='move_next':mv=e['timestamp'];timeouts=0
        if e['kind']=='action_result' and e.get('owner')=='patrol' and e.get('reason')=='action_timeout':timeouts+=1
        if e['kind']=='patrol_point_arrived' and mv is not None and graph and route:
            i=int(e['reason']);a,b=route[(i-1)%len(route)],route[i]
            plan=find_path(graph,a['platform_id'],a['x'],b['platform_id'],cfg['physics']['walk_speed'],goal_x=b['x'])
            actual=e['timestamp']-mv
            legs.append({'index':i,'actual_s':actual,'predicted_s':plan.total_time if plan else None,
                         'timeouts':timeouts,'actions':[s.edge.action for s in plan.steps] if plan else []})
            mv=None
    hops=[e for e in events if e['kind']=='leg_hop' and e.get('actual_s') is not None]
    comparable=[h for h in (hops or legs) if not h.get('timeouts') and h.get('predicted_s',0)>0]
    ratios=[h['actual_s']/h['predicted_s'] for h in comparable]
    errors=[abs(h['actual_s']-h['predicted_s']) for h in comparable]
    out={'elapsed_s':elapsed,'state_seconds':dict(states),'state_fractions':{k:v/elapsed for k,v in states.items()},
        'estimated_kills':len(kills),'kills_per_minute':[bins[i] for i in range(math.ceil(elapsed/60))],
        'minute_observed_s':[min(60.,elapsed-i*60) for i in range(math.ceil(elapsed/60))],
        'route_bands':bands,'visible_mobs':{'same_platform':same,'other_platform':other,'unmapped':unmapped,
          'mean_per_valid_pose_frame':(same+other)/eligible_frames if eligible_frames else None,
          'frames_with_live_fraction':frames_with_live/eligible_frames if eligible_frames else None,
          'pairs':[{'player_platform':a,'mob_platform':b,'count':n} for (a,b),n in pairs.most_common()],
          'same_platform_dx_bands':dict(dx)},
        'bbox_median':[statistics.median(widths),statistics.median(heights)] if widths else None,
        'cast_candidate_counts':dict(candidate_counts),'best_coverage_mean':statistics.mean(best) if best else None,
        'navigation':{'legs':legs,'hops':hops,'count':len(comparable),'median_actual_predicted':statistics.median(ratios) if ratios else None,
          'mean_absolute_error_s':statistics.mean(errors) if errors else None},
        'max_anchor_deviation_px':max_drift,'max_spawn_uncleared_s':debt,
        'uncleared_interval_basis':next(iter(set(debt_basis.values()))) if len(set(debt_basis.values()))==1
            else 'mixed' if debt_basis else 'unknown',
        'driveby_casts':sum(e['kind']=='driveby_cast' for e in events),
        'min_cast_interval_s':min(intervals) if intervals else None,'cooldown_violations':sum(x<.87 for x in intervals),
        'action_timings':[e for e in events if e['kind']=='action_timing'],
        'stops':[e for e in events if e['kind']=='session_stop'],'capture_errors':summary.get('errors',[]),
        'note':'死亡轨迹估算，不代替真实命中/MP证据；旧日志无清空记录时不把到达转换成清空。旧导航估计按相邻静态点重建，与原诊断一致。'}
    return out


def main(argv=None):
    if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf-8')
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('directory',type=Path);parser.add_argument('--out',type=Path)
    args=parser.parse_args(argv);out=audit(args.directory)
    path=args.out or args.directory/'combat-audit.json'
    path.write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding='utf-8');print(path)


if __name__=='__main__':main()
