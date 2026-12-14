"""Read-only session browser. Worker jobs never touch Qt or the live backend."""
from concurrent.futures import ThreadPoolExecutor, CancelledError
from datetime import datetime
from pathlib import Path
from threading import Event

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QComboBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView,
                               QTabWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from src.common.profiles import BEIJING
from src.review.archive import Archive
from src.review.quality import analyze, context
from src.review.report import compare, export_report, METRICS
from src.ui.workspace.replay import ReplayPanel
from src.ui.workspace.widgets import button, heading, label, table

EVENTS = {'session_start':'开始', 'session_pause':'暂停', 'session_resume':'继续',
          'session_stop':'停止', 'return_episode':'回台', 'action_failed':'动作失败',
          'recovery_started':'开始脱困', 'recovery_succeeded':'脱困成功',
          'recovery_failed':'脱困失败', 'map_changed':'换图', 'phantom_key_resync':'按键重置'}
REASONS = {'user_stop':'手动停止', 'user_pause':'手动暂停', 'focus_lost':'失焦',
           'lie_detector_pause':'测谎暂停', 'emergency_stop':'急停'}


def clock(t):
    return datetime.fromtimestamp(t, BEIJING).strftime('%H:%M:%S')


def fill(widget, rows):
    widget.setRowCount(0)
    widget.setRowCount(len(rows))
    for i, row in enumerate(rows):
        for j, value in enumerate(row):
            text = '—' if value is None else str(value)
            item = QTableWidgetItem(text)
            item.setToolTip(text)
            if text in ('通过', '不通过', '跳过'):
                item.setForeground(QColor({'通过':'#30D158', '不通过':'#FF6961', '跳过':'#FFB340'}[text]))
            widget.setItem(i, j, item)


