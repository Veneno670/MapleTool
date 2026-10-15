"""按扫荡所选技能重算攻击框，不修改M4发布的感知快照。"""
from src.common.skills import selected_skill
from src.combat.targeting import coverage_at, live_mobs


from src.common.skills import facing_skill


def sweep_cast_view(perception, cfg, direction=None):
    """行进中方向技能只命中前侧；站定保留双侧交给施法器转身。"""
    view = dict(perception or {})
    skill = selected_skill(cfg)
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
        m['in_range'] = inside
        mobs.append(m)
    view['mobs'] = mobs
    return view
