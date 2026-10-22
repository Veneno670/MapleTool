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


def cast_interval_s(cfg, skill_name=None):
    """Configured repeat interval and explicit WZ cooldown; no universal floor."""
    skill = cfg['skills'][skill_name] if skill_name else selected_skill(cfg)
    interval = float(skill['cast_interval_ms'])
    cooldown = float(skill.get('cooldown_ms') or 0)
    override = float(cfg['combat'].get('cooldown_ms', 0))
    if (not all(math.isfinite(v) for v in (interval, cooldown, override))
            or interval <= 0 or cooldown < 0 or override < 0):
        raise ValueError('技能间隔必须为有限正数，冷却必须为有限非负数')
    return max(interval, cooldown, override) / 1000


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
                cast_interval_source=row.get('cast_interval_source') or
                    ('configured' if row.get('cast_interval_ms') is not None else 'fallback'),
                cooldown_ms=row.get('cooldown_ms'), cooldown_source=row.get('cooldown_source'),
                effect_duration_ms=row.get('effect_duration_ms'), effect_source=row.get('effect_source'),
                action=row.get('action'), action_duration_ms=row.get('action_duration_ms'),
                action_source=row.get('action_source'),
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


def intersects(box, bounds, x, y, min_overlap_area=0):
    try:
        if not box or len(box) != 4:
            return False
        bx, by, bw, bh = box
        left, top, right, bottom = bounds
        width = max(0., min(bx+bw, x+right)-max(bx, x+left))
        height = max(0., min(by+bh, y+bottom)-max(by, y+top))
        return (all(math.isfinite(v) for v in box) and bw > 0 and bh > 0
                and width > 0 and height > 0 and width*height >= min_overlap_area)
    except (TypeError, ValueError):
        return False


def hit_bounds(skill, direction='right', error_world=None):
    """命中判定框（相对脚底，世界像素）；位置有误差时按误差内缩，内缩为空返回 None。

    位置估计的误差必须在**所有**命中判定处生效：感知首判、技能泛化重算、
    朝向重算、首次施法与持续按键都调用这里，不能各写一套（02A §9.1）。
    """
    left, top, right, bottom = attack_bounds(skill, direction)
    if error_world is None:
        return left, top, right, bottom
    try:
        ex, ey = (float(v) for v in error_world)
    except (TypeError, ValueError, OverflowError):
        return None
    if not (math.isfinite(ex) and math.isfinite(ey)) or ex < 0 or ey < 0:
        return None
    left, top, right, bottom = left+ex, top+ey, right-ex, bottom-ey
    return (left, top, right, bottom) if right > left and bottom > top else None


def perception_inset(perception):
    """感知快照里的位置误差内缩量（世界像素）。

    缺失（旧快照/无定点估计）返回 (0, 0)；存在但非法（NaN/负数/长度错）返回 None，
    调用方必须失败关闭，不能把无效误差当成零误差。
    """
    attack = (perception or {}).get('attack') or {}
    value = attack.get('error_world')
    if value is None:
        return (0., 0.)
    try:
        ex, ey = (float(v) for v in value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not (math.isfinite(ex) and math.isfinite(ey)) or ex < 0 or ey < 0:
        return None
    return (ex, ey)


def horizontal_reach(skill):
    """Reach to either side after turning, including origin offset and near gaps."""
    boxes = [attack_bounds(skill, d) for d in ('left', 'right')]
    return max(0., min(-min(b[0] for b in boxes), max(b[2] for b in boxes)))
