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
    shape = {}
    if row.get('taper'):
        # 梯形只描述上下沿，与朝向无关，原样带上（来源见 range_source / range_note）
        shape = dict(taper=deepcopy(row['taper']), range_note=row.get('range_note'))
    return dict(skill_id=row['skill_id'], level=row['level'],
                range={'lt': [-rb[0], lt[1]], 'rb': [-lt[0], rb[1]]}, **shape,
                source_range=raw, range_basis='right', range_source=row.get('range_source') or 'wz',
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


class Bounds(tuple):
    """(left, top, right, bottom)，相对脚底的世界像素。

    taper 为空时就是这个矩形；不为空时是梯形（如双飞斩的飞镖搜索范围），矩形只是外接框，
    上下沿随离技能原点的横向距离 d 线性变化：top = y + at + kt*d，bottom = y + ab + kb*d，
    taper = (ox, at, kt, ab, kb)。d 取绝对值，所以左右朝向共用同一组系数。
    """
    taper = None


def _bounds(values, taper=None):
    result = Bounds(values)
    result.taper = taper
    return result


def _taper_lines(skill, lt, rb, ox, oy):
    """技能 taper（近端上下沿）+ 矩形（远端上下沿）→ 上下沿直线系数；没有 taper 返回 None。"""
    taper = skill.get('taper')
    if not taper:
        return None
    try:
        near_top, near_bottom = float(taper['near_top']), float(taper['near_bottom'])
    except (TypeError, KeyError, ValueError) as exc:
        raise ValueError('技能梯形范围无效') from exc
    if lt[0] < 0 < rb[0] or not (math.isfinite(near_top) and math.isfinite(near_bottom)) or near_top >= near_bottom:
        raise ValueError('技能梯形范围无效：只能在角色一侧，近端上沿须高于下沿')
    near, far = sorted((abs(lt[0]), abs(rb[0])))
    kt = (lt[1]-near_top)/(far-near)
    kb = (rb[1]-near_bottom)/(far-near)
    return (ox, near_top+oy-kt*near, kt, near_bottom+oy-kb*near, kb)


def attack_bounds(skill, direction='right', inset=0):
    oriented = facing_skill(skill, direction)
    lt, rb = oriented.get('range', oriented)['lt'], oriented.get('range', oriented)['rb']
    ox, oy = oriented.get('origin_offset', (0, 0))
    # A configured approach margin must not erase short/narrow skill boxes.
    ix = min(max(0, inset), (rb[0]-lt[0])/4)
    iy = min(max(0, inset), (rb[1]-lt[1])/4)
    taper = _taper_lines(oriented, lt, rb, ox, oy)
    if taper is not None:
        taper = (taper[0], taper[1]+iy, taper[2], taper[3]-iy, taper[4])
    return _bounds((lt[0]+ox+ix, lt[1]+oy+iy, rb[0]+ox-ix, rb[1]+oy-iy), taper)


def _vertical_at(bounds, x_rel):
    """梯形在相对横坐标 x_rel 处的上下沿（相对脚底）；矩形直接返回上下边。"""
    taper = getattr(bounds, 'taper', None)
    if taper is None:
        return bounds[1], bounds[3]
    ox, at, kt, ab, kb = taper
    d = abs(x_rel-ox)
    return at+kt*d, ab+kb*d


def attack_polygon(bounds):
    """判定范围的四个顶点（相对脚底，顺时针）：矩形是四角，梯形是近端窄、远端宽。"""
    left, _, right, _ = bounds
    (lt, lb), (rt, rb) = _vertical_at(bounds, left), _vertical_at(bounds, right)
    return ((left, lt), (right, rt), (right, rb), (left, lb))


def intersects(box, bounds, x, y, min_overlap_area=0):
    try:
        if not box or len(box) != 4:
            return False
        bx, by, bw, bh = box
        left, top, right, bottom = bounds
        a, b = max(bx, x+left), min(bx+bw, x+right)
        width = max(0., b-a)
        if getattr(bounds, 'taper', None) is None:
            height = max(0., min(by+bh, y+bottom)-max(by, y+top))
            area = width*height
        else:
            # 上下沿随距离单调变宽或变窄，重叠段两端的高度里就有最大值；面积按两端平均估计。
            heights = []
            for wx in (a, b):
                t, btm = _vertical_at(bounds, wx-x)
                heights.append(max(0., min(by+bh, y+btm)-max(by, y+t)))
            height, area = max(heights), width*sum(heights)/2
        return (all(math.isfinite(v) for v in box) and bw > 0 and bh > 0
                and width > 0 and height > 0 and area >= min_overlap_area)
    except (TypeError, ValueError):
        return False


def hit_mode(cfg) -> str:
    """命中判定模式：foot（按怪物脚点横向进技能框 + 纵向身体高度有交集）或 overlap（旧外框面积擦边）。"""
    mode = str(((cfg or {}).get('combat') or {}).get('hit_mode', 'foot')).strip().lower()
    return 'overlap' if mode == 'overlap' else 'foot'


def hold_hysteresis_px(cfg) -> float:
    """按住连打期间允许怪物脚点小幅退到技能边界外多少像素仍不急着松键（仍要求本体框与技能框有重合）。"""
    raw = ((cfg or {}).get('combat') or {}).get('hold_hysteresis_px', 20.0)
    try:
        v = float(raw)
        return v if math.isfinite(v) and v > 0.0 else 0.0
    except (TypeError, ValueError):
        return 0.0


def foot_intersects(box, bounds, x, y, *, foot_x=None, x_margin=0.0):
    """按怪物脚点横向进入技能范围 + 纵向身体高度与技能高度有交集判定命中。

    - 横向：怪物脚点 x（默认取框底边中点）须落在 [x + left - x_margin, x + right + x_margin]；
    - 纵向：怪物身体高度 [by, by + bh] 与技能在该横向位置的上下沿有正重叠（兼容火精灵等浮空怪与梯形技能）；
    - x_margin > 0（连打防抖）时，仍额外要求怪物外框与未放宽的技能框至少有真实重合，绝不对彻底脱框的小怪空放。
    """
    try:
        if not box or len(box) != 4:
            return False
        bx, by, bw, bh = (float(v) for v in box)
        if not all(math.isfinite(v) for v in (bx, by, bw, bh, x, y)) or bw <= 0 or bh <= 0:
            return False
        left, top, right, bottom = bounds
        margin = max(0.0, float(x_margin))
        fx = bx + bw / 2.0 if foot_x is None else float(foot_x)
        if not math.isfinite(fx):
            return False
        if not (x + left - margin <= fx <= x + right + margin):
            return False
        if getattr(bounds, 'taper', None) is None:
            height = max(0.0, min(by + bh, y + bottom) - max(by, y + top))
        else:
            rel_x = min(max(fx - x, left), right)
            t, btm = _vertical_at(bounds, rel_x)
            height = max(0.0, min(by + bh, y + btm) - max(by, y + t))
        if height <= 0.0:
            return False
        if margin > 0.0:
            return intersects(box, bounds, x, y, 0.0)
        return True
    except (TypeError, ValueError):
        return False


def mob_intersects(box, bounds, x, y, min_overlap_area=0, *, mode='overlap', foot_x=None, hold_hysteresis_px=0.0):
    """统一的怪物命中判定入口：支持 foot（脚点进框 + 连打防抖）与 overlap（面积阈值）。"""
    if mode == 'foot':
        return foot_intersects(box, bounds, x, y, foot_x=foot_x, x_margin=hold_hysteresis_px)
    return intersects(box, bounds, x, y, min_overlap_area)


def hit_bounds(skill, direction='right', error_world=None):
    """命中判定框（相对脚底，世界像素）；位置有误差时按误差内缩，内缩为空返回 None。

    位置估计的误差必须在**所有**命中判定处生效：感知首判、技能泛化重算、
    朝向重算、首次施法与持续按键都调用这里，不能各写一套（02A §9.1）。
    """
    bounds = attack_bounds(skill, direction)
    if error_world is None:
        return bounds
    try:
        ex, ey = (float(v) for v in error_world)
    except (TypeError, ValueError, OverflowError):
        return None
    if not (math.isfinite(ex) and math.isfinite(ey)) or ex < 0 or ey < 0:
        return None
    left, top, right, bottom = bounds
    left, top, right, bottom = left+ex, top+ey, right-ex, bottom-ey
    taper = bounds.taper
    if taper is not None:
        taper = (taper[0], taper[1]+ey, taper[2], taper[3]-ey, taper[4])
    return _bounds((left, top, right, bottom), taper) if right > left and bottom > top else None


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


def near_gap(skill):
    """贴身打不到的距离：技能框离原点最近的横向距离（双飞斩从身前 65px 才开始找怪）；框跨过原点为 0。"""
    gaps = []
    for d in ('left', 'right'):
        left, _, right, _ = attack_bounds(skill, d)
        gaps.append(0. if left <= 0 <= right else min(abs(left), abs(right)))
    return min(gaps)
