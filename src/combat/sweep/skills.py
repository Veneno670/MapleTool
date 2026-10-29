"""按扫荡所选技能重算攻击框，不修改M4发布的感知快照。"""
from src.common.skills import facing_skill, hit_bounds, intersects, perception_inset, selected_skill
from src.combat.targeting import live_mobs


def sweep_cast_view(perception, cfg, direction=None):
    """行进中方向技能只命中前侧；站定保留双侧交给施法器转身。

    重算时必须沿用感知给出的位置误差内缩量：以完整技能范围覆盖保守判定会让
    “位置不确定时不打边缘目标”的结论失效（02A §9.1）。
    """
    view = dict(perception or {})
    skill = selected_skill(cfg)
    directions = (direction,) if direction in ('left', 'right') else ('left', 'right')
    inset = perception_inset(view)
    bounds = []
    if inset is not None:
        for d in directions:
            box = hit_bounds(facing_skill(skill, d), 'right', inset if inset != (0., 0.) else None)
            if box is not None:
                bounds.append(box)
    pose = view.get('pose', {})
    valid = {m['track_id'] for m in live_mobs(view)}
    mobs = []
    for original in view.get('mobs', []):
        m = dict(original)
        inside = m.get('track_id') in valid and bool(bounds)
        if inside:
            inside = any(intersects(m.get('world_bbox'), box, pose['x'], pose['feet_y'],
                                    m.get('min_overlap_area', 0)) for box in bounds)
        m['in_range'] = inside
        mobs.append(m)
    view['mobs'] = mobs
    return view
