"""工具记录 → 性能档位：按电脑配置选识别频率档位，选测谎 YOLO 和怪物识别各用哪块显卡。

只写 config/local.yaml（跟随这台电脑），运行中的配置不变，重启后生效。
"""
import yaml
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QRadioButton, QButtonGroup, QComboBox,
                               QFrame)

from src.common.performance import RATE_FIELDS, TIERS, YOLO_DEVICES, tier_table
from src.ui.workspace.widgets import surface, button, label, heading, divider

DEVICE_LABELS = {'auto': '自动', 'cuda': '英伟达显卡（CUDA）', 'xpu': 'Intel 显卡（XPU）', 'cpu': '处理器（CPU）'}
# 怪物识别的整帧颜色索引放哪算（perception.mobs.accelerator）；它的「自动」只认英伟达显卡
ACCELERATORS = ('cpu', 'auto', 'cuda', 'xpu')
ROW_HEIGHT = 30
COLUMN_WIDTHS = (120, 104, 132, 112, 104, 230, 0)      # 档位、四个频率、留证采集；最后一列「适用」占剩余宽度
ACCELERATOR_LABELS = {**DEVICE_LABELS, 'auto': '自动（有英伟达显卡才用显卡）'}
# 怪物识别方式（perception.mobs.backend）；YOLO 只在 data/models/mobs/<地图编号>/ 有权重的地图上生效，其余地图自动用模板匹配
BACKENDS = ('template', 'yolo')
BACKEND_LABELS = {'template': '模板匹配', 'yolo': 'YOLO（有权重的地图）'}
# 「当前实际状态」三栏：(栏名, ((状态键, 显示名), …))
ACTUAL_GROUPS = (
    ('识别频率', (('detection_fps', '怪物识别'), ('tracking_fps', '人物识别上限'),
                  ('localization_fps', '小地图定位'), ('preview_fps', '界面预览'))),
    ('留证采集', (('mob_tracks', '怪物轨迹'), ('spawn_capture', '刷新点连续帧'),
                  ('hp_bar_evidence', '血条留证'), ('minimap_evidence', '小地图留证'), ('motion_video', '异常录像'))),
    ('运行设备', (('yolo_device', '测谎 YOLO'), ('mob_accelerator', '怪物识别加速'), ('mob_backend', '怪物识别方式'))),
)
ACTUAL_ROW_HEIGHT, ACTUAL_ROWS = 22, 4


