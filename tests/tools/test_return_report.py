import json

from scripts.diagnostics.return_report import report


def _episode(returned, duration, hops, time_by, **extra):
    return {'kind': 'event', 'monotonic': 1., 'data': {
        'type': 'combat', 'kind': 'return_episode', 'returned': returned, 'end_reason': 'returned' if returned else 'user_stop',
        'duration_s': duration, 'planned_s': 12.4, 'first_platform': 28, 'path': [28, 24, 18],
        'clears': 2, 'clear_s': 3.1, 'idle_s': 4., 'hops': hops, 'time_by': time_by, **extra}}


def test_report_summarises_success_time_split_and_hops(tmp_path):
    jump = {'from': 20, 'to': 19, 'action': 'jump'}
    rows = [_episode(True, 30., [dict(jump, ok=True, elapsed=2.)],
                     {'takeoff_align/wait_still': {'active': 0., 'idle': 6.}, 'combat': {'active': 1., 'idle': 0.}}),
            _episode(False, 60., [dict(jump, ok=False, elapsed=4., reason='落在 P24，目标 P19')],
                     {'takeoff_align/wait_still': {'active': 0., 'idle': 3.}}),
            _episode(True, 1.2, [], {})]                      # 太短：被击退一下就站回，不计
    (tmp_path/'records-000001.jsonl').write_text(
        ''.join(json.dumps(r, ensure_ascii=False, separators=(',', ':'))+'\n' for r in rows), encoding='utf-8')
    text = report([tmp_path])
    assert '掉台回位 2 段' in text and '回位成功 1/2' in text and '中位数 30.0s' in text
    assert '| takeoff_align/wait_still | 0.0s | 9.0s | 10% |' in text
    assert '| P20→P19 jump | 2 | 1/2 | 3.0s | 落在 P24，目标 P19×1 |' in text
