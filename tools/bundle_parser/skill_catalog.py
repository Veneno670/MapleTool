"""Read installed WZJS skills; raw source ranges are not runtime calibration."""
import argparse
from datetime import datetime,timezone
import json
import math
from pathlib import Path
import re

JOB_NAMES={0:'新手',100:'战士',110:'剑客',111:'勇士',112:'英雄',120:'准骑士',121:'骑士',122:'圣骑士',
           130:'枪战士',131:'龙骑士',132:'黑骑士',200:'魔法师',210:'法师（火，毒）',211:'巫师（火，毒）',212:'魔导师（火，毒）',
           220:'法师（冰，雷）',221:'巫师（冰，雷）',222:'魔导师（冰，雷）',230:'牧师',231:'祭司',232:'主教',
           300:'弓箭手',310:'猎人',311:'射手',312:'神射手',320:'弩弓手',321:'游侠',322:'箭神',
           400:'飞侠',410:'刺客',411:'无影人',412:'隐士',420:'侠客',421:'独行客',422:'侠盗',
           500:'海盗',510:'拳手',511:'斗士',512:'冲锋队长',520:'火枪手',521:'大副',522:'船长'}


def effect_duration_ms(effect):
    """Sum a complete flat effect sequence, including repeated linked frames.

    Nested variants, external links and missing delays stay unknown; do not
    mistake a partial sequence or a hit animation for the casting effect.
    """
    if not isinstance(effect, dict):
        return None
    keys = [k for k in effect if str(k).isdigit()]
    if not keys:
        return None
    total = 0
    for key in keys:
        frame, seen = effect[key], {str(key)}
        while isinstance(frame, dict) and frame.get('$type') == 'uol':
            target = frame.get('value')
            if not isinstance(target, str) or target in seen or target not in effect:
                return None
            seen.add(target)
            frame = effect[target]
        delay = frame.get('delay') if isinstance(frame, dict) else None
        if type(delay) not in (int, float) or not math.isfinite(delay) or delay < 0:
            return None
        total += delay
    return total if total > 0 else None


def skill_action(skill):
    """技能 action 字段（{'0': 'swingO1'} 或字符串）→ 角色动作名；没有时返回 None。"""
    action = skill.get('action')
    if isinstance(action, dict):
        action = action.get('0')
    return action if isinstance(action, str) and action else None


def action_duration_ms(body, action):
    """角色身体动作（Character/00002000）各帧 delay 之和，即客户端播放该动作的时长。

    负 delay、缺帧或链接帧时长语义未确认，按未知处理而不是部分求和。
    """
    frames = body.get(action) if isinstance(body, dict) and action else None
    return effect_duration_ms(frames) if isinstance(frames, dict) else None


def skill_rows(job_id,node,strings,body=None):
    rows=[]
    for identity,skill in node.get('skill',{}).items():
        if not str(identity).isdigit() or not isinstance(skill,dict):continue
        levels=skill.get('level',{})
        valid=[int(k) for k,v in levels.items() if str(k).isdigit() and isinstance(v,dict)] if isinstance(levels,dict) else []
        if not valid:continue
        level=max(valid); data=levels[str(level)]; box=None
        if isinstance(data.get('lt'),dict) and isinstance(data.get('rb'),dict):
            lt=[data['lt'].get(k) for k in ('x','y')]; rb=[data['rb'].get(k) for k in ('x','y')]
            if all(type(v) in (int,float) and math.isfinite(v) for v in lt+rb) and lt[0]<rb[0] and lt[1]<rb[1]:
                box={'lt':lt,'rb':rb}
        strings_item=strings.get(str(identity),{})
        cooldown = data.get('cooltime')
        cooldown_ms = (cooldown*1000 if type(cooldown) in (int, float)
                       and math.isfinite(cooldown) and cooldown >= 0 else None)
        effect_ms = effect_duration_ms(skill.get('effect'))
        action = skill_action(skill)
        action_ms = action_duration_ms(body, action)
        # 客户端出手节奏由角色动作决定；技能未指定动作（或动作时长未知）时才退回技能特效时长。
        timing_ms, timing_source = (action_ms, 'wz_action_1.1') if action_ms else (effect_ms, 'wz_effect_1.1')
        base_ms = max(cooldown_ms or 0, timing_ms or 0)
        interval_ms = math.ceil(base_ms * 11 / 10) if base_ms else None
        interval_source = (('wz_cooltime_1.1' if (cooldown_ms or 0) >= (timing_ms or 0)
                            else timing_source) if base_ms else None)
        rows.append({'skill_id':int(identity),'key':'thunderbolt' if int(identity)==2201005 else 'wz_'+str(identity),
                     'job_id':int(job_id),'job':JOB_NAMES.get(int(job_id),f'职业 {job_id}'),
                     'name':strings_item.get('Name',str(identity)), 'level':level,'range':box,
                     'mp_cost':data.get('mpCon'),'mob_count':data.get('mobCount'),
                     'cooldown_ms':cooldown_ms,
                     'cooldown_source':f'Skill/{job_id}/skill/{identity}/level/{level}/cooltime' if cooldown_ms is not None else None,
                     'effect_duration_ms':effect_ms,
                     'effect_source':f'Skill/{job_id}/skill/{identity}/effect' if effect_ms is not None else None,
                     'action':action,'action_duration_ms':action_ms,
                     'action_source':f'Character/00002000/{action}' if action_ms is not None else None,
                     'cast_interval_ms':interval_ms,'cast_interval_source':interval_source,
                     'description':strings_item.get('Desc',''),'runtime_supported':box is not None,
                     'source_node':f'Skill/{job_id}/skill/{identity}/level/{level}'})
    return rows


def extract(source,output):
    from tools.bundle_parser.map_assets import MapAssets
    from src.ui.character_profiles import atomic_write
    assets=MapAssets(Path(source)); strings=assets.node_root('String/CN/Skill')
    # Loading any skill resource exposes the owning bundle's complete catalog.
    assets.node_root('Skill/220')
    paths={path for env in assets.bundle_envs.values() for path in env.container}
    for env in assets.bundle_envs.values():
        for path in env.container:assets.json_envs.setdefault(path,env)
    groups=sorted({match.group(1) for path in paths if (match:=re.fullmatch(r'Assets/WzAssets/Json/Skill/(\d+)\.wzjson',path))},key=int)
    body=assets.node_root('Character/00002000')
    rows=[]
    for group in groups:rows.extend(skill_rows(group,assets.node_root(f'Skill/{group}'),strings,body))
    result={'version':1,'extracted_at':datetime.now(timezone.utc).isoformat(),'source':str(Path(source).resolve()),
            'bundles':assets.bundle_info,'nodes':assets.node_sources,'skills':rows}
    atomic_write(Path(output),json.dumps(result,ensure_ascii=False,indent=2).encode('utf-8'))
    return result


def main():
    from tools.bundle_parser.maple_bundle import DEFAULT_SOURCE
    parser=argparse.ArgumentParser(description='提取职业技能名称和 WZ 原始范围')
    parser.add_argument('--source',default=DEFAULT_SOURCE)
    parser.add_argument('--output',type=Path,default=Path('data/skills/catalog.json'))
    args=parser.parse_args();result=extract(args.source,args.output)
    print(f"提取 {len(result['skills'])} 个技能到 {args.output}")

if __name__=='__main__':main()