class PerformancePanel(QWidget):
    def __init__(self, store=None, startup=None, on_back=None, *, probe=None):
        super().__init__()
        self.store, self.startup = store, startup or {}
        self._probe, self._available = probe, None
        self.running_tier = self._tier_of(self.startup)
        self.running_device = str((self.startup.get('anticheat') or {}).get('yolo_device', 'auto'))
        self.running_accel = self._accel_of(self.startup, 'cpu')
        self.running_backend = self._backend_of(self.startup, 'template')
        self.setStyleSheet('QLabel#section {font-size:18px;} QLabel#muted {font-size:12px;}'
                           'QLabel#cell {font-size:14px;} QLabel#head {font-size:12px;color:#8fb0c0;}'
                           'QRadioButton {font-size:14px;spacing:10px;} QRadioButton:checked {color:#43e5ce;font-weight:600;}'
                           'QRadioButton::indicator {width:14px;height:14px;border:1px solid #6f8e9e;border-radius:8px;background:#102b3b;}'
                           'QRadioButton::indicator:checked {border:4px solid #39dfc2;background:#052535;width:8px;height:8px;}'
                           'QFrame#rowline {background:#16394b;}')
        outer = QVBoxLayout(self); outer.setContentsMargins(0, 0, 0, 0); outer.setSpacing(12)
        row = heading('性能档位', '按电脑配置降低识别频率，保证工具和游戏都流畅')
        if on_back is not None:
            row.addWidget(button('返回工具记录', on_back))
        outer.addLayout(row)

        box, bl = surface(); bl.setSpacing(10)
        bl.addWidget(label('识别频率档位', 'section'))
        bl.addWidget(label('档位只改多久识别一次和留证采集开不开，不改识别内容。档位越低越省处理器，出手反应也越慢。'
                           '数值单位：次/秒（界面预览为帧/秒）。', 'muted'))

        def cell(text, kind='cell'):
            item = label(text, kind); item.setWordWrap(False); item.setFixedHeight(ROW_HEIGHT)
            item.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            return item
        # 每行等高、每列定宽、文字都不换行，数值与表头左边对齐；行与行之间一条细线
        grid = QGridLayout(); grid.setHorizontalSpacing(0); grid.setVerticalSpacing(0); grid.setContentsMargins(0, 4, 0, 4)
        headers = ['档位'] + [name for _, name, _ in RATE_FIELDS] + ['留证采集', '适用']
        for column, (text, width) in enumerate(zip(headers, COLUMN_WIDTHS)):
            grid.addWidget(cell(text, 'head'), 0, column)
            if width:
                grid.setColumnMinimumWidth(column, width)
        self.group = QButtonGroup(self); self.radios = {}
        for index, tier in enumerate(tier_table(self.startup)):
            line = QFrame(); line.setObjectName('rowline'); line.setFixedHeight(1)
            grid.addWidget(line, 1+index*2, 0, 1, len(headers))
            r = 2+index*2
            radio = QRadioButton(f"{tier['id']} · {tier['name']}"); radio.setAccessibleName(f"性能档位 {tier['name']}")
            radio.setFixedHeight(ROW_HEIGHT)
            self.group.addButton(radio, tier['id']); self.radios[tier['id']] = radio
            grid.addWidget(radio, r, 0)
            for column, value in enumerate(tier['rates'], 1):
                grid.addWidget(cell(f'{value:g}'), r, column)
            grid.addWidget(cell(tier['collect'], 'muted'), r, len(RATE_FIELDS)+1)
            grid.addWidget(cell(tier['hint'], 'muted'), r, len(RATE_FIELDS)+2)
        grid.setColumnStretch(len(headers)-1, 1)
        bl.addLayout(grid)
        bl.addWidget(label('2~5 档的数值是按本机实测耗时折算的起点，还没有在低配电脑上逐档实测；'
                           '换档后看「诊断」页的识别帧率和耗时是否跟得上，跟不上就再降一档。', 'muted'))
        outer.addWidget(box)

        # 两项设备选择并排放，给下面的「当前实际状态」腾出高度（页面固定 712px 高）
        box, bl = surface(); halves = QHBoxLayout(); halves.setSpacing(28); bl.addLayout(halves)

        def device_half(title, hint, name, items, labels):
            half = QVBoxLayout(); half.setSpacing(8)
            half.addWidget(label(title, 'section')); half.addWidget(label(hint, 'muted'))
            combo = QComboBox(); combo.setAccessibleName(name); combo.setFixedWidth(260)
            for item in items:
                combo.addItem(labels[item], item)
            state = label('', 'muted')
            half.addWidget(combo); half.addWidget(state); half.addStretch(1)
            halves.addLayout(half, 1)
            return combo, state
        self.device, self.device_state = device_half(
            '测谎 YOLO 运行设备', '自动：有英伟达显卡用英伟达，否则用 Intel 显卡，都没有才用处理器。'
            '双显卡笔记本想固定用英伟达显卡时在这里手动选。', '测谎 YOLO 运行设备', YOLO_DEVICES, DEVICE_LABELS)
        line = QFrame(); line.setObjectName('rowline'); line.setFixedWidth(1); halves.addWidget(line)
        self.accel, self.accel_state = device_half(
            '怪物识别加速', '怪物识别里最费时的一步（整帧颜色索引）可以放到显卡上算，结果与处理器逐位相同。'
            '处理器弱、有独立显卡的电脑建议开；显存紧张或与测谎抢显卡时改回处理器。', '怪物识别加速设备',
            ACCELERATORS, ACCELERATOR_LABELS)
        line = QFrame(); line.setObjectName('rowline'); line.setFixedWidth(1); halves.addWidget(line)
        self.backend, self.backend_state = device_half(
            '怪物识别方式', 'YOLO 认得出半透明淡入、被柱子挡住的怪；只在有权重的地图上用，其他地图自动用模板匹配。'
            '效果不好（追着宠物或其他玩家跑）就改回模板匹配。', '怪物识别方式', BACKENDS, BACKEND_LABELS)
        self.device.currentIndexChanged.connect(self._describe_device)
        self.accel.currentIndexChanged.connect(self._describe_device)
        self.backend.currentIndexChanged.connect(self._describe_device)
        outer.addWidget(box)

        # 当前实际状态：三栏、一行一项；每栏最多 ACTUAL_ROWS 行，放不下的接着排到右边一列
        box, bl = surface(); bl.setSpacing(4)
        row = QHBoxLayout(); row.setSpacing(12)
        self.actual_title = label('当前实际状态', 'section'); self.actual_title.setWordWrap(False); row.addWidget(self.actual_title)
        self.actual_hint = label('连接核心后显示', 'muted'); row.addWidget(self.actual_hint, 1)
        bl.addLayout(row)
        columns = QHBoxLayout(); columns.setSpacing(44); self.actual_cells = {}
        for title, items in ACTUAL_GROUPS:
            grid = QGridLayout(); grid.setHorizontalSpacing(14); grid.setVerticalSpacing(0)
            head = cell(title, 'head'); head.setFixedHeight(ACTUAL_ROW_HEIGHT); grid.addWidget(head, 0, 0, 1, 2)
            for index, (key, name) in enumerate(items):
                r, c = 1+index % ACTUAL_ROWS, index//ACTUAL_ROWS*3
                name_cell, value_cell = cell(name, 'muted'), cell('—')
                for item in (name_cell, value_cell):
                    item.setFixedHeight(ACTUAL_ROW_HEIGHT)
                grid.addWidget(name_cell, r, c); grid.addWidget(value_cell, r, c+1)
                self.actual_cells[key] = value_cell
            if len(items) > ACTUAL_ROWS:
                grid.setColumnMinimumWidth(2, 28)
            grid.setRowStretch(ACTUAL_ROWS+1, 1)
            columns.addLayout(grid)
        columns.addStretch(1)
        bl.addLayout(columns)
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

    @staticmethod
    def _accel_of(cfg, default):
        mobs = (cfg.get('perception') or {}).get('mobs') if isinstance(cfg.get('perception'), dict) else None
        value = str((mobs or {}).get('accelerator', default) or default).lower()
        return value if value in ACCELERATORS else default

    @staticmethod
    def _backend_of(cfg, default):
        mobs = (cfg.get('perception') or {}).get('mobs') if isinstance(cfg.get('perception'), dict) else None
        value = str((mobs or {}).get('backend', default) or default).lower()
        return value if value in BACKENDS else default

    @staticmethod
    def _yolo_maps():
        from src.perception.mob_yolo import MODELS_DIR
        return sorted(p.parent.name for p in MODELS_DIR.glob('*/meta.json'))

    def _saved(self):
        """local.yaml 里保存的选择（可能比运行中的新：保存后还没重启）。"""
        if not self.store:
            return self.running_tier, self.running_device, self.running_accel, self.running_backend
        try:
            data = yaml.safe_load(self.store.read().decode('utf-8')) or {}
        except (OSError, ValueError, yaml.YAMLError):
            data = {}
        data = data if isinstance(data, dict) else {}
        tier = self._tier_of(data) if 'performance' in data else self.running_tier
        device = str((data.get('anticheat') or {}).get('yolo_device', self.running_device))
        return (tier, device if device in YOLO_DEVICES else 'auto', self._accel_of(data, self.running_accel),
                self._backend_of(data, self.running_backend))

    def _load_saved(self):
        tier, device, accel, backend = self._saved()
        self.saved_tier, self.saved_device, self.saved_accel, self.saved_backend = tier, device, accel, backend
        self.radios[tier].setChecked(True)
        self.device.setCurrentIndex(max(0, self.device.findData(device)))
        self.accel.setCurrentIndex(max(0, self.accel.findData(accel)))
        self.backend.setCurrentIndex(max(0, self.backend.findData(backend)))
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

    def _describe_backend(self):
        if self.backend.currentData() != 'yolo':
            self.backend_state.setText('不用 YOLO')
            return
        maps = self._yolo_maps()
        self.backend_state.setText(('有权重的地图：' + '、'.join(maps) + '；其他地图用模板匹配') if maps
                                   else '还没有任何地图的权重，保存后仍会用模板匹配')

    def _describe_device(self, *_):
        self._describe_backend()
        name = self.device.currentData()
        available = self._available
        if available is None:
            self.device_state.setText(''); self.accel_state.setText('')
            return
        accel = self.accel.currentData()
        if accel == 'cpu':
            self.accel_state.setText('不用显卡')
        elif accel == 'auto':
            ok, detail = available.get('cuda', (False, ''))
            self.accel_state.setText(f'本机自动会用：英伟达显卡（{detail}）' if ok else '本机没有可用的英伟达显卡，自动会用处理器')
        else:
            ok, detail = available.get(accel, (False, '未知设备'))
            self.accel_state.setText((f'可用：{detail}' if detail else '可用') if ok
                                     else f'本机不可用：{detail}。保存后启动时会改用处理器并提示')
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

    def set_snapshot(self, snapshot):
        """显示核心里各模块此刻真实的状态（不是配置里写的）：选了没生效、显卡退回处理器都能在这里看出来。"""
        state = (getattr(snapshot, 'system', None) or {}).get('performance')
        if not isinstance(state, dict) or state == getattr(self, '_actual_state', None):
            return
        self._actual_state = state
        collectors = state.get('collectors') or {}

        def show(key, text, color='#d9e6ee'):
            self.actual_cells[key].setText(text); self.actual_cells[key].setStyleSheet(f'color:{color};')

        def device(item):
            actual = item.get('actual')
            text = DEVICE_LABELS.get(str(actual).split(':')[0], str(actual)) if actual else '未载入'
            wanted = item.get('requested')
            fell_back = actual and wanted not in ('auto', str(actual).split(':')[0])
            return text + (f'（配置的是{DEVICE_LABELS.get(wanted, wanted)}，未生效）' if fell_back else ''), fell_back
        self.actual_title.setText(f"当前实际状态 · {state.get('tier')} 档")
        self.actual_hint.setText('读自运行中的各模块，不是配置文件里写的值')
        for (key, _), unit in zip(ACTUAL_GROUPS[0][1], ('次/秒', '次/秒', '次/秒', '帧/秒')):
            value = state.get(key)
            show(key, '—' if value is None else f'{value:g} {unit}')
        for key, _ in ACTUAL_GROUPS[1][1]:
            on = bool(collectors.get(key))
            fps = collectors.get('motion_video_fps') if key == 'motion_video' and on else None
            show(key, ('开' if on else '关') + (f'（{fps:g} 帧/秒）' if fps else ''), '#43e5ce' if on else '#7f97a5')
        for key, _ in ACTUAL_GROUPS[2][1]:
            if key == 'mob_backend':
                continue
            text, fell_back = device(state.get(key) or {})
            show(key, text, '#f0b35a' if fell_back else '#d9e6ee')
        backend = state.get('mob_backend') or {}
        actual = backend.get('actual')
        if actual is None:
            show('mob_backend', '—')
        else:
            text = BACKEND_LABELS.get(actual, actual).split('（')[0]
            if actual == 'yolo' and backend.get('device'):
                text += f"（{DEVICE_LABELS.get(str(backend['device']).split(':')[0], backend['device'])}）"
            fell_back = backend.get('requested') == 'yolo' and actual != 'yolo'
            show('mob_backend', text + ('（配置的是 YOLO，当前地图没有权重或加载失败）' if fell_back else ''),
                 '#f0b35a' if fell_back else '#d9e6ee')

    def actual_text(self):
        """「当前实际状态」里的全部文字，一行一项（测试和导出用）。"""
        lines = [self.actual_title.text()]
        for title, items in ACTUAL_GROUPS:
            lines += [f'{title} · {name}：{self.actual_cells[key].text()}' for key, name in items]
        return '\n'.join(lines)

    def _describe_status(self):
        if not self.store:
            self.status.setText('界面预览 · 未接入正式配置，不能保存')
            return
        chosen = (self.group.checkedId(), self.device.currentData(), self.accel.currentData(), self.backend.currentData())
        running = (f'本次启动用的选择：{self.running_tier} 档 · 测谎 YOLO {DEVICE_LABELS.get(self.running_device, self.running_device)}'
                   f' · 怪物识别加速 {DEVICE_LABELS.get(self.running_accel, self.running_accel)}'
                   f' · 怪物识别 {BACKEND_LABELS.get(self.running_backend, self.running_backend)}')
        if chosen != (self.saved_tier, self.saved_device, self.saved_accel, self.saved_backend):
            self.status.setText(running + ' · 有未保存的修改')
        elif chosen != (self.running_tier, self.running_device, self.running_accel, self.running_backend):
            self.status.setText(running + ' · 已保存，重启后生效')
        else:
            self.status.setText(running)

    def save(self):
        if not self.store:
            return
        tier, device, accel = self.group.checkedId(), self.device.currentData(), self.accel.currentData()
        backend = self.backend.currentData()
        try:
            self.store.save_machine({('performance', 'tier'): int(tier), ('anticheat', 'yolo_device'): device,
                                     ('perception', 'mobs', 'accelerator'): accel,
                                     ('perception', 'mobs', 'backend'): backend})
        except (OSError, ValueError) as exc:
            self.status.setText('保存失败：' + str(exc))
            return
        self.saved_tier, self.saved_device, self.saved_accel, self.saved_backend = tier, device, accel, backend
        self._describe_status()
