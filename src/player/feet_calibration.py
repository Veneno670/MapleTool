"""从运行日志标定"名牌 → 脚底"偏移（角色模板 meta.json 的 feet_offset）。

两个参照都来自 map.json，是精确值：
- y：停稳贴地时，脚点 y 必须正好落在地面线（foothold）上；
- x：在绳子/梯子上时，脚点 x 必须正好等于绳子的 x。
只用名字、勋章行这两种强线索（它们和 feet_offset 直接挂钩），并且要有镜头坐标（world_camera）。

每次运行的 manifest 记着当时 meta.json 的 SHA-256；标定写回时把改之前的 SHA-256 和 feet_offset
记进 meta.json 的 feet_calibration.history，旧运行的样本就能换算到同一口径一起用。
2026-11-26 用 11-25/11-26 的日志核过：两份模板修正后，脚点都在"名字文字中心往左 2px、
文字下沿往上 20px"，见 default_feet_offset。
"""
from __future__ import annotations

import hashlib
import json
import math
import shutil
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

STRONG = ('name', 'medal')
GROUND_WINDOW = 10.     # 离地面线超过这么多就不算贴地样本（跳起、贴地判断滞后）
ROPE_MARGIN = (10., 5.)  # 绳子上下端各留一段，避开刚抓绳/刚下绳
MIN_SAMPLES = {'x': 30, 'y': 100}
MIN_SHARE = .8           # 众数（±1px）至少占这么多
MIN_MAP_SAMPLES = 15     # 某张图样本数够这么多才参与"各图一致"检查
MAX_CORRECTION = 15.     # 修正量超过这个值多半是哪里错了，只报告不写

# 经验值：脚点相对名牌截图左上角 = (文字中心 x − 2, 文字下沿 − 20)
TEXT_CENTER_DX = -2.
TEXT_BOTTOM_DY = -20.


def default_feet_offset(plate_size, text_box):
    """截模板时没点脚底用的默认值；返回 feet_offset（相对名牌截图中心）。plate_size=(宽, 高)。"""
    w, h = plate_size
    tx, ty, tw, th = text_box if text_box else (0, 0, w, h)
    return [tx+tw/2+TEXT_CENTER_DX-w/2, ty+th+TEXT_BOTTOM_DY-h/2]


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@dataclass
class Sample:
    axis: str          # 'x'（绳子）或 'y'（地面）
    map_id: str
    reason: str
    proposed: float    # 按这条样本算出的 feet_offset 在该轴上的值


@dataclass
class AxisResult:
    axis: str
    current: float
    samples: list = field(default_factory=list)
    proposed: float | None = None
    ok: bool = False
    why: str = ''
    share: float = 0.
    by_group: dict = field(default_factory=dict)   # (map, reason) -> (n, 众数)

    @property
    def correction(self):
        return None if self.proposed is None else self.proposed-self.current


@dataclass
class Report:
    meta_path: Path
    current: list
    runs_used: list
    runs_skipped: list
    axes: dict


# ---------- 地图几何 ----------

class MapGeometry:
    def __init__(self, maps_root):
        self.root = Path(maps_root)
        self._cache = {}

    def _load(self, map_id):
        if map_id not in self._cache:
            path = self.root/map_id/'map.json'
            grounds, ropes = [], {}
            if path.is_file():
                doc = json.loads(path.read_text(encoding='utf-8'))
                for f in doc.get('footholds') or ():
                    if f['x1'] != f['x2']:
                        a, b = sorted([(f['x1'], f['y1']), (f['x2'], f['y2'])])
                        grounds.append((a, b))
                for r in doc.get('ladderRopes') or ():
                    ropes[r['id']] = r
            self._cache[map_id] = (grounds, ropes)
        return self._cache[map_id]

    def ground_dy(self, map_id, x, y):
        """y 减去 x 处最近那条地面线的 y；x 处没有地面线返回 None。"""
        best = None
        for (x1, y1), (x2, y2) in self._load(map_id)[0]:
            if x1 <= x <= x2:
                d = y-(y1+(y2-y1)*(x-x1)/(x2-x1))
                if best is None or abs(d) < abs(best):
                    best = d
        return best

    def rope(self, map_id, rope_id):
        return self._load(map_id)[1].get(rope_id)


# ---------- 运行日志 ----------

