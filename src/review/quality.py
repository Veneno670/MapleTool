"""Session quality computed from archived evidence, never from a running core."""
from collections import Counter
import math

from src.combat.action_result import action_outcome
from src.common.session_review import coverage
from src.review.archive import number


class Samples:
    def __init__(self):
        self.n = 0
        self.total = 0.
        self.bins = Counter()
        self.peak = None

    def add(self, value, histogram=False):
        if number(value) and value >= 0:
            self.total += value
            self.n += 1
            self.peak = max(value, self.peak or 0)
            if histogram:
                self.bins[min(60000, math.ceil(value))] += 1

    def mean(self):
        return round(self.total / self.n, 3) if self.n else None

    def p95(self):
        n = 0
        for upper, count in sorted(self.bins.items()):
            n += count
            if n >= self.n * .95:
                return upper


def analyze(archive, session, cancel=None, progress=None):
    counts, actions = Counter(), Counter()
    timeline, issues = [], archive.issues + session.issues
    confirmed, kills = set(), set()
    cpu, rss, perception, localization, returns = (Samples() for _ in range(5))
    first_health = True
    for row in archive.rows(session.start, session.end, cancel, progress, session=session):
        t, kind, d = row['wall_time'], row['kind'], row['data']
        active = session.contains(t)
        if kind == 'event':
            name = d.get('kind') or d.get('type') or 'unknown'
            reason = d.get('reason') or d.get('failure') or d.get('end_reason') or ''
            counts[name] += 1
            if name == 'action_result' and not d.get('after_stop'):
                outcome = d.get('outcome') or action_outcome(d)
                actions[outcome] += 1
                if outcome == 'failed':
                    name = 'action_failed'
            if name == 'estimated_kill' and active and d.get('track_id') is not None:
                kills.add(d['track_id'])
            if name == 'return_episode':
                if d.get('returned') is True:
                    returns.add(d.get('duration_s'))
                    counts['returned'] += 1
                elif d.get('returned') is False and d.get('end_reason') != 'user_stop':
                    counts['return_failed'] += 1
            if name in ('session_start', 'session_stop', 'session_pause', 'session_resume',
                        'return_episode', 'action_failed', 'recovery_started', 'recovery_failed',
                        'recovery_succeeded', 'map_changed', 'phantom_key_resync'):
                counts['markers'] += 1
                if len(timeline) < 5000:
                    timeline.append(dict(time=t, event=name, reason=str(reason)[:200]))
        elif active and kind == 'perception':
            perception.add(d.get('processing_ms'), True)
            visual = (d.get('published') or {}).get('visual')
            if isinstance(visual, bool):
                counts['visual'] += int(visual)
                counts['assessed'] += 1
        elif active and kind == 'localization':
            localization.add(d.get('processing_ms'), True)
        elif active and kind == 'health':
            process = d.get('process') or {}
            if not first_health:
                cpu.add(process.get('cpu_percent'))
            first_health = False
            memory = process.get('rss_bytes')
            if number(memory):
                rss.add(memory / 2**20)
        elif active and kind == 'mob_tracks':
            counts['tracks'] += 1
            for mob in d.get('mobs') or []:
                if isinstance(mob, list) and len(mob) > 6 and str(mob[6]).startswith('die'):
                    confirmed.add(mob[0])
    expected = session.stop.get('actions')
    if expected is not None and Counter(expected) != actions:
        issues.append('动作明细与停止汇总不一致')
    duration = session.end - session.start
    cov = coverage(kills, confirmed)
    visual = counts['visual']/counts['assessed'] if counts['assessed'] else None
    attempted = actions['done'] + actions['failed']
    metrics = dict(total_s=round(duration, 3), active_s=round(session.active, 3),
                   paused_s=round(duration-session.active, 3),
                   done=actions['done'], interrupted=actions['interrupted'], failed=actions['failed'],
                   failed_pct=round(actions['failed']*100/attempted, 2) if attempted else None,
                   recoveries=counts['recovery_started'], recovery_failed=counts['recovery_failed'],
                   returns=counts['return_episode'], return_failed=counts['return_failed'],
                   return_mean_s=returns.mean(), cpu_mean_pct=cpu.mean(),
                   rss_peak_mib=round(rss.peak, 1) if rss.n else None,
                   localization_p95_ms=localization.p95(), perception_p95_ms=perception.p95(),
                   visual_pct=round(visual*100, 2) if visual is not None else None,
                   coverage_pct=round(cov*100, 2) if cov is not None else None)
    checks = []
    def check(label, value, standard, missing):
        why = '记录不完整' if issues else '有效时长不足 5 分钟' if session.active < 300 else ''
        if value is None:
            why = missing
        checks.append(dict(label=label, verdict='跳过' if why else '通过' if value else '不通过',
                           detail=why or standard))

    check('视觉定位占比', None if visual is None else visual >= .85, '≥ 85%', '没有视觉定位样本')
    check('确认死亡覆盖率', None if cov is None else cov >= .95, '≥ 95%',
          '没有确认死亡样本' if counts['tracks'] else '未采集轨迹')
    check('回台结果', not counts['return_failed'] if counts['returned'] + counts['return_failed'] else None,
          '无非手动停止的失败', '没有可判定的回台结果')
    check('脱困结果', not counts['recovery_failed'] if counts['recovery_succeeded'] + counts['recovery_failed']
          else None, '没有脱困失败', '没有脱困结果')
    return dict(run=archive.path.name, version=archive.version, start=session.start,
                map_id=session.info.get('map_id'), route=session.info.get('route'),
                stop=session.stop.get('reason'), issues=issues, metrics=metrics, checks=checks,
                samples=dict(visual=counts['assessed'], tracks=counts['tracks'], confirmed=len(confirmed),
                             matched=len(confirmed & kills), cpu=cpu.n, perception=perception.n,
                             localization=localization.n), timeline=timeline,
                omitted=counts['markers']-len(timeline))


def context(archive, session, t, cancel=None):
    """Return recorded samples only. Do not interpolate or expose full payloads."""
    for row in archive.rows(max(session.start, t-10), min(session.end, t+10), cancel, session=session):
        d, kind = row['data'], row['kind']
        if kind not in ('localization', 'perception', 'event'):
            continue
        pose = d.get('pose') or {}
        yield (round(row['wall_time']-t, 3), d.get('kind', kind), d.get('frame_id'),
               pose.get('platform', d.get('platform')), pose.get('x', d.get('x')), pose.get('feet_y'),
               d.get('reason') or d.get('outcome') or (d.get('self') or {}).get('position')
               or pose.get('reason') or '')