class HistoryDialog(QDialog):
    def __init__(self, directory, parent=None):
        super().__init__(parent)
        self.setWindowTitle('历史复盘 · 只读')
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(1080, 690)
        self.baseline = None
        self.runtime = Path(directory).parent
        self._closed = False
        self._media_job = False
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='history')
        self.job = self.archive = self.report = self.selected = None
        self.poll = QTimer(self)
        self.poll.timeout.connect(self._poll)
        self.finished.connect(self._shutdown)
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(10)
        top = heading('历史复盘', '离线只读  ·  北京时间  ·  仅展示已记录的样本')
        self.pin = button('设为基准', self.pin_current)
        self.unpin = button('清除基准', self.clear_baseline)
        self.export = button('导出报告…', self.save_report)
        for control in (self.pin, self.unpin, self.export):
            top.addWidget(control)
            control.setEnabled(False)
        self.cancel_btn = button('取消读取', self.cancel_read)
        self.cancel_btn.setEnabled(False)
        top.addWidget(self.cancel_btn)
        top.addWidget(button('关闭', self.close))
        root.addLayout(top)
        row = QHBoxLayout()
        self.runs, self.sessions = QComboBox(), QComboBox()
        for box in (self.runs, self.sessions):
            box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            box.setMinimumContentsLength(12)
            row.addWidget(box, 1)
        self.runs.addItem('选择运行目录…', None)
        for p in sorted(Path(directory).glob('*/manifest.json'), reverse=True):
            self.runs.addItem(p.parent.name, p.parent)
        self.runs.currentIndexChanged.connect(self.load_archive)
        self.sessions.currentIndexChanged.connect(self.load_session)
        row.addWidget(button('浏览…', self.browse))
        row.addWidget(button('重新读取', self.load_archive))
        root.addLayout(row)
        self.status = label('选择一次运行，或浏览包含 manifest.json 的目录。', 'muted')
        root.addWidget(self.status)
        self.tabs = QTabWidget()
        self.tabs.setStyleSheet('QTabWidget::pane {border:0;} QTabBar::tab {padding:9px 20px;'
                                'background:#262629;color:#C7C7CC;} QTabBar::tab:selected {'
                                'background:#334861;color:white;}')
        root.addWidget(self.tabs, 1)
        summary = QWidget()
        layout = QHBoxLayout(summary)
        self.metrics = table(['指标', '当前', '基准', '差值'])
        self.metrics.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.comparison = label('', 'muted')
        self.comparison.hide()
        root.insertWidget(3, self.comparison)
        self.checks = table(['验收项', '结果', '判定依据'])
        self.checks.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.metrics, 5)
        aside = QVBoxLayout()
        self.info = label('尚未选择巡逻')
        aside.addWidget(self.info)
        aside.addWidget(self.checks, 1)
        aside.addWidget(label('— 表示没有可用样本。耗时按采样记录统计，P95 向上取整到毫秒。进程 CPU 跨核累计，可超过 100%。', 'muted'))
        layout.addLayout(aside, 5)
        self.tabs.addTab(summary, '会话概览')
        timeline = QWidget()
        layout = QHBoxLayout(timeline)
        self.events = table(['时间', '事件', '原因'])
        self.events.itemSelectionChanged.connect(self.load_context)
        layout.addWidget(self.events, 4)
        self.samples = table(['相对秒', '记录', '帧号', '平台', 'X', 'Y', '状态'])
        self.samples.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.samples, 7)
        self.tabs.addTab(timeline, '事件时间线  ·  前后 10 秒')
        self.replay = ReplayPanel(self)
        self.tabs.addTab(self.replay, '离线视觉回放')
        self.tabs.currentChanged.connect(self._tab_changed)

    def _tab_changed(self):
        if self.tabs.currentWidget() != self.replay:
            self.replay.pause()
            if self.job and self._media_job:
                self.cancel_read()

    def cancel_read(self):
        self.replay.pause()
        self.cancel()
        if self.tabs.currentWidget() == self.replay and not self.replay.pixmap:
            self.replay.canvas.setText('读取已取消')

    def browse(self):
        path = QFileDialog.getExistingDirectory(self, '打开运行目录')
        if path:
            self.runs.addItem(Path(path).name, Path(path))
            self.runs.setCurrentIndex(self.runs.count()-1)

    def _shutdown(self):
        if self._closed:
            return
        self._closed = True
        self.cancel_read()
        self.pool.submit(self.replay.worker.close)
        self.pool.shutdown(wait=False)

    def cancel(self):
        if self.job:
            self.job[1].set()
            self.job[0].cancel()
            self.job = None
            self.status.setText('已取消读取')
        self.poll.stop()
        self.cancel_btn.setEnabled(False)

    def submit(self, title, task, receive, *, media=False):
        self.cancel()
        self._media_job = media
        stop = Event()
        percent = [0]
        def progress(n):
            percent[0] = n
        self.job = (self.pool.submit(task, stop, progress), stop, receive, title, percent)
        self.status.setText(title)
        self.cancel_btn.setEnabled(True)
        self.poll.start(10 if media else 60)

    def _poll(self):
        if not self.job:
            return
        future, _, receive, title, progress = self.job
        if not future.done():
            self.status.setText(f'{title}  {progress[0]}%')
            return
        self.job = None
        self.cancel()
        try:
            receive(future.result())
        except CancelledError:
            self.status.setText('已取消')
        except Exception as exc:
            self.replay.pause()
            if self._media_job:
                self.replay.pixmap = None
                self.replay.caption.setText('画面不可用')
                self.replay.canvas.setText('无法显示这帧，请检查素材或切换至原图')
            self.status.setText(f'读取失败  ·  {exc}')

    def clear_report(self):
        self.cancel()
        self.replay.reset()
        self.report = self.selected = None
        self.comparison.hide()
        self.pin.setEnabled(False)
        self.export.setEnabled(False)
        self.info.setText('尚未选择巡逻')
        for widget in (self.metrics, self.checks, self.events, self.samples):
            widget.setRowCount(0)

    def load_archive(self):
        self.clear_report()
        self.archive = None
        self.sessions.clear()
        directory = self.runs.currentData()
        if directory:
            self.submit('正在建立索引', lambda c, p: Archive(directory, c, p), self.show_archive)
        else:
            self.status.setText('请选择运行目录')

    def show_archive(self, archive):
        self.archive = archive
        self.sessions.blockSignals(True)
        for i, s in enumerate(archive.sessions):
            self.sessions.addItem(f'第 {i+1} 段  ·  {clock(s.start)}  ·  {s.info.get("route") or "未命名"}'
                                  f'  ·  {s.active/60:.1f} 分钟')
        self.sessions.blockSignals(False)
        if archive.sessions:
            self.sessions.setCurrentIndex(len(archive.sessions)-1)
            if len(archive.sessions) == 1:
                self.load_session()
        else:
            self.status.setText('没有巡逻会话  ' + '、'.join(archive.issues))

    def load_session(self):
        self.clear_report()
        i = self.sessions.currentIndex()
        a = self.archive
        if i >= 0 and a:
            self.selected = s = a.sessions[i]
            self.submit('正在统计会话', lambda c, p: analyze(a, s, c, p), self.show_report)

    def show_report(self, report):
        self.report = report
        self.replay.bind_session(self.runtime, self.selected)
        n = report['samples']
        self.pin.setEnabled(True)
        self.export.setEnabled(True)
        self.show_compare()
        fill(self.checks, [(v['label'], v['verdict'], v['detail']) for v in report['checks']])
        stop = report['stop']
        self.info.setText(f"地图 {report['map_id'] or '未知'}  ·  源码 {report['version'] or '未知'}\n"
                          f"结束原因  {REASONS.get(stop, stop or '未结束')}\n"
                          f"定位 {n['localization']} 条  ·  感知 {n['perception']} 条  ·  轨迹 {n['tracks']} 帧")
        fill(self.events, [(clock(e['time']), EVENTS.get(e['event'], e['event']),
                            REASONS.get(e['reason'], e['reason'])) for e in report['timeline']])
        note = '、'.join(report['issues']) or '日志完整性检查通过'
        if report['omitted']:
            note += f"  ·  时间线另有 {report['omitted']} 条未显示"
        self.status.setText(note)
        self.tabs.setCurrentIndex(0)

    def load_context(self):
        i = self.events.currentRow()
        if i < 0 or not self.report:
            return
        a, s, t = self.archive, self.selected, self.report['timeline'][i]['time']
        self.samples.setRowCount(0)
        def show(rows):
            fill(self.samples, rows)
            self.status.setText(f'{clock(t)} 前后 10 秒  ·  {len(rows)} 条记录')
            if rows:
                self.samples.scrollToItem(self.samples.item(min(range(len(rows)), key=lambda j: abs(rows[j][0])), 0),
                                          self.samples.ScrollHint.PositionAtCenter)
        self.submit('正在读取事件', lambda c, p: list(context(a, s, t, c)), show)

    def pin_current(self):
        self.baseline = self.report
        self.show_compare()

    def clear_baseline(self):
        self.baseline = None
        self.show_compare()

    def show_compare(self):
        base = self.baseline
        self.unpin.setEnabled(bool(base))
        self.comparison.setVisible(bool(base))
        for col in (2, 3):
            self.metrics.setColumnHidden(col, not base)
        if self.report:
            diff = compare(self.report, base)
            fill(self.metrics, [list(row.values()) for row in diff['rows']])
            if base:
                self.comparison.setText(f"基准  {base['run']}  ·  {clock(base['start'])}  ·  "
                    f"源码 {base['version'] or '未知'}   |   当前减基准   " + '、'.join(diff['warnings']))

    def save_report(self):
        path, selected = QFileDialog.getSaveFileName(self, '导出巡逻报告', '巡逻复盘',
                                                    '网页报告 (*.html);;结构化报告 (*.json)')
        if not path:
            return
        target = Path(path)
        if not target.suffix:
            target = target.with_suffix('.json' if '*.json' in selected else '.html')
            if target.exists():
                self.status.setText('文件已存在，请另选名称')
                return
        try:
            if target.resolve().is_relative_to(self.archive.path.resolve()):
                raise ValueError('请保存到运行目录之外')
            export_report(target, self.report, self.baseline)
            self.status.setText(f'已保存  {target}')
        except (ValueError, OSError) as exc:
            self.status.setText(f'导出失败  {exc}')


def main(argv=None):
    """Open the read-only viewer without constructing the live host or any devices."""
    import argparse
    from PySide6.QtWidgets import QApplication
    from src.common.config import ROOT
    from src.common.os_env import enable_dpi_awareness
    from src.ui.icons import load_fonts, use_app_icon
    from src.ui.paths import PreviewPaths
    from src.ui.workspace.widgets import workspace_style

    parser = argparse.ArgumentParser(description='MapleTool 离线复盘')
    parser.add_argument('directory', nargs='?', type=Path, default=ROOT/'.runtime/run_logs',
                        help='run_logs 根目录或包含 manifest.json 的单次运行目录')
    args = parser.parse_args(argv)
    enable_dpi_awareness()
    app = QApplication([])
    load_fonts()
    use_app_icon(app)
    directory = args.directory.resolve()
    single = (directory/'manifest.json').is_file()
    dialog = HistoryDialog(directory.parent if single else directory)
    dialog.setStyleSheet(workspace_style(PreviewPaths(ROOT/'.runtime/m7')))
    dialog.show()
    if single:
        dialog.runs.setCurrentIndex(dialog.runs.findText(directory.name))
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
