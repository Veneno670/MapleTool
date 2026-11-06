"""Read installed WZJS skills; raw source ranges are not runtime calibration."""
import argparse
from datetime import datetime,timezone
import json
import math
from pathlib import Path
import re

from src.common.jobs import JOB_NAMES, job_name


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


# 飞镖类技能 WZ 里没有 lt/rb，射程取 meowdb（国际服 Classic）的目标搜索规则，按相关技能全满计算：
# 从身前 near 处开始找怪，最远 = base + 加成技能满级 range（国服 Bundle）；垂直以脚上 28px 为中线，
# 每往前 4px 上下各宽 1px，最远 400px 时为脚上 124 / 脚下 68（半高 = (d-16)/4）。
PROJECTILE_RANGES={
    4001344:{'near':65,'base':200,'bonus':'4000001','center_y':-28,'slope':.25,'half_at_zero':-4,  # 双飞斩 + 远程暗器
             'note':'meowdb lucky-seven：身前 65px 起分段找怪，射程 200 + 远程暗器满级加成'},
}
# 主攻技能只列攻击类；轻功、冒险岛勇士这类增益没有这些字段（受击目标数、伤害、攻击次数、飞镖数、熟练度）。
ATTACK_FIELDS=('mobCount','damage','attackCount','bulletCount','mastery')


def _max_level_value(node,identity,key):
    levels=(node.get('skill',{}).get(str(identity)) or {}).get('level') or {}
    valid=[int(k) for k,v in levels.items() if str(k).isdigit() and isinstance(v,dict)]
    value=levels[str(max(valid))].get(key) if valid else None
    return value if type(value) in (int,float) and math.isfinite(value) else None


def projectile_range(identity,node):
    """meowdb 规则的梯形射程：WZ 朝左坐标的外接矩形 + 近端上下沿；不是飞镖类技能返回 None。"""
    rule=PROJECTILE_RANGES.get(int(identity))
    if rule is None:return None
    bonus=_max_level_value(node,rule['bonus'],'range')
    if bonus is None:return None             # 加成技能缺数据就不猜射程
    near,far=rule['near'],rule['base']+bonus
    half=lambda d:rule['half_at_zero']+rule['slope']*d
    cy=rule['center_y']
    return ({'lt':[-far,cy-half(far)],'rb':[-near,cy+half(far)]},
            {'near_top':cy-half(near),'near_bottom':cy+half(near)},
            rule['note']+f'（远程暗器满级 +{bonus:g}px → 最远 {far:g}px）')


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
        shape={'range_source':'wz'} if box else {}
        if box is None and (projectile:=projectile_range(identity,node)):
            box,taper,note=projectile
            shape={'range_source':'meowdb','taper':taper,'range_note':note}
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
                     'job_id':int(job_id),'job':job_name(job_id),
                     'name':strings_item.get('Name',str(identity)), 'level':level,'range':box,**shape,
                     'attack':any(k in data for k in ATTACK_FIELDS),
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
    from src.bundle_parser.map_assets import MapAssets
    from src.common.profiles import atomic_write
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
    from src.bundle_parser.maple_bundle import DEFAULT_SOURCE
    parser=argparse.ArgumentParser(description='提取职业技能名称和 WZ 原始范围')
    parser.add_argument('--source',default=DEFAULT_SOURCE)
    parser.add_argument('--output',type=Path,default=Path('data/skills/catalog.json'))
    args=parser.parse_args();result=extract(args.source,args.output)
    print(f"提取 {len(result['skills'])} 个技能到 {args.output}")

if __name__=='__main__':main()
