"""工具记录 › 怪物识别标注：启动/关闭标注服务、导入新素材、运行评测。

标注、导入、评测都是 tools/mob_eval 的命令行程序，这里用子进程启动（正式代码不导入 tools）。
标注服务带 --exit-on-stdin-eof：主界面退出或崩溃时管道断开，服务自己退出，不会留下孤儿进程。
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import socket
import sys

from PySide6.QtCore import QProcess, QProcessEnvironment, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import QHBoxLayout, QPlainTextEdit, QVBoxLayout, QWidget

from src.common.config import ROOT
from src.ui.workspace.widgets import button, divider, heading, label, surface

DATASET_ROOT = ROOT/'.runtime'/'datasets'/'mob_eval'
LIVE_FRAMES = ROOT/'.runtime'/'shots'/'mob_eval'
REPORTS = ROOT/'.runtime'/'reports'/'mob_eval'
DEFAULT_PORT = 8765
URL_RE = re.compile(r'http://127\.0\.0\.1:\d+')
LOG_LINES = 400


def dataset_stats(dataset_root=DATASET_ROOT, live=LIVE_FRAMES):
    """评测集帧数、已审核数、地图数，以及实机已存但还没导入的帧数。"""
    frames, live = Path(dataset_root)/'frames', Path(live)
    total = reviewed = 0
    maps, names = set(), set()
    if Path(frames).is_dir():
        for path in Path(frames).glob('*.json'):
            if not path.with_suffix('.png').is_file():
                continue
            try:
                doc = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            total += 1
            reviewed += bool(doc.get('reviewed'))
            maps.add(str(doc.get('map_id')))
            names.add(path.stem)
    pending = sum(1 for p in Path(live).glob('*.png') if f'{live.name}-{p.stem}' not in names) if Path(live).is_dir() else 0
    return {'total': total, 'reviewed': reviewed, 'maps': len(maps), 'pending': pending}


def free_port(preferred=DEFAULT_PORT):
    """优先用固定端口（浏览器书签不变）；被占用就让服务自己挑。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(('127.0.0.1', preferred))
            return preferred
        except OSError:
            return 0


def python_executable():
    return sys.executable


