"""工具记录 → 性能档位：按电脑配置选识别频率档位，选测谎 YOLO 用哪块显卡。

只写 config/local.yaml（跟随这台电脑），运行中的配置不变，重启后生效。
"""
import yaml
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QRadioButton, QButtonGroup, QComboBox

from src.common.performance import RATE_FIELDS, TIERS, YOLO_DEVICES, tier_table
from src.ui.workspace.widgets import surface, button, label, heading, divider

DEVICE_LABELS = {'auto': '自动', 'cuda': '英伟达显卡（CUDA）', 'xpu': 'Intel 显卡（XPU）', 'cpu': '处理器（CPU）'}


class PerformancePanel(QWidget):
    def __init__(self, store=None, startup=None, on_back=None, *, probe=None):
        super().__init__()
        self.store, self.startup = store, startup or {}
        self._probe, self._available = probe, None
        self.running_tier = self._tier_of(self.startup)
        self.running_device = str((self.startup.get('anticheat') or {}).get('yolo_device', 'auto'))
        self.setStyleSheet('QLabel#section {font-size:18px;} QLabel#muted {font-size:12px;} QRadioButton {font-size:14px;}')
        outer = QVBoxLayout(self); outer.setContentsMargins(0, 0, 0, 0); outer.setSpacing(16)
        row = heading('性能档位', '按电脑配置降低识别频率，保证工具和游戏都流畅')
        if on_back is not None:
            row.addWidget(button('返回工具记录', on_back))
        outer.addLayout(row)

        box, bl = surface(); bl.setSpacing(10)
        bl.addWidget(label('识别频率档位', 'section'))
        bl.addWidget(label('档位只改多久识别一次和留证采集开不开，不改识别内容。档位越低越省处理器，出手反应也越慢。', 'muted'))
        grid = QGridLayout(); grid.setHorizontalSpacing(18); grid.setVerticalSpacing(10)
        headers = ['档位'] + [f'{name}（{unit}）' for _, name, unit in RATE_FIELDS] + ['留证采集', '适用']
        for column, text in enumerate(headers):
            grid.addWidget(label(text, 'muted'), 0, column)
        self.group = QButtonGroup(self); self.radios = {}
        for r, tier in enumerate(tier_table(self.startup), 1):
            radio = QRadioButton(f"{tier['id']} · {tier['name']}"); radio.setAccessibleName(f"性能档位 {tier['name']}")
            self.group.addButton(radio, tier['id']); self.radios[tier['id']] = radio
            grid.addWidget(radio, r, 0)
            for column, value in enumerate(tier['rates'], 1):
                grid.addWidget(label(f'{value:g}'), r, column, Qt.AlignmentFlag.AlignLeft)
            grid.addWidget(label(tier['collect'], 'muted'), r, len(RATE_FIELDS)+1)
            grid.addWidget(label(tier['hint'], 'muted'), r, len(RATE_FIELDS)+2)
        grid.setColumnStretch(len(headers)-1, 1)
        bl.addLayout(grid)
        bl.addWidget(label('2~5 档的数值是按本机实测耗时折算的起点，还没有在低配电脑上逐档实测；'
                           '换档后看「诊断」页的识别帧率和耗时是否跟得上，跟不上就再降一档。', 'muted'))
        outer.addWidget(box)

        box, bl = surface(); bl.setSpacing(10)
        bl.addWidget(label('测谎 YOLO 运行设备', 'section'))
        bl.addWidget(label('自动：有英伟达显卡用英伟达，否则用 Intel 显卡，都没有才用处理器。'
                           '双显卡笔记本想固定用英伟达显卡时在这里手动选。', 'muted'))
        row = QHBoxLayout(); row.setSpacing(12)
        self.device = QComboBox(); self.device.setAccessibleName('测谎 YOLO 运行设备'); self.device.setFixedWidth(260)
        for name in YOLO_DEVICES:
            self.device.addItem(DEVICE_LABELS[name], name)
        row.addWidget(self.device); self.device_state = label('', 'muted'); row.addWidget(self.device_state, 1)
        bl.addLayout(row)
        self.device.currentIndexChanged.connect(self._describe_device)
        outer.addWidget(box)

        footer = QHBoxLayout(); footer.setSpacing(12)
        self.status = label('', 'muted'); footer.addWidget(self.status, 1)
        self.save_btn = button('保存', self.save, 'device-floppy', primary=True); self.save_btn.setMinimumWidth(120)
        footer.addWidget(self.save_btn)
        outer.addLayout(footer); outer.addStretch()
        self.group.idToggled.connect(lambda *_: self._describe_status())
        self._load_saved()

    @staticmethod
    def _tier_of(cfg):
        value = (cfg.get('performance') or {}).get('tier', 1)
        return value if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= len(TIERS) else 1

    def _saved(self):
        """local.yaml 里保存的选择（可能比运行中的新：保存后还没重启）。"""
        if not self.store:
            return self.running_tier, self.running_device
        try:
            data = yaml.safe_load(self.store.read().decode('utf-8')) or {}
        except (OSError, ValueError, yaml.YAMLError):
            data = {}
        data = data if isinstance(data, dict) else {}
        tier = self._tier_of(data) if 'performance' in data else self.running_tier
        device = str((data.get('anticheat') or {}).get('yolo_device', self.running_device))
        return tier, device if device in YOLO_DEVICES else 'auto'

    def _load_saved(self):
        tier, device = self._saved()
        self.saved_tier, self.saved_device = tier, device
        self.radios[tier].setChecked(True)
        self.device.setCurrentIndex(max(0, self.device.findData(device)))
        self.save_btn.setEnabled(bool(self.store))
        self._describe_device(); self._describe_status()

    def refresh(self):
        """打开本页时探测一次显卡（要导入 torch，放到用到时再做）。"""
        if self._available is None:
            probe = self._probe
            if probe is None:
                from src.anticheat.device import probe
            try:
                self._available = probe()
            except Exception as exc:
                self._available = {'cpu': (True, ''), 'cuda': (False, str(exc)), 'xpu': (False, str(exc))}
        self._describe_device()

    def _describe_device(self, *_):
        name = self.device.currentData()
        available = self._available
        if available is None:
            self.device_state.setText('')
            return
        if name == 'auto':
            from src.anticheat.device import auto_choice
            chosen = auto_choice(available)
            detail = available.get(chosen, (True, ''))[1]
            self.device_state.setText(f'本机自动会用：{DEVICE_LABELS[chosen]}' + (f'（{detail}）' if detail else ''))
        else:
            ok, detail = available.get(name, (False, '未知设备'))
            self.device_state.setText((f'可用：{detail}' if detail else '可用') if ok
                                      else f'本机不可用：{detail}。保存后启动时会退回自动')
        self._describe_status()

    def _describe_status(self):
        if not self.store:
            self.status.setText('界面预览 · 未接入正式配置，不能保存')
            return
        tier, device = self.group.checkedId(), self.device.currentData()
        running = f'运行中：{self.running_tier} 档 · YOLO {DEVICE_LABELS.get(self.running_device, self.running_device)}'
        if (tier, device) != (self.saved_tier, self.saved_device):
            self.status.setText(running + ' · 有未保存的修改')
        elif (tier, device) != (self.running_tier, self.running_device):
            self.status.setText(running + ' · 已保存，重启后生效')
        else:
            self.status.setText(running)

    def save(self):
        if not self.store:
            return
        tier, device = self.group.checkedId(), self.device.currentData()
        try:
            self.store.save_machine({('performance', 'tier'): int(tier), ('anticheat', 'yolo_device'): device})
        except (OSError, ValueError) as exc:
            self.status.setText('保存失败：' + str(exc))
            return
        self.saved_tier, self.saved_device = tier, device
        self._describe_status()
