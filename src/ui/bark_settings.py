"""Bark settings are machine-local and apply without restarting the core."""
import threading
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLineEdit, QCheckBox
from src.ui.workspace.widgets import label, button
from src.common.bark import DEFAULTS, load_settings, save_settings, parse_url, send_push


class BarkSettings(QWidget):
    def __init__(self, path, *, preview=False):
        super().__init__()
        self.path = path
        self._job = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(label('手机通知 · Bark', 'section'))
        layout.addWidget(label('跌落平台开始恢复时提醒；巡逻停止时也通知。', 'muted'))
        self.enabled = QCheckBox('启用手机通知')
        self.manual = QCheckBox('手动停止、急停和关闭工具时也通知')
        layout.addWidget(self.enabled)
        layout.addWidget(self.manual)
        self.url = QLineEdit()
        self.url.setEchoMode(QLineEdit.EchoMode.Password)
        self.url.setPlaceholderText('粘贴 Bark 推送地址 https://api.day.app/…')
        self.url.setMinimumWidth(0)
        row = QHBoxLayout()
        row.addWidget(self.url, 1)
        self.reveal = QCheckBox('显示')
        self.reveal.toggled.connect(lambda checked: self.url.setEchoMode(
            QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password))
        row.addWidget(self.reveal)
        layout.addLayout(row)
        row = QHBoxLayout()
        self.save_button = button('保存通知设置', self.save)
        self.test_button = button('发送测试通知', self.test)
        row.addWidget(self.save_button)
        row.addWidget(self.test_button)
        layout.addLayout(row)
        layout.addWidget(label('此处单独保存，立即生效。推送地址仅保存在本机。', 'muted'))
        layout.addWidget(label('掉线通知发送失败会保留，网络恢复后自动补发。', 'muted'))
        self.status = label('', 'muted')
        layout.addWidget(self.status)
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.poll)
        values = dict(DEFAULTS)
        try:
            values = load_settings(path)
        except (OSError, ValueError):
            self.status.setText('通知配置读取失败，请重新填写并保存。')
        self.enabled.setChecked(values['enabled'])
        self.manual.setChecked(values['manual_stop'])
        self.url.setText(values['url'])
        for widget in (self.enabled, self.manual):
            widget.toggled.connect(self.changed)
        self.url.textChanged.connect(self.changed)
        if preview:
            self.setEnabled(False)
            self.status.setText('界面预览不发送通知，请在主程序中配置。')

    def changed(self, *_):
        self.status.setText('通知设置有未保存修改。')

    def save(self):
        try:
            values = save_settings(self.path, {'enabled': self.enabled.isChecked(),
                'url': self.url.text(), 'manual_stop': self.manual.isChecked()})
            self.url.setText(values['url'])
            self.status.setText('已保存，手机通知立即生效。' if values['enabled'] else '已保存，手机通知已关闭。')
        except (ValueError, OSError):
            self.status.setText('保存失败，请检查 Bark 地址及配置目录是否可写。')

    def test(self):
        if self._job is not None:
            return
        url = self.url.text().strip()
        try:
            parse_url(url)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        job = {'done': threading.Event(), 'error': False}
        sender = send_push
        def run():
            try:
                sender(url, 'MapleTool 测试通知', '收到这条消息，说明手机通知通道已连通。')
            except Exception:
                job['error'] = True
            finally:
                job['done'].set()
        self._job = job
        self.test_button.setEnabled(False)
        self.status.setText('正在发送测试通知…')
        self.timer.start()
        threading.Thread(target=run, daemon=True, name='BarkTest').start()

    def poll(self):
        if self._job is None or not self._job['done'].is_set():
            return
        error = self._job['error']
        self._job = None
        self.timer.stop()
        self.test_button.setEnabled(True)
        self.status.setText('发送失败，请检查 Bark 地址、设备密钥和网络。' if error else
                            '服务已接受，请查看 iPhone；自动通知需启用并保存。')
