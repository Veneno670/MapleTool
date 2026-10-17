"""Read-only live-frame comparison of legacy and joint identity, with saved evidence."""
import argparse
import json
from collections import Counter
from pathlib import Path
import sys
import time
import urllib.request

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def main():
    import cv2
    import numpy as np
    from src.common.config import load_config
    from src.perception.player import PlayerDetector
    parser=argparse.ArgumentParser();parser.add_argument('--frames',type=int,default=40)
    parser.add_argument('--out',type=Path,required=True);args=parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    cfg=load_config();directory=ROOT/cfg['character']['template_dir']
    new=PlayerDetector(directory,cfg['perception']['player'])
    old=PlayerDetector(directory,{**cfg['perception']['player'],'joint_identity':False})
    old.joint_identity=False
    bridge=json.loads((ROOT/'.runtime/bridge.json').read_text(encoding='utf-8'))
    rows=[];last_id=None;deadline=time.perf_counter()+max(30,args.frames*2)
    while len(rows)<args.frames and time.perf_counter()<deadline:
        req=urllib.request.Request(bridge['url']+'/frame?metadata=1',headers={'X-Token':bridge['token']})
        with urllib.request.urlopen(req,timeout=5) as response:
            raw=response.read();meta=json.loads(response.headers['X-Observation'])
        if meta.get('frame_id')==last_id:time.sleep(.1);continue
        last_id=meta.get('frame_id')
        image=cv2.imdecode(np.frombuffer(raw,np.uint8),1)
        pose=meta.get('pose') or {};mm=pose.get('minimap') or {}
        world=(pose.get('x'),pose.get('feet_y')) if pose.get('ok') else None
        trusted=bool(pose.get('ok') and mm.get('confidence',0)>=.7 and not mm.get('ambiguous') and not mm.get('held'))
        ts=meta.get('timestamp',meta.get('t'))
        if ts is None:raise ValueError('frame timestamp missing: '+str(meta.keys()))
        row={'frame':len(rows),'metadata':meta}
        for name,detector in [('legacy',old),('joint',new)]:
            started=time.perf_counter()
            result=detector.detect(image,ts,meta.get('facing','right'),world=world,world_trusted=trusted)
            row[name]=result.brief();row[name+'_ms']=(time.perf_counter()-started)*1000
            if name=='joint':
                # 每帧诊断：跑了哪些阶段、投票数、拒绝原因与身份来源。
                row['joint_diag']={k:v for k,v in detector.diag.items()}
        (args.out/f'{len(rows):04d}.png').write_bytes(raw);rows.append(row)
        time.sleep(.12)
    summary={'template_dir':str(directory),'feature_configured':new.feature.configured,'frames':len(rows),
             'note':'Live frames, read-only independent detector; does not replace the running host or prove patrol success.',
             'joint_found':sum(r['joint']['found'] for r in rows),'legacy_found':sum(r['legacy']['found'] for r in rows),
             'joint_p95_ms':float(np.percentile([r['joint_ms'] for r in rows],95)) if rows else None,
             # 阶段0取证：漏识别时的身份来源、拒绝原因与耗时分布。
             'joint_identity':dict(Counter(r['joint']['identity'] for r in rows)),
             'joint_source':dict(Counter(r['joint']['source'] for r in rows)),
             'joint_miss_reason':dict(Counter(r['joint']['reason'] for r in rows if not r['joint']['found'])),
             'joint_rejected':dict(Counter(reason for r in rows for reason in r['joint_diag'].get('rejected',[]))),
             'joint_evidence':dict(Counter(tag for r in rows for tag in r['joint_diag'].get('evidence',[]))),
             'legacy_only_frames':sum(1 for r in rows if r['legacy']['found'] and not r['joint']['found']),
             'joint_p50_ms':float(np.percentile([r['joint_ms'] for r in rows],50)) if rows else None}
    (args.out/'results.json').write_text(json.dumps({'summary':summary,'frames':rows},ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=True))


if __name__=='__main__':main()
