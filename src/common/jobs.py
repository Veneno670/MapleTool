"""职业编号、中文名与职业系别（冒险家 + 骑士团）。

系别由职业编号推出：冒险家 100/200/300/400/500 段分别是战士、魔法师、弓箭手、飞侠、海盗；
骑士团 1100–1500 段同理（魂骑士、炎术士、风灵使者、夜行者、奇袭者）。
攻击盲区（贴身打不到）只出现在飞侠系和弓箭手系的远程技能上，魔法师等其他系别不启用盲区处理。
"""

JOB_NAMES = {0: '新手', 100: '战士', 110: '剑客', 111: '勇士', 112: '英雄', 120: '准骑士', 121: '骑士', 122: '圣骑士',
             130: '枪战士', 131: '龙骑士', 132: '黑骑士', 200: '魔法师', 210: '法师（火，毒）', 211: '巫师（火，毒）',
             212: '魔导师（火，毒）', 220: '法师（冰，雷）', 221: '巫师（冰，雷）', 222: '魔导师（冰，雷）',
             230: '牧师', 231: '祭司', 232: '主教',
             300: '弓箭手', 310: '猎人', 311: '射手', 312: '神射手', 320: '弩弓手', 321: '游侠', 322: '箭神',
             400: '飞侠', 410: '刺客', 411: '无影人', 412: '隐士', 420: '侠客', 421: '独行客', 422: '侠盗',
             500: '海盗', 510: '拳手', 511: '斗士', 512: '冲锋队长', 520: '火枪手', 521: '大副', 522: '船长',
             1000: '初心者', 1100: '魂骑士', 1110: '魂骑士', 1111: '魂骑士', 1112: '魂骑士',
             1200: '炎术士', 1210: '炎术士', 1211: '炎术士', 1212: '炎术士',
             1300: '风灵使者', 1310: '风灵使者', 1311: '风灵使者', 1312: '风灵使者',
             1400: '夜行者', 1410: '夜行者', 1411: '夜行者', 1412: '夜行者',
             1500: '奇袭者', 1510: '奇袭者', 1511: '奇袭者', 1512: '奇袭者'}
JOB_IDS = {name: job for job, name in JOB_NAMES.items()}
FAMILIES = {1: 'warrior', 2: 'magician', 3: 'bowman', 4: 'thief', 5: 'pirate'}


def job_name(job_id):
    return JOB_NAMES.get(int(job_id), f'职业 {job_id}')


def job_family(job):
    """职业编号或中文名 → 系别（'thief' 等）；认不出返回 None。"""
    job_id = JOB_IDS.get(job) if isinstance(job, str) else job
    if type(job_id) is not int or job_id < 0:
        return None
    if job_id in (0, 1000):
        return 'beginner'
    if job_id >= 2000:          # 战神等其他职业群暂不归类
        return None
    return FAMILIES.get(job_id % 1000 // 100)


def skill_job(skill_id):
    """技能编号的前几位就是职业编号（双飞斩 4001344 → 400）。"""
    return int(skill_id) // 10000 if type(skill_id) is int and skill_id >= 0 else None


def character_family(cfg, skill=None):
    """角色系别：优先用配置里的职业名，认不出时退回主攻技能所属职业。"""
    family = job_family(cfg.get('character', {}).get('job'))
    if family is None and skill is not None:
        family = job_family(skill_job(skill.get('skill_id')))
    return family
