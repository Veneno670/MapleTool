"""Shared skill selection and geometry. Runtime rectangles face right.

WZ rectangles are authored facing left. Keep their source coordinates separately
and normalize once, so perception and every combat strategy agree.
"""
from copy import deepcopy
import math


def selected_skill(cfg):
    name = cfg.get('combat', {}).get('skill', 'thunderbolt')
    try:
        return cfg['skills'][name]
    except KeyError as exc:
        raise ValueError(f'主攻技能配置不存在：{name}') from exc


def valid_range(box):
    try:
        lt, rb = box['lt'], box['rb']
        return (len(lt) == len(rb) == 2
                and all(type(v) in (int, float) and math.isfinite(v) for v in (*lt, *rb))
                and lt[0] < rb[0] and lt[1] < rb[1])
    except (TypeError, KeyError):
        return False


def wz_runtime_skill(row):
    raw = deepcopy(row['range'])
    if not valid_range(raw):
        raise ValueError('技能缺少有效的 WZ 矩形范围')
    count = row.get('mob_count') if row.get('mob_count') is not None else 1
    interval = row.get('cast_interval_ms') if row.get('cast_interval_ms') is not None else 870
    if type(count) not in (int, float) or not math.isfinite(count) or count < 1 or int(count) != count:
        raise ValueError('技能目标数必须为正整数')
    if type(interval) not in (int, float) or not math.isfinite(interval) or interval <= 0:
        raise ValueError('技能施法间隔必须为正数')
    lt, rb = raw['lt'], raw['rb']
    directional = not math.isclose(lt[0], -rb[0], abs_tol=1e-9)
    return dict(skill_id=row['skill_id'], level=row['level'],
                range={'lt': [-rb[0], lt[1]], 'rb': [-lt[0], rb[1]]},
                source_range=raw, range_basis='right', range_source='wz',
                key='attack', origin_offset=[0, 0], needs_facing=directional,
                mob_count=int(count), mp_cost=row.get('mp_cost'),
                cast_interval_ms=interval,
                calibrated=False, runtime_supported=True, source_node=row['source_node'])


def migrate_wz_skill(skill):
    """Upgrade persisted pre-normalization WZ profiles without touching calibration."""
    if not skill.get('source_node') or not skill.get('range') or skill.get('calibrated'):
        return skill
    if skill.get('range_basis') != 'right':
        normalized = wz_runtime_skill(skill)
        skill.update(normalized)
    skill['runtime_supported'] = True
    skill.setdefault('cast_interval_ms', 870)
    if not skill.get('mob_count'):
        skill['mob_count'] = 1
    return skill


def facing_skill(skill, direction):
    if direction not in ('left', 'right'):
        raise ValueError('朝向必须为 left/right')
    if not skill.get('needs_facing'):
        return skill
    limits = skill.get('range', skill)
    lt, rb = limits['lt'], limits['rb']
    ox, oy = skill.get('origin_offset', (0, 0))
    box = {'lt': [-rb[0], lt[1]], 'rb': [-lt[0], rb[1]]} if direction == 'left' else {'lt': lt, 'rb': rb}
    return dict(skill, range=box, origin_offset=[-ox if direction == 'left' else ox, oy], needs_facing=False)


def attack_bounds(skill, direction='right', inset=0):
    oriented = facing_skill(skill, direction)
    lt, rb = oriented.get('range', oriented)['lt'], oriented.get('range', oriented)['rb']
    ox, oy = oriented.get('origin_offset', (0, 0))
    # A configured approach margin must not erase short/narrow skill boxes.
    ix = min(max(0, inset), (rb[0]-lt[0])/4)
    iy = min(max(0, inset), (rb[1]-lt[1])/4)
    return lt[0]+ox+ix, lt[1]+oy+iy, rb[0]+ox-ix, rb[1]+oy-iy


def intersects(box, bounds, x, y):
    try:
        if not box or len(box) != 4:
            return False
        bx, by, bw, bh = box
        left, top, right, bottom = bounds
        return (all(math.isfinite(v) for v in box) and bw > 0 and bh > 0
                and bx < x+right and bx+bw > x+left
                and by < y+bottom and by+bh > y+top)
    except (TypeError, ValueError):
        return False


def horizontal_reach(skill):
    """Reach to either side after turning, including origin offset and near gaps."""
    boxes = [attack_bounds(skill, d) for d in ('left', 'right')]
    return max(0., min(-min(b[0] for b in boxes), max(b[2] for b in boxes)))
