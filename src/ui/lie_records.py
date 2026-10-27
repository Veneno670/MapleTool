"""Bounded durable detector records. UTC timestamps, Beijing-time presentation."""
import copy
from datetime import datetime,timezone
import json
import math
import uuid
from src.ui.character_profiles import atomic_write


class LieRecords:
    def __init__(self,path,limit=1000):
        self.path=path;self.limit=limit;self.current=None;self.pending=None
        self.records=[]
        if path.exists():
            data=json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(data,dict) or not isinstance(data.get('records'),list):raise ValueError('测谎记录文件格式错误')
            self.records=data['records'][-limit:]
            for record in self.records:
                if record.get('resume') in ('处理中','等待恢复'):
                    record['resume']='程序中断 · 恢复未知'

    def list(self):return copy.deepcopy(list(reversed(self.records)))

    def persist(self):
        self.records=self.records[-self.limit:]
        atomic_write(self.path,json.dumps({'version':1,'timezone':'UTC','records':self.records},ensure_ascii=False,indent=2).encode('utf-8'))

    @staticmethod
    def stamp(event):
        if event.payload.get('ts') and 'wall_time' not in event.payload:return None
        value=event.payload.get('wall_time',event.timestamp)
        if type(value) not in (float,int) or not math.isfinite(value):return None
        return datetime.fromtimestamp(value,timezone.utc).isoformat(timespec='milliseconds')

    def accept(self,events,context):
        changed=False
        for event in events:
            if event.kind not in ('lie_detector','lie_detector_resume','lie_detector_media','stop'):continue
            p=event.payload; state=p.get('state'); stamp=self.stamp(event)
            if event.kind=='lie_detector_media':
                # Encoding may finish after IDLE, resume, or even the next detector event.
                record=next((r for r in reversed(self.records)
                             if r.get('detector_started')==p.get('trigger_monotonic')),None)
                if record is not None:
                    if str(p.get('result','')).startswith('recording_'):
                        for key in ('video_path','frames','fps','duration_s','reason','error'):
                            if key in p:record.setdefault('recording',{})[key]=copy.deepcopy(p[key])
                    else:
                        record['sound']={key:copy.deepcopy(p[key]) for key in
                                         ('result','audio_path','output_device','error','duration_s') if key in p}
                    record['events'].append({'timestamp':stamp,'message':p.get('message') or p.get('result'),
                                             'raw':copy.deepcopy(p)})
                    record['events']=record['events'][-100:]
                    changed=True
                continue
            if event.kind=='lie_detector' and state in ('COUNTDOWN','ACTIVE') and self.current is None:
                if self.pending and self.pending.get('resume')=='等待恢复':
                    self.pending['resume']='未确认恢复'
                record=dict(context,id=uuid.uuid4().hex,started_at=stamp,ended_at=None,kind='测谎事件',
                            duration_s=None,resume='处理中',game_result='未知',events=[])
                self.records.append(record);self.current=record
                self.current['_start_clock']=p.get('monotonic',event.timestamp)
                self.current['detector_started']=p.get('monotonic',event.timestamp)
                self.pending=record
            record=self.current or self.pending
            if record is None:continue
            if event.kind=='stop' and self.current is None and record.get('resume')!='等待恢复':continue
            record['events'].append({'timestamp':stamp,'message':p.get('message') or state or event.kind,
                                     'raw':copy.deepcopy(p)})
            record['events']=record['events'][-100:]
            if event.kind=='lie_detector' and state in ('COOLDOWN','IDLE') and self.current is not None:
                record['ended_at']=stamp
                record['duration_s']=round(max(0.,p.get('monotonic',event.timestamp)-record.pop('_start_clock')),3)
                if record['resume'] not in ('用户取消恢复','恢复失败','已恢复','原巡逻继续'):
                    record['resume']=('未启用自动恢复' if record.get('auto_resume') is False else
                                      '无待恢复巡逻' if record.get('was_patrolling') is False else '等待恢复')
                if p.get('transient') or 'transient pulse' in str(p.get('message','')):record['kind']='瞬时误触发'
                self.current=None
                self.pending=record
            elif event.kind=='lie_detector_resume':
                if p.get('cancelled'):record['resume']='用户取消恢复'
                elif p.get('transient'):
                    record['kind']='瞬时误触发'; record['resume']='原巡逻继续'
                else:record['resume']='已恢复' if p.get('ok') is True else '恢复失败'
                self.pending=None
            elif event.kind=='stop':
                record['resume']='用户取消恢复';self.pending=None
                if self.current is not None:
                    # Preserve the detector end event even when its recovery is cancelled.
                    self.pending=record
            changed=True
        if changed:self.persist()
