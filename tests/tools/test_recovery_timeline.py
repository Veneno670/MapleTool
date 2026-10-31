import json

from scripts.diagnostics.recovery_timeline import episodes, load, report, stable_platforms


def _loc(t, platform, *, ok=True, keys=(), mode='stationary'):
    return {'kind': 'localization', 'monotonic': t, 'data': {
        'pose': {'ok': ok, 'reason': '' if ok else 'standalone_yellow_missing', 'platform': platform if ok else None,
                 'rope': None, 'x': 0., 'feet_y': 0.},
        'keys': list(keys), 'context': {'mode': mode, 'anchor': [18, -77.5, 8] if mode == 'stationary' else None}}}


def _write(tmp_path, rows):
    (tmp_path/'records-000001.jsonl').write_text(
        ''.join(json.dumps(r, ensure_ascii=False, separators=(',', ':')) + '\n' for r in rows), encoding='utf-8')


def test_flapping_reading_does_not_count_as_arrival():
    rows = [{'t': t, 'ok': True, 'platform': p} for t, p in
            [(0, 28), (.4, 28), (.5, 19), (.6, 28), (.9, 28), (1., 24), (1.2, 24), (1.4, 24)]]
    assert stable_platforms(rows) == [(0, 28), (1., 24)]


def test_episode_path_idle_and_stop(tmp_path):
    rows = [_loc(t/10, 18, mode='stationary') for t in range(10)]
    rows += [_loc(1 + t/10, 28, keys=() if t < 8 else ('left',), mode='recovering') for t in range(15)]
    rows += [_loc(2.5, None, ok=False, mode='recovering')]
    rows += [_loc(2.6 + t/10, 24, keys=('left',), mode='recovering') for t in range(6)]
    rows += [_loc(3.2 + t/10, 18, mode='stationary') for t in range(6)]
    # 第二次离开后会话停止：不算回位，之后手动走回也不计入
    rows += [_loc(3.8 + t/10, 22, mode='patrol') for t in range(5)]
    rows += [_loc(4.3 + t/10, 22, mode='idle') for t in range(3)] + [_loc(4.6 + t/10, 18, mode='idle') for t in range(5)]
    rows.append({'kind': 'event', 'monotonic': 1.5, 'data': {
        'type': 'combat', 'kind': 'recovery_clear_end', 'timestamp': 1.2, 'platform': 28,
        'reason': 'no_targets', 'casts': 0, 'elapsed_s': .1}})
    _write(tmp_path, rows)
    locs, events = load(tmp_path)
    assert events[0][0] == 1.2   # 清怪事件按自带发生时间排序
    spans = episodes(locs, 18)
    assert [(round(a, 1), round(b, 1), ok) for a, b, ok, _ in spans] == [(1., 3.2, True), (3.8, 4.2, False)]
    text = report(tmp_path, None)
    assert '路径：P28(1.6s) → P24(0.6s) → P18' in text
    assert '发呆' in text and '未回位' in text