def offsets_by_sha(meta_path):
    """meta.json 的各个历史版本（SHA-256）对应的 feet_offset。"""
    meta_path = Path(meta_path)
    meta = json.loads(meta_path.read_text(encoding='utf-8'))
    table = {sha256_file(meta_path): list(meta['feet_offset'])}
    for item in (meta.get('feet_calibration') or {}).get('history') or ():
        sha, before = item.get('meta_sha256_before'), item.get('feet_offset_before')
        if sha and isinstance(before, list) and len(before) == 2:
            table.setdefault(sha, list(before))
    return table


def run_meta_sha(run_dir, template_dir):
    """这次运行用的是不是这份模板；是的话返回当时 meta.json 的 SHA-256。"""
    try:
        manifest = json.loads((Path(run_dir)/'manifest.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    target = Path(template_dir).name
    for key, value in (manifest.get('character_template_sha256') or {}).items():
        parts = Path(key.replace('\\', '/')).parts
        if len(parts) >= 2 and parts[-1] == 'meta.json' and parts[-2] == target:
            return value
    return None


def _map_id_in(line):
    i = line.find('"map_id":"')
    if i < 0:
        return None
    j = line.find('"', i+10)
    return line[i+10:j] if j > i+10 else None


def samples_from_run(run_dir, offset, geometry):
    """一次运行里的标定样本；offset 是这次运行时的 feet_offset。"""
    out = []
    current_map = None
    for path in sorted(Path(run_dir).glob('records-*.jsonl')):
        with path.open(encoding='utf-8') as stream:
            for line in stream:
                if '"kind":"perception"' not in line[:40]:
                    current_map = _map_id_in(line) or current_map
                    continue
                if current_map is None or '"world_camera":null' in line:
                    continue
                try:
                    data = json.loads(line)['data']
                except (ValueError, KeyError):
                    continue
                sample = _sample(data, current_map, offset, geometry)
                if sample is not None:
                    out.append(sample)
    return out


def _sample(data, map_id, offset, geometry):
    me = data.get('self') or {}
    world = me.get('world_camera')
    reason = me.get('reason')
    if not world or reason not in STRONG or me.get('identity') != 'locked':
        return None
    if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in world):
        return None
    diag = me.get('diag') or {}
    rope_id = (data.get('pose') or {}).get('rope')
    if rope_id is not None:
        rope = geometry.rope(map_id, rope_id)
        if rope is None or not (rope['y1']+ROPE_MARGIN[0] <= world[1] <= rope['y2']-ROPE_MARGIN[1]):
            return None
        return Sample('x', map_id, reason, offset[0]-(world[0]-rope['x']))
    if diag.get('grounded') and diag.get('settled'):
        dy = geometry.ground_dy(map_id, world[0], world[1])
        if dy is None or abs(dy) > GROUND_WINDOW:
            return None
        return Sample('y', map_id, reason, offset[1]-dy)
    return None


# ---------- 统计与判定 ----------

def decide(axis, current, samples):
    result = AxisResult(axis, float(current), samples)
    if not samples:
        result.why = '没有样本' + ('（这几次运行里没爬过绳子/梯子）' if axis == 'x' else '（没有停稳贴地的名字/勋章行读数）')
        return result
    values = [s.proposed for s in samples]
    # 样本落在 0.5 的格点上（名牌中心是半像素）；按 0.5 取众数
    counts = Counter(round(v*2)/2 for v in values)
    mode = counts.most_common(1)[0][0]
    near = [v for v in values if abs(v-mode) <= 1.]
    result.share = len(near)/len(values)
    result.proposed = mode
    groups = defaultdict(list)
    for s in samples:
        groups[(s.map_id, s.reason)].append(round(s.proposed*2)/2)
    result.by_group = {k: (len(v), Counter(v).most_common(1)[0][0]) for k, v in sorted(groups.items())}
    per_map = defaultdict(list)
    for s in samples:
        per_map[s.map_id].append(round(s.proposed*2)/2)
    disagree = [m for m, v in per_map.items()
                if len(v) >= MIN_MAP_SAMPLES and abs(Counter(v).most_common(1)[0][0]-mode) > 1.]
    if len(values) < MIN_SAMPLES[axis]:
        result.why = f'样本不够（{len(values)} < {MIN_SAMPLES[axis]}）'
    elif result.share < MIN_SHARE:
        result.why = f'样本太分散（众数±1px 只占 {result.share:.0%}）'
    elif disagree:
        result.why = '各图结果不一致：' + '、'.join(disagree)
    elif abs(mode-current) > MAX_CORRECTION:
        result.why = f'修正量 {mode-current:+.1f}px 过大，多半是镜头或地图数据有问题'
    else:
        result.ok = True
        result.why = '已对齐' if mode == current else '建议修正'
    return result


def calibrate(meta_path, run_dirs, maps_root):
    meta_path = Path(meta_path)
    table = offsets_by_sha(meta_path)
    current = table[sha256_file(meta_path)]
    geometry = MapGeometry(maps_root)
    samples, used, skipped = [], [], []
    for run in run_dirs:
        sha = run_meta_sha(run, meta_path.parent)
        if sha is None:
            continue
        if sha not in table:
            skipped.append(Path(run).name)
            continue
        found = samples_from_run(run, table[sha], geometry)
        used.append((Path(run).name, len(found)))
        samples.extend(found)
    axes = {axis: decide(axis, current[i], [s for s in samples if s.axis == axis])
            for i, axis in enumerate(('x', 'y'))}
    return Report(meta_path, list(current), used, skipped, axes)


def apply(report, axes=('x', 'y'), now=None):
    """把判定通过的轴写回 meta.json（先备份）；返回 (新 feet_offset, 备份路径)，没东西可写返回 None。"""
    meta_path = report.meta_path
    new = list(report.current)
    changed = []
    for i, axis in enumerate(('x', 'y')):
        result = report.axes[axis]
        if axis in axes and result.ok and result.proposed != report.current[i]:
            new[i] = result.proposed
            changed.append(axis)
    if not changed:
        return None
    if sha256_file(meta_path) not in offsets_by_sha(meta_path) or \
            json.loads(meta_path.read_text(encoding='utf-8'))['feet_offset'] != report.current:
        raise ValueError('meta.json 在标定期间被改过，请重新运行')
    now = now or datetime.now(timezone.utc)
    stamp = now.strftime('%Y%m%d-%H%M%S')
    backup = meta_path.with_name(f'meta.before_feet_calib.{stamp}.json')
    shutil.copy2(meta_path, backup)
    meta = json.loads(meta_path.read_text(encoding='utf-8'))
    history = meta.setdefault('feet_calibration', {}).setdefault('history', [])
    history.append({
        'at': now.isoformat(),
        'meta_sha256_before': sha256_file(meta_path),
        'feet_offset_before': list(report.current),
        'feet_offset_after': new,
        'axes': changed,
        'samples': {a: len(report.axes[a].samples) for a in changed},
        'runs': [name for name, _ in report.runs_used],
    })
    meta['feet_offset'] = new
    temporary = meta_path.with_name('meta.tmp.json')
    temporary.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(meta_path)
    return new, backup


def format_report(report):
    lines = [f'模板：{report.meta_path.parent}',
             f'当前 feet_offset：[{report.current[0]:+.1f}, {report.current[1]:+.1f}]']
    if report.runs_used:
        lines.append('用到的运行：' + '，'.join(f'{name}（{n} 条）' for name, n in report.runs_used))
    else:
        lines.append('没有用这份模板跑过的运行日志')
    if report.runs_skipped:
        lines.append('跳过（模板被改过、又没有标定记录，口径对不上）：' + '，'.join(report.runs_skipped))
    names = {'x': 'x（绳子/梯子）', 'y': 'y（贴地）'}
    for axis in ('x', 'y'):
        r = report.axes[axis]
        lines.append('')
        lines.append(f'{names[axis]}：{len(r.samples)} 条样本')
        for (map_id, reason), (n, mode) in r.by_group.items():
            lines.append(f'    {map_id} {reason:6s} n={n:5d}  建议 {mode:+.1f}')
        if r.proposed is None:
            lines.append(f'  结论：{r.why}')
        else:
            lines.append(f'  建议值 {r.proposed:+.1f}（当前 {r.current:+.1f}，修正 {r.correction:+.1f}px，'
                         f'集中度 {r.share:.0%}）→ {"" if r.ok else "不建议写入："}{r.why}')
    return '\n'.join(lines)
