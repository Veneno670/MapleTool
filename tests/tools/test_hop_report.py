import json

from scripts.diagnostics.hop_report import report


def _result(steps, owner='sweep'):
    return {'kind': 'event', 'monotonic': 1., 'data': {'type': 'combat', 'kind': 'action_result', 'owner': owner,
                                                       'motion_steps': steps}}


def test_hop_report_counts_every_mode_and_deduplicates(tmp_path):
    jump = {'edge': 7, 'from': 20, 'to': 19, 'action': 'jump'}
    climb = {'edge': 9, 'from': 21, 'to': 17, 'action': 'climb_up'}
    ok_jump = dict(jump, ok=True, elapsed=1.2, samples=[[10., 0, 0, 20, None, '']])
    rows = [_result([ok_jump]), _result([ok_jump]),           # 同一跳在两条记录里：只算一次
            _result([dict(jump, ok=False, elapsed=4., reason='到达 P19 后被击退到 P20',
                          samples=[[20., 0, 0, 20, None, '']])], owner='unstuck'),
            _result([dict(climb, ok=False, elapsed=3.4, reason='爬绳 1.5s 没有进展（重按一次仍不动）',
                          samples=[[30., 0, 0, 21, None, '']])])]
    (tmp_path/'records-000001.jsonl').write_text(
        ''.join(json.dumps(r, ensure_ascii=False)+'\n' for r in rows), encoding='utf-8')
    text = report([tmp_path])
    assert '移动动作 3 跳，成功 1/3' in text
    assert '| 到达后被击退 | 1 |' in text and '| 爬绳没有进展 | 1 |' in text
    assert '| P20→P19 jump | 2 | 1/2 | 2.6s | 4.0s | 到达 P19 后被击退到 P20×1 |' in text


def test_hop_report_summarises_cast_latency(tmp_path):
    rows = [{'kind': 'event', 'data': {'kind': 'cast', 'reaction_s': r, 'frame_age_s': .06}} for r in (.1, .2, .3)]
    rows.append({'kind': 'event', 'data': {'kind': 'cast_release', 'release_delay_s': .15}})
    (tmp_path/'records-000001.jsonl').write_text(
        ''.join(json.dumps(r, ensure_ascii=False)+'\n' for r in rows), encoding='utf-8')
    text = report([tmp_path])
    assert '怪进技能框 → 按下技能键：3 次，中位数 200ms、p90 300ms、最长 300ms' in text
    assert '框里的怪全没了 → 松开技能键：1 次，中位数 150ms' in text
