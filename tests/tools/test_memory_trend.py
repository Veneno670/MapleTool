import json

from scripts.diagnostics.memory_trend import MB, analyze, load


def _samples(private_mb, *, py_blocks=None, step_s=5.):
    return [{'t': i * step_s, 'rss': v * MB, 'private': v * MB, 'peak_wset': None,
             'py_blocks': None if py_blocks is None else py_blocks(i), 'xpu': None,
             'threads': 78, 'handles': 1600, 'running': True, 'queued': 0, 'map_id': '1'}
            for i, v in enumerate(private_mb)]


def test_linear_growth_is_flagged_as_leak():
    # 3 小时，每小时 +200MB
    samples = _samples([3000 + i * 5 * 200 / 3600 for i in range(3 * 720)],
                       py_blocks=lambda i: 300000 + i * 40)   # ≈ +9.6%/h
    result = analyze(samples, [])
    assert result['verdict']['level'] == 'leak_suspected'
    assert 190 < result['metrics']['private']['slope_h'] < 210
    assert any('Python 分配块' in note and '同步上涨' in note for note in result['verdict']['notes'])


def test_flat_after_warmup_is_stable_and_reports_peak():
    # 前 20 分钟冲高到 7000，之后稳定在 5000，共 3 小时
    values = [3000 + i * 4000 / 240 if i < 240 else 5000 for i in range(3 * 720)]
    values[200:240] = [7000] * 40
    result = analyze(_samples(values), [(200 * 5., 'map_changed')])
    assert result['verdict']['level'] == 'stable'
    assert any('临时峰值' in note for note in result['verdict']['notes'])
    assert result['steps'] and 'map_changed' in result['steps'][0]['events']


def test_short_run_warns_and_old_records_fall_back_to_rss(tmp_path):
    rows = [{'kind': 'health', 'monotonic': i * 5., 'data': {
        'process': {'rss_bytes': 3000 * MB, 'threads': 70, 'handles': 900},
        'combat': {'running': True}, 'recorder': {}}} for i in range(100)]
    rows.append({'kind': 'event', 'monotonic': 10., 'data': {'type': 'combat', 'kind': 'heartbeat'}})
    (tmp_path / 'records-000001.jsonl').write_text(
        ''.join(json.dumps(r, separators=(',', ':')) + '\n' for r in rows), encoding='utf-8')
    samples, events = load(tmp_path)
    assert len(samples) == 100 and events == []
    result = analyze(samples, events)
    assert result['primary'] == 'rss'
    assert any('趋势判断不可靠' in note for note in result['verdict']['notes'])
