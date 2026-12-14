"""Portable reports contain only selected metrics and timeline, never raw config."""
from html import escape
from datetime import datetime
import json
from pathlib import Path
from src.common.profiles import BEIJING

METRICS = {
    'total_s':'总时长（秒）', 'active_s':'有效时长（秒）', 'paused_s':'暂停（秒）',
    'done':'动作完成', 'interrupted':'主动中断', 'failed':'动作失败',
    'failed_pct':'失败率（不含中断，%）',
    'recoveries':'脱困次数', 'recovery_failed':'脱困失败', 'returns':'回台次数',
    'return_failed':'回台失败', 'return_mean_s':'成功回台均值（秒）',
    'localization_p95_ms':'定位 P95（毫秒）', 'perception_p95_ms':'感知 P95（毫秒）',
    'cpu_mean_pct':'进程 CPU 均值（%）', 'rss_peak_mib':'内存采样峰值（MiB）',
    'visual_pct':'视觉定位占比（%）', 'coverage_pct':'确认死亡覆盖率（%）'}


def compare(current, baseline=None):
    warnings = []
    if baseline:
        for key, title in (('map_id', '地图'), ('route', '路线')):
            if not current.get(key) or not baseline.get(key) or current[key] != baseline[key]:
                warnings.append(title+'不同或未知')
        if current['issues'] or baseline['issues']:
            warnings.append('日志不完整，差值仅供参考')
        if current['metrics']['active_s'] != baseline['metrics']['active_s']:
            warnings.append('有效时长不同，请勿直接比较次数')
    rows = []
    for key, label in METRICS.items():
        a = current['metrics'][key]
        b = baseline['metrics'][key] if baseline else None
        delta = None if a is None or b is None else round(a-b, 3)
        rows.append(dict(label=label, current=a, baseline=b, delta=delta))
    return dict(warnings=warnings, rows=rows)


def export_report(path, current, baseline=None):
    path = Path(path)
    result = compare(current, baseline)
    if path.suffix.lower() == '.json':
        text = json.dumps(dict(schema_version=1, current=current, baseline=baseline, comparison=result),
                          ensure_ascii=False, indent=2, allow_nan=False)
    elif path.suffix.lower() == '.html':
        def safe(value):
            return escape('—' if value is None else str(value))

        def grid(headers, rows):
            header = ''.join(f'<th>{safe(h)}</th>' for h in headers)
            body = ''.join('<tr>'+''.join(f'<td>{safe(v)}</td>' for v in row)+'</tr>' for row in rows)
            return f'<table><tr>{header}</tr>{body}</table>'

        text = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<title>MapleTool 巡逻复盘</title>
<style>body{margin:40px auto;max-width:920px;font:16px/1.6 system-ui;color:#122338;padding:0 24px}
table{border-collapse:collapse;width:100%}th,td{padding:7px 12px;text-align:left;border-bottom:1px solid #ccd6df}
th{background:#edf4fb}h2{margin-top:32px}strong{color:#954414}</style><h1>MapleTool 巡逻复盘</h1>"""
        for title, item in [('当前', current), ('基准', baseline)]:
            if item:
                text += f'<h2>{title}</h2><p>'+ ' · '.join(safe(item.get(k)) for k in
                    ('run','map_id','route','version','stop'))+'</p>'
                started = datetime.fromtimestamp(item['start'], BEIJING)
                n = item['samples']
                text += (f"<p>北京时间 {started:%Y-%m-%d %H:%M:%S} · 定位 {n['localization']} 条 · "
                         f"感知 {n['perception']} 条 · 轨迹 {n['tracks']} 帧</p>")
                text += '<strong>'+safe('、'.join(item['issues']))+'</strong>'
                text += grid(['验收项','结果','依据'], [(c['label'], c['verdict'], c['detail']) for c in item['checks']])
        text += '<h2>指标</h2><strong>'+safe('、'.join(result['warnings']))+'</strong>'
        text += '<p>差值为当前减基准。— 表示无数据。百分比差值为百分点。</p>'
        text += grid(['指标','当前','基准','差值'], [r.values() for r in result['rows']])
        text += '<h2>当前事件</h2>'+grid(['距开始（秒）','事件','原因'],
            [(round(e['time']-current['start'],3), e['event'], e['reason']) for e in current['timeline']])
        text += f"<p>未显示 {current['omitted']} 条事件</p></html>"
    else:
        raise ValueError('请选择 .html 或 .json 文件')
    path.write_text(text, encoding='utf-8')
