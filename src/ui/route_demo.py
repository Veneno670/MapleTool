"""Deterministic offline route timeline. No executor, input or backend calls."""
from bisect import bisect_right
from dataclasses import dataclass
import math
import time

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QComboBox, QCheckBox, QSlider

from src.ui.theme import label


@dataclass(frozen=True)
class DemoFrame:
    index: int
    fraction: float
    position: tuple
    direction: tuple
    elapsed: float
    total: float
    finished: bool


class RouteTimeline:
    def __init__(self, plan):
        if not plan.closed or plan.error or not plan.actions:
            raise ValueError("请先生成并校验闭环路线")
        self.actions = plan.actions
        self.ends = []
        self.segments = []
        total = 0.
        for action in self.actions:
            if not math.isfinite(action.seconds) or action.seconds < 0 or len(action.points) < 2:
                raise ValueError("动作时间或坐标无效")
            if any(len(p) != 2 or not all(math.isfinite(v) for v in p) for p in action.points):
                raise ValueError("动作坐标无效")
            total += action.seconds
            self.ends.append(total)
            segments = [(a, b, math.dist(a, b)) for a,b in zip(action.points, action.points[1:])]
            self.segments.append((segments, sum(s[2] for s in segments)))
        if not math.isfinite(total) or total <= 0:
            raise ValueError("路线缺少可播放的动作时间")
        self.total = total

    def sample(self, elapsed):
        elapsed = max(0., min(float(elapsed), self.total))
        finished = elapsed >= self.total
        index = min(bisect_right(self.ends, elapsed), len(self.actions)-1)
        action = self.actions[index]
        start = self.ends[index-1] if index else 0.
        fraction = (elapsed-start)/action.seconds if action.seconds else 1.
        segments, length = self.segments[index]
        distance = length*fraction
        for segment_index,(a,b,size) in enumerate(segments):
            if size <= 1e-9:
                continue
            if distance <= size or segment_index == len(segments)-1:
                dx,dy = (b[0]-a[0])/size, (b[1]-a[1])/size
                return DemoFrame(index, fraction, (a[0]+dx*min(distance,size), a[1]+dy*min(distance,size)),
                                 (dx,dy), elapsed, self.total, finished)
            distance -= size
        return DemoFrame(index, fraction, action.points[-1], (0.,0.), elapsed, self.total, finished)


class RouteDemo(QWidget):
    frame_changed = Signal(object)

    def __init__(self):
        super().__init__()
        self.timeline = None
        self.elapsed = 0.
        self.playing = False
        self._clock = time.monotonic()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.play_btn = QPushButton("播放演示")
        self.reset_btn = QPushButton("重置")
        self.step_btn = QPushButton("下一步")
        self.speed = QComboBox()
        for value in (.5,1,2,4):
            self.speed.addItem(f"{value:g}×", value)
        self.speed.setCurrentIndex(1)
        self.loop = QCheckBox("循环")
        for w in (self.play_btn,self.reset_btn,self.step_btn,self.speed,self.loop):
            row.addWidget(w)
        row.addStretch()
        self.progress = QSlider(Qt.Orientation.Horizontal)
        self.progress.setRange(0,1000)
        row.addWidget(self.progress,1)
        layout.addLayout(row)
        self.message = label("离线演示 · 请先生成或载入有效路线", "muted")
        layout.addWidget(self.message)
        self.timer = QTimer(self)
        self.timer.setInterval(33)
        self.timer.timeout.connect(self.tick)
        self.play_btn.clicked.connect(self.toggle)
        self.reset_btn.clicked.connect(self.reset)
        self.step_btn.clicked.connect(self.step)
        self.progress.valueChanged.connect(self.seek_fraction)
        self.speed.currentIndexChanged.connect(self.change_speed)
        self.set_plan(None)

    def set_plan(self, plan):
        self.pause()
        self.timeline = None
        self.elapsed = 0.
        stationary = bool(plan and plan.closed and not plan.error and not plan.actions)
        if plan and plan.closed and not plan.error and plan.actions:
            self.timeline = RouteTimeline(plan)
        for w in (self.play_btn,self.reset_btn,self.step_btn,self.speed,self.loop,self.progress):
            w.setEnabled(self.timeline is not None)
        self.progress.blockSignals(True)
        self.progress.setValue(0)
        self.progress.blockSignals(False)
        self.frame_changed.emit(None)
        self.message.setText("离线演示 · 就绪 · 跳跃/爬绳按规划连线示意" if self.timeline
                             else "离线演示 · 当前方案无需移动" if stationary
                             else "离线演示 · 请先生成或载入有效路线")

    def toggle(self):
        if self.playing:
            self.pause()
        elif self.timeline:
            if self.elapsed >= self.timeline.total:
                self.elapsed = 0.
            self.playing = True
            self._clock = time.monotonic()
            self.timer.start()
            self.play_btn.setText("暂停演示")
            self.publish()

    def pause(self):
        self.playing = False
        self.timer.stop()
        self.play_btn.setText("播放演示")
        if self.timeline:
            self.publish()

    def reset(self):
        self.pause()
        self.elapsed = 0.
        if self.timeline:
            self.publish()

    def seek(self, seconds):
        self.pause()
        if self.timeline:
            self.elapsed = max(0.,min(seconds,self.timeline.total))
            self.publish()

    def seek_fraction(self, value):
        if self.timeline:
            self.seek(self.timeline.total*value/1000)

    def step(self):
        if self.timeline:
            frame = self.timeline.sample(self.elapsed)
            self.seek(self.timeline.ends[frame.index])

    def advance(self, seconds):
        """Explicit dt also makes playback verifiable without wall-clock sleeps."""
        if not self.playing or not self.timeline:
            return
        self.elapsed += seconds*self.speed.currentData()
        if self.elapsed >= self.timeline.total:
            if self.loop.isChecked():
                self.elapsed %= self.timeline.total
            else:
                self.elapsed = self.timeline.total
                self.playing = False
                self.timer.stop()
                self.play_btn.setText("播放演示")
        self.publish()

    def tick(self):
        now = time.monotonic()
        delta = now-self._clock
        self._clock = now
        self.advance(delta)

    def change_speed(self, *_):
        self._clock = time.monotonic()

    def publish(self):
        if not self.timeline:
            return
        frame = self.timeline.sample(self.elapsed)
        # The pure planning module is imported only after an explicit HD plan exists.
        from src.ui.render_routes import ACTION_NAMES
        action = self.timeline.actions[frame.index]
        state = "完成" if frame.finished else "播放中" if self.playing else "暂停"
        direction = "向右" if frame.direction[0] > .01 else "向左" if frame.direction[0] < -.01 else "向下" if frame.direction[1] > 0 else "向上"
        self.message.setText(f"离线演示 · {state} · {self.elapsed:.1f}/{frame.total:.1f}s · "
                             f"{frame.index+1}/{len(self.timeline.actions)} {ACTION_NAMES.get(action.kind, action.kind)} · "
                             f"P{action.source} → P{action.target} · {direction} · 动作连线为示意")
        self.progress.blockSignals(True)
        self.progress.setValue(round(1000*self.elapsed/frame.total))
        self.progress.blockSignals(False)
        self.frame_changed.emit(frame)

    def hideEvent(self, event):
        self.pause()
        super().hideEvent(event)
