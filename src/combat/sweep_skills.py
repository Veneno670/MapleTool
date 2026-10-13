"""按扫荡所选技能重算攻击框，不修改M4发布的感知快照。"""
from src.combat.targeting import coverage_at, live_mobs


def facing_skill(skill, direction):
    """沿用M4的左向镜像/原点偏移，方向技能只保留行进侧技能框。"""
    if not skill.get('needs_facing'):
        return skill
    lt, rb = skill['range']['lt'], skill['range']['rb']
    ox, oy = skill['origin_offset']
    if direction == 'left':
        left, right, ox = -rb[0], min(0., -lt[0]), -ox
    else:
        left, right = max(0., lt[0]), rb[0]
    return dict(skill, range={'lt': [left, lt[1]], 'rb': [right, rb[1]]}, origin_offset=[ox, oy])


def sweep_cast_view(perception, cfg, direction=None):
    """行进中方向技能只命中前侧；站定保留双侧交给施法器转身。"""
    view = dict(perception or {})
    skill = cfg['skills'][cfg.get('combat', {}).get('skill', 'thunderbolt')]
    directions = (direction,) if direction in ('left', 'right') else ('left', 'right')
    skills = [facing_skill(skill, d) for d in directions]
    pose = view.get('pose', {})
    valid = {m['track_id'] for m in live_mobs(view)}
    mobs = []
    for original in view.get('mobs', []):
        m = dict(original)
        inside = m.get('track_id') in valid
        if inside:
            inside = any(coverage_at([m], pose['x'], pose['feet_y'], box, 0) for box in skills)
            if inside and skill.get('needs_facing') and direction in ('left', 'right'):
                inside = (m['world'][0] <= pose['x'] if direction == 'left'
                          else m['world'][0] >= pose['x'])
        m['in_range'] = inside
        mobs.append(m)
    view['mobs'] = mobs
    return view