class MobEvalPanel(QWidget):
    def __init__(self, on_back=None, *, open_url=None, root=ROOT, dataset_root=DATASET_ROOT, live=LIVE_FRAMES):
        super().__init__()
        self.root = Path(root)
        self.dataset_root, self.live = Path(dataset_root), Path(live)
        self.open_url = open_url or (lambda url: QDesktopServices.openUrl(QUrl(url)))
        self.server = None
        self.job = None
        self.job_name = ''
        self.url = ''
        self._open_when_ready = False
        outer = QVBoxLayout(self); outer.setContentsMargins(0, 0, 0, 0); outer.setSpacing(16)
        row = heading('怪物识别标注', '标注怪物识别评测集，量化识别准确率')
        if on_back is not None:
            row.addWidget(button('返回工具记录', on_back))
        outer.addLayout(row)
        body = QHBoxLayout(); body.setSpacing(14)

        left, ll = surface()
        ll.addWidget(label('标注服务', 'section'))
        self.server_state = label('已停止', 'value'); ll.addWidget(self.server_state)
        self.server_hint = label('启动后在浏览器里标注；每次切帧自动保存。', 'muted'); ll.addWidget(self.server_hint)
        actions = QHBoxLayout()
        self.start_btn = button('启动标注服务', self.start_server, 'player-play', primary=True)
        self.stop_btn = button('关闭标注服务', self.stop_server, 'square-filled')
        self.browser_btn = button('在浏览器打开', self.open_browser, 'arrow-right')
        for b in (self.start_btn, self.stop_btn, self.browser_btn):
            actions.addWidget(b)
        actions.addStretch(); ll.addLayout(actions)
        ll.addWidget(divider())
        ll.addWidget(label('评测集', 'section'))
        self.stats = label('—', 'value'); ll.addWidget(self.stats)
        self.pending = label('', 'muted'); ll.addWidget(self.pending)
        actions = QHBoxLayout()
        self.import_btn = button('导入新素材', lambda: self.run_job('导入新素材', 'tools.mob_eval.build', *self._sources()), 'download')
        self.eval_btn = button('运行评测', lambda: self.run_job('运行评测', 'tools.mob_eval.evaluate', '--dump-errors'), 'clipboard-data')
        self.baseline_btn = button('评测并存为基线', lambda: self.run_job('评测并存为基线', 'tools.mob_eval.evaluate', '--save-baseline'), 'device-floppy')
        self.cancel_btn = button('中止', self.cancel_job, 'x')
        for b in (self.import_btn, self.eval_btn, self.baseline_btn, self.cancel_btn):
            actions.addWidget(b)
        actions.addStretch(); ll.addLayout(actions)
        actions = QHBoxLayout()
        actions.addWidget(button('打开评测集目录', lambda: self.open_dir(self.dataset_root/'frames'), 'folder-open'))
        actions.addWidget(button('打开评测报告目录', lambda: self.open_dir(REPORTS), 'folder-open'))
        actions.addWidget(button('刷新', self.refresh, 'refresh'))
        actions.addStretch(); ll.addLayout(actions)
        ll.addWidget(label('导入：把实机存下的无损帧识别地图、预标注后加进评测集（可反复运行，已导入的跳过）。'
                           '评测只算已审核的帧；错例图（红框误报、黄框漏检）在评测报告目录。', 'muted'))
        ll.addStretch()

        right, rl = surface()
        rl.addWidget(label('输出', 'section'))
        self.log = QPlainTextEdit(); self.log.setReadOnly(True); self.log.setMaximumBlockCount(LOG_LINES)
        font = QFont('Consolas'); font.setStyleHint(QFont.StyleHint.Monospace); font.setPixelSize(12); self.log.setFont(font)
        rl.addWidget(self.log, 1)
        body.addWidget(left, 45); body.addWidget(right, 55); outer.addLayout(body, 1)

        self.timer = QTimer(self); self.timer.setInterval(5000); self.timer.timeout.connect(self.refresh)
        self.refresh()

    # ---- 状态 ----
    def refresh(self):
        s = dataset_stats(self.dataset_root, self.live)
        self.stats.setText(f"共 {s['total']} 帧 · 已审核 {s['reviewed']} · 未审核 {s['total'] - s['reviewed']} · {s['maps']} 张地图")
        self.pending.setText(f"实机已存、尚未导入 {s['pending']} 帧" if s['pending'] else '没有待导入的实机帧')
        self._sync_buttons()
        return s

    def server_running(self):
        return self.server is not None and self.server.state() != QProcess.ProcessState.NotRunning

    def job_running(self):
        return self.job is not None and self.job.state() != QProcess.ProcessState.NotRunning

    def _sync_buttons(self):
        running = self.server_running()
        self.start_btn.setEnabled(not running)
        self.stop_btn.setEnabled(running)
        self.browser_btn.setEnabled(running and bool(self.url))
        busy = self.job_running()
        for b in (self.import_btn, self.eval_btn, self.baseline_btn):
            b.setEnabled(not busy)
        self.cancel_btn.setEnabled(busy)
        if running:
            self.server_state.setText('运行中 · ' + self.url if self.url else '启动中…')
        elif self.server_state.text().startswith(('运行中', '启动中')):
            self.server_state.setText('已停止')

    def append(self, text):
        for line in text.splitlines():
            self.log.appendPlainText(line)

    def _process(self, module, *args):
        process = QProcess(self)
        process.setWorkingDirectory(str(self.root))
        env = QProcessEnvironment.systemEnvironment()
        env.insert('PYTHONIOENCODING', 'utf-8'); env.insert('PYTHONUTF8', '1'); env.insert('PYTHONUNBUFFERED', '1')
        tmp = str(self.root/'.runtime'/'tmp')      # 别让 torch 等把临时目录建在仓库根
        env.insert('TMP', tmp); env.insert('TEMP', tmp)
        process.setProcessEnvironment(env)
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        process.setProgram(python_executable())
        process.setArguments(['-X', 'utf8', '-m', module, '--root', str(self.dataset_root), *args])
        return process

    # ---- 标注服务 ----
    def start_server(self):
        if self.server_running():
            return
        if not dataset_stats(self.dataset_root, self.live)['total']:
            self.append('评测集是空的：先点“导入新素材”。')
            return
        port = free_port()
        self.url = ''
        self._open_when_ready = True
        self.server = server = self._process('tools.mob_eval.annotate', '--no-browser', '--exit-on-stdin-eof',
                                             '--port', str(port))
        server.readyReadStandardOutput.connect(lambda: self._server_output(server))
        server.finished.connect(lambda code, _status: self._server_finished(server, code))
        server.errorOccurred.connect(lambda error: self._server_error(server, error))
        self.append(f'> 启动标注服务（端口 {port or "自动"}）')
        server.start()
        self.timer.start()
        self._sync_buttons()

    def _server_output(self, server):
        text = bytes(server.readAllStandardOutput()).decode('utf-8', 'replace')
        self.append(text)
        match = URL_RE.search(text)
        if match and server is self.server:
            self.url = match.group(0)
            self._sync_buttons()
            if self._open_when_ready:
                self._open_when_ready = False
                self.open_browser()

    def _server_finished(self, server, code):
        if server is not self.server:
            return
        self.append(f'> 标注服务已退出（{code}）')
        self.server = None
        self.url = ''
        self.timer.stop()
        self.server_state.setText('已停止')
        self.refresh()

    def _server_error(self, server, error):
        if server is self.server and error == QProcess.ProcessError.FailedToStart:
            self.append('> 标注服务启动失败：' + server.errorString())
            self.server = None
            self._sync_buttons()

    def stop_server(self):
        server = self.server
        if server is None:
            return
        self.append('> 关闭标注服务')
        server.closeWriteChannel()             # 服务看到标准输入关闭会自己退出（已保存的标注不受影响）
        if not server.waitForFinished(3000):
            server.kill()
            server.waitForFinished(2000)
        self._server_finished(server, server.exitCode())

    def open_browser(self):
        if self.url:
            self.open_url(self.url)

    # ---- 导入 / 评测 ----
    def _sources(self):
        # 默认用 build 自带的三个来源（实机帧、停止截图、掉线截图）；测试时只给指定目录
        return () if self.live == LIVE_FRAMES else ('--source', str(self.live))

    def run_job(self, name, module, *args):
        if self.job_running():
            return
        self.job_name = name
        self.job = job = self._process(module, *args)
        job.readyReadStandardOutput.connect(lambda: self.append(bytes(job.readAllStandardOutput()).decode('utf-8', 'replace')))
        job.finished.connect(lambda code, _status: self._job_finished(job, code))
        job.errorOccurred.connect(lambda error: self._job_error(job, error))
        self.append(f'> {name}')
        job.start()
        self._sync_buttons()

    def _job_finished(self, job, code):
        if job is not self.job:
            return
        self.append(f'> {self.job_name}{"完成" if code == 0 else f"结束（{code}）"}')
        self.job = None
        self.refresh()

    def _job_error(self, job, error):
        if job is self.job and error == QProcess.ProcessError.FailedToStart:
            self.append(f'> {self.job_name}启动失败：' + job.errorString())
            self.job = None
            self._sync_buttons()

    def cancel_job(self):
        job = self.job
        if job is None:
            return
        job.kill()
        job.waitForFinished(3000)
        self.append(f'> 已中止{self.job_name}')
        self._job_finished(job, job.exitCode())

    def open_dir(self, directory):
        Path(directory).mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))

    def shutdown(self):
        """主界面关闭时调用：关服务、中止正在跑的导入/评测。"""
        self.timer.stop()
        if self.job_running():
            self.cancel_job()
        self.stop_server()
