"""单帧匹配与指标汇总（纯函数，便于测试）。

匹配不分种类、一对一、按 IoU 从高到低贪心；可配对条件是 IoU ≥ 0.3 或两框中心互相落在对方框内
（人工补画的框是可见部分，检测框是模板整身框，半出屏/遮挡时 IoU 偏低，用中心互含兜底）。

活怪标签（alive）：
- 同种活体检测 → TP（记录中心误差）
- 同种死亡动作检测 → FN（alive_as_dead：会被当成已死，不打）
- 别的种类 → FN + FP（wrong_species）
- 没配上 → FN
死怪标签（dead）：死亡动作检测配上不计分；活体检测配上 → FP（dead_as_alive：会对尸体出手）。
ignore 标签（不确定/UI 区）：配上的检测不算 FP，没配上也不算 FN。
没配上的活体检测 → FP；没配上的死亡动作检测只计数（stray_die）。
"""
from __future__ import annotations

from collections import defaultdict
import statistics


def iou(a, b) -> float:
    w = max(0., min(a[0]+a[2], b[0]+b[2]) - max(a[0], b[0]))
    h = max(0., min(a[1]+a[3], b[1]+b[3]) - max(a[1], b[1]))
    inter = w*h
    union = a[2]*a[3] + b[2]*b[3] - inter
    return inter/union if union > 0 else 0.


def center(box):
    return box[0] + box[2]/2, box[1] + box[3]/2


def contains_center(outer, inner) -> bool:
    cx, cy = center(inner)
    return outer[0] <= cx <= outer[0]+outer[2] and outer[1] <= cy <= outer[1]+outer[3]


def pairable(det_box, gt_box) -> bool:
    return iou(det_box, gt_box) >= .3 or (contains_center(det_box, gt_box) and contains_center(gt_box, det_box))


def overlaps(box, region) -> bool:
    x, y, w, h = region
    return box[0] < x+w and box[0]+box[2] > x and box[1] < y+h and box[1]+box[3] > y


def is_dead_action(action) -> bool:
    return str(action).startswith('die')


def match_frame(labels, detections, exclude=()):
    """labels：标注 dict；detections：dict(mob_id, bbox, action, score)。返回事件列表。

    事件：{'kind', 'gt'?, 'det'?}，kind ∈ tp / fn / fp / alive_as_dead / wrong_species /
    dead_as_alive / dead_ok / dead_missed / ignored / stray_die。
    """
    gts = []
    for label in labels:
        ignore = label.get('ignore') or any(overlaps(label['bbox'], r) for r in exclude)
        gts.append({**label, 'ignore': bool(ignore)})
    pairs = sorted(((iou(d['bbox'], g['bbox']), i, j) for i, d in enumerate(detections)
                    for j, g in enumerate(gts) if pairable(d['bbox'], g['bbox'])), reverse=True)
    det_used, gt_used, events = set(), set(), []
    for _, i, j in pairs:
        if i in det_used or j in gt_used:
            continue
        det_used.add(i)
        gt_used.add(j)
        det, gt = detections[i], gts[j]
        dead_det = is_dead_action(det['action'])
        if gt['ignore']:
            kind = 'ignored'
        elif gt.get('state', 'alive') == 'dead':
            kind = 'dead_ok' if dead_det else 'dead_as_alive'
        elif det['mob_id'] != gt['mob_id']:
            kind = 'wrong_species'
        else:
            kind = 'alive_as_dead' if dead_det else 'tp'
        events.append({'kind': kind, 'gt': gt, 'det': det})
    for j, gt in enumerate(gts):
        if j not in gt_used and not gt['ignore']:
            events.append({'kind': 'dead_missed' if gt.get('state', 'alive') == 'dead' else 'fn', 'gt': gt})
    for i, det in enumerate(detections):
        if i not in det_used:
            events.append({'kind': 'stray_die' if is_dead_action(det['action']) else 'fp', 'det': det})
    return events


FP_KINDS = ('fp', 'wrong_species', 'dead_as_alive')
FN_KINDS = ('fn', 'alive_as_dead', 'wrong_species')


class Group:
    def __init__(self):
        self.counts = defaultdict(int)
        self.dx, self.dy = [], []

    def add(self, kind, side=None, event=None):
        """side：'gt' 只计召回侧，'det' 只计精确率侧，None 两侧都计。"""
        tp = kind == 'tp'
        if tp and side != 'det':
            self.counts['tp'] += 1
            (gx, gy), (px, py) = center(event['gt']['bbox']), center(event['det']['bbox'])
            self.dx.append(px - gx)
            self.dy.append(py - gy)
        if tp and side == 'det':
            self.counts['tp_det'] += 1
        if kind in FN_KINDS and side != 'det':
            self.counts['fn'] += 1
        if kind in FP_KINDS and side != 'gt':
            self.counts['fp'] += 1
        if kind not in ('tp', 'fp', 'fn') and (side != 'det' or event is None or event.get('gt') is None):
            self.counts[kind] += 1     # 两侧都加的事件，类别计数只在标注侧记一次

    def summary(self):
        c = self.counts
        tp, fp, fn = c['tp'], c['fp'], c['fn']
        tp_det = c['tp_det'] or tp
        precision = tp_det/(tp_det+fp) if tp_det+fp else None
        recall = tp/(tp+fn) if tp+fn else None
        f1 = 2*precision*recall/(precision+recall) if precision and recall else None
        result = {'tp': tp, 'fp': fp, 'fn': fn, 'precision': precision, 'recall': recall, 'f1': f1,
                  **{k: v for k, v in c.items() if k not in ('tp', 'fp', 'fn', 'tp_det')}}
        if self.dx:
            ax = sorted(abs(v) for v in self.dx)
            result['center_dx_median'] = statistics.median(ax)
            result['center_dx_p90'] = ax[min(len(ax)-1, int(.9*len(ax)))]
            result['center_dy_median'] = statistics.median(sorted(abs(v) for v in self.dy))
        return result


def aggregate(frames):
    """frames：[{'map_id', 'tags', 'events'}] → {分组名: 指标}。

    分组：all、map:<id>、mob:<id>（误报记在检测种类，漏检记在标注种类）、
    tag:<帧标签>（两侧都计）、label:<单怪标签>（只看召回）。
    """
    groups = defaultdict(Group)
    for frame in frames:
        frame_keys = ['all', f"map:{frame['map_id']}"] + [f'tag:{t}' for t in frame.get('tags', [])]
        for event in frame['events']:
            kind = event['kind']
            for key in frame_keys:
                groups[key].add(kind, event=event)
            gt, det = event.get('gt'), event.get('det')
            if gt is not None:
                groups[f"mob:{gt['mob_id']}"].add(kind, side='gt', event=event)
                for tag in gt.get('tags', []):
                    groups[f'label:{tag}'].add(kind, side='gt', event=event)
            if det is not None:
                groups[f"mob:{det['mob_id']}"].add(kind, side='det', event=event)
    result = {}
    for key, group in sorted(groups.items(), key=lambda kv: _order(kv[0])):
        result[key] = summary = group.summary()
        if key.startswith('label:'):          # 单怪标签只有标注侧，精确率无意义
            summary['precision'] = summary['f1'] = None
    return result


def _order(key):
    prefix = key.split(':', 1)[0]
    return ({'all': 0, 'map': 1, 'mob': 2, 'tag': 3, 'label': 4}.get(prefix, 9), key)


def percentile(values, q):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered)-1, int(q*len(ordered)))]
