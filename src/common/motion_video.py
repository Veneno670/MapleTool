"""会话中出现异常移动时，自动保存包含事发前后的游戏录像，供离线判断原因。

为什么是录像而不是截图：被推着走、按键不动这类问题要看连续几秒的画面才能分清
是网络回拉（人物瞬移）、没认出来的怪在撞，还是异常状态。

做法：会话运行时后台线程以 ``fps`` 取最新帧，叠一行状态文字后 JPEG 编码进环形缓存，
只保留最近 ``pre_s`` 秒；出现触发条件时继续收 ``post_s`` 秒（期间再触发会延长，
最长 ``max_clip_s``），再由写盘线程解码写成 MJPG AVI，旁边写同名 JSON（触发原因、
每帧按键/小地图坐标/人物识别状态）。

触发条件：
- ``walk_stalled``：战斗事件里移动失败「按住… 不动（撞墙或卡住）」；
- ``reverse_motion``：只按住左或右时，小地图 X 在 ``reverse_window_s`` 内反向移动至少
  ``reverse_units``，并且 ``reverse_repeat_window_s`` 内出现 ``reverse_repeat`` 次以上
  （连续被推、位置反复回拉）。单次撞退不录：11-05 实测单次退 64–80 的录像全是边走边打
  被怪撞退，要查的长时间异常由 ``self_lost`` 录到；
- ``self_lost``：人物识别连续 ``lost_s`` 秒不可用。

限制：两段录像间隔至少 ``min_gap_s``，单次启动最多 ``max_per_run`` 段，目录超过
``limit_bytes`` 删最旧。只读取已有的采集帧，不额外截屏，不按键。

写盘（解码再编码，约 12ms/帧、一段占满一个核心 2–7 秒）在 ``busy()`` 为真时推迟：
测谎预告/小游戏/确认弹窗期间不写，结束后再写；程序关闭时不等待。
"""
from collections import deque
from datetime import datetime
import json
import logging
from pathlib import Path
import queue
import threading
import time

import cv2
import numpy as np

log = logging.getLogger(__name__)


class MotionVideo:
    def __init__(self, directory, capture, status, *, fps=10., pre_s=10., post_s=8., max_clip_s=60.,
                 min_gap_s=30., max_per_run=40, limit_bytes=3*2**30, quality=85,
                 reverse_units=32., reverse_window_s=1.5, reverse_repeat=2,
                 reverse_repeat_window_s=10., lost_s=5., emit=None, busy=None,
                 max_defer_s=900., clock=time.perf_counter):
        if not fps > 0 or pre_s < 0 or post_s <= 0 or max_clip_s < pre_s+post_s:
            raise ValueError('motion_video 参数无效：fps>0，post_s>0，max_clip_s ≥ pre_s+post_s')
        self.directory, self.capture, self.status = Path(directory), capture, status
        self.fps, self.pre_s, self.post_s, self.max_clip_s = float(fps), float(pre_s), float(post_s), float(max_clip_s)
        self.min_gap_s, self.max_per_run, self.limit_bytes = float(min_gap_s), int(max_per_run), int(limit_bytes)
        self.quality = int(quality)
        self.reverse_units, self.reverse_window_s, self.lost_s = float(reverse_units), float(reverse_window_s), float(lost_s)
        self.reverse_repeat = int(reverse_repeat)
        self.reverse_repeat_window_s = float(reverse_repeat_window_s)
        self._reversals = deque()            # 最近每次反向移动的时刻（每次按住只记一次）
        self.emit, self.clock = emit, clock
        self.busy, self.max_defer_s = busy, float(max_defer_s)
        self._lock = threading.Lock()
        self._buffer = deque()               # (t, jpeg bytes, meta)
        self._clip = None                    # 正在收集的录像
        self._pending = []                   # 待处理的触发 (t, reason, detail)
        self._last_clip_end = None
        self._last_frame_id = None
        self._hold = deque()                 # 当前按住方向期间的 (t, x)
        self._hold_dir = 0
        self._reverse_armed = True
        self._lost_since = None
        self._lost_fired = False
        self.saved = self.suppressed = 0
        self._writes = queue.Queue()
        self._stop = threading.Event()
        self._sampler = self._writer = None

    # ---- 线程 ----
    def start(self):
        if self._sampler is not None:
            return
        self._sampler = threading.Thread(target=self._run, name='MotionVideo', daemon=True)
        self._writer = threading.Thread(target=self._write_loop, name='MotionVideoWriter', daemon=True)
        self._sampler.start()
        self._writer.start()

    def close(self, timeout=10.):
        self._stop.set()
        if self._sampler is not None:
            self._sampler.join(timeout)
        with self._lock:
            clip, self._clip = self._clip, None
        if clip is not None:
            self._writes.put(clip)          # 关闭时把收了一半的录像也写出来
        self._writes.put(None)
        if self._writer is not None:
            self._writer.join(timeout)
            return not self._writer.is_alive()
        return True

    def _run(self):
        period = 1/self.fps
        next_at = self.clock()
        while not self._stop.is_set():
            try:
                self.sample()
            except Exception:
                log.exception('留证录像取帧失败')
            next_at += period
            delay = next_at-self.clock()
            if delay < -period:              # 落后太多就不追帧，避免连续空转
                next_at, delay = self.clock(), 0.
            self._stop.wait(max(0., delay))

    # ---- 取帧与触发 ----
    def on_event(self, event):
        """Core 事件订阅：移动动作报告「按住… 不动」时触发。"""
        if event.get('type') == 'combat' and event.get('kind') == 'action_result' \
                and str(event.get('reason', '')).startswith('按住'):
            self.trigger('walk_stalled', {'owner': event.get('owner'), 'message': event.get('reason')})

    def trigger(self, reason, detail=None, t=None):
        with self._lock:
            self._pending.append((self.clock() if t is None else t, reason, detail or {}))

    def sample(self):
        status = self.status() or {}
        now = self.clock()
        if not status.get('running'):
            with self._lock:
                self._buffer.clear()
                self._pending.clear()
                clip, self._clip = self._clip, None
            if clip is not None:
                self._finish(clip, now)
            self._reset_watch()
            return
        packet = getattr(self.capture, 'latest', None) if self.capture is not None else None
        if packet is None or packet.frame_id == self._last_frame_id:
            self._watch(status, now)
            self._advance(now)
            return
        self._last_frame_id = packet.frame_id
        meta = dict(t=round(now, 3), frame_id=packet.frame_id,
                    keys=sorted(status.get('keys') or ()), x=status.get('x'), platform=status.get('platform'),
                    self=status.get('self_position'), reason=status.get('self_reason'))
        image = self._annotate(packet.image, meta)
        ok, jpeg = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, self.quality])
        if not ok:
            return
        with self._lock:
            self._buffer.append((now, jpeg.tobytes(), meta))
            if self._clip is not None:
                self._clip['frames'].append(self._buffer[-1])
            while self._buffer and now-self._buffer[0][0] > self.pre_s:
                self._buffer.popleft()
        self._watch(status, now)
        self._advance(now)

    def _reset_watch(self):
        self._hold.clear()
        self._hold_dir = 0
        self._reverse_armed = True
        self._lost_since = None
        self._lost_fired = False
        self._reversals.clear()

    def _watch(self, status, now):
        keys = set(status.get('keys') or ())
        direction = -1 if ('left' in keys and 'right' not in keys) else (1 if ('right' in keys and 'left' not in keys) else 0)
        x = status.get('x')
        if direction != self._hold_dir:
            self._hold.clear()
            self._hold_dir = direction
            self._reverse_armed = True
        if direction and isinstance(x, (int, float)):
            self._hold.append((now, float(x)))
            while self._hold and now-self._hold[0][0] > self.reverse_window_s:
                self._hold.popleft()
            back = max((start-x)*direction for _, start in self._hold)
            if self._reverse_armed and back >= self.reverse_units:
                self._reverse_armed = False     # 同一次按住只记一次
                self._reversals.append(now)
                while self._reversals and now-self._reversals[0] > self.reverse_repeat_window_s:
                    self._reversals.popleft()
                if len(self._reversals) >= self.reverse_repeat:
                    self.trigger('reverse_motion', {'direction': 'left' if direction < 0 else 'right',
                                                'moved_back': round(back, 1), 'x': x,
                                                'recent_reversals': len(self._reversals)}, now)
        if status.get('self_position') == 'unusable':
            if self._lost_since is None:
                self._lost_since = now
            if not self._lost_fired and now-self._lost_since >= self.lost_s:
                self._lost_fired = True
                self.trigger('self_lost', {'self_reason': status.get('self_reason'),
                                           'seconds': round(now-self._lost_since, 2)}, now)
        else:
            self._lost_since, self._lost_fired = None, False

    def _advance(self, now):
        with self._lock:
            pending, self._pending = self._pending, []
            clip = self._clip
            for t, reason, detail in pending:
                entry = dict(detail, t=round(t, 3), reason=reason)   # 触发原因优先于附带字段
                if clip is not None:
                    clip['triggers'].append(entry)
                    clip['until'] = min(clip['start']+self.max_clip_s, max(clip['until'], t+self.post_s))
                    continue
                if self._last_clip_end is not None and t-self._last_clip_end < self.min_gap_s:
                    self.suppressed += 1
                    continue
                if self.saved >= self.max_per_run:
                    self.suppressed += 1
                    continue
                self.saved += 1
                frames = list(self._buffer)
                start = frames[0][0] if frames else t
                clip = self._clip = dict(start=start, until=min(start+self.max_clip_s, t+self.post_s),
                                         triggers=[entry], frames=frames,
                                         name=datetime.now().strftime('%Y%m%d-%H%M%S-%f')+'-'+reason)
            if clip is not None and now >= clip['until']:
                self._clip = None
                self._last_clip_end = now
            else:
                clip = None
        if clip is not None:
            self._finish(clip, now)

    def _finish(self, clip, now):
        self._last_clip_end = now
        self._writes.put(clip)

    @staticmethod
    def _annotate(image, meta):
        """左上角叠一行状态（只用 ASCII，OpenCV 不画中文）。原始帧不改。"""
        text = (f"{datetime.now().strftime('%H:%M:%S.%f')[:-3]}  keys={','.join(meta['keys']) or '-'}  "
                f"x={meta['x'] if meta['x'] is None else round(meta['x'])}  P{meta['platform']}  "
                f"self={meta['self']}/{meta['reason']}")
        canvas = image.copy()
        (w, h), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, .5, 1)
        cv2.rectangle(canvas, (0, 0), (min(canvas.shape[1], w+12), h+12), (0, 0, 0), -1)
        cv2.putText(canvas, text, (6, h+5), cv2.FONT_HERSHEY_SIMPLEX, .5, (255, 255, 255), 1, cv2.LINE_AA)
        return canvas

    # ---- 写盘 ----
    def _write_loop(self):
        while True:
            clip = self._writes.get()
            if clip is None:
                return
            try:
                clip['deferred_s'] = self._wait_until_idle()
                self._persist(clip)
            except Exception:
                log.exception('保存留证录像失败')

    def _wait_until_idle(self):
        """测谎期间不抢 CPU；关闭时或等太久（max_defer_s）就直接写。返回推迟的秒数。"""
        started = time.monotonic()
        while self.busy is not None and not self._stop.is_set() and time.monotonic()-started < self.max_defer_s:
            try:
                if not self.busy():
                    break
            except Exception:
                log.exception('读取测谎状态失败，留证录像直接写盘')
                break
            self._stop.wait(.5)
        return round(time.monotonic()-started, 2)

    def _persist(self, clip):
        frames = clip['frames']
        if not frames:
            return None
        self.directory.mkdir(parents=True, exist_ok=True)
        video = self.directory/(clip['name']+'.avi')
        writer = None
        try:
            for _, data, _ in frames:
                image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
                if image is None:
                    continue
                if writer is None:
                    size = (image.shape[1], image.shape[0])
                    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*'MJPG'), self.fps, size)
                    if not writer.isOpened():
                        raise OSError('无法打开 AVI/MJPEG 录像编码器')
                if (image.shape[1], image.shape[0]) != size:
                    continue
                writer.write(image)
        finally:
            if writer is not None:
                writer.release()
        start = frames[0][0]
        meta = dict(video=video.name, saved_at=datetime.now().isoformat(timespec='milliseconds'),
                    fps=self.fps, frames=len(frames), duration_s=round(frames[-1][0]-start, 2),
                    write_deferred_s=clip.get('deferred_s', 0.),
                    triggers=[dict(t, offset_s=round(t['t']-start, 2)) for t in clip['triggers']],
                    samples=[dict(m, offset_s=round(t-start, 2)) for t, _, m in frames])
        video.with_suffix('.json').write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding='utf-8')
        self._prune()
        if self.emit is not None:
            self.emit({'type': 'motion_video', 'video': str(video), 'frames': len(frames),
                       'duration_s': meta['duration_s'], 'reasons': [t['reason'] for t in clip['triggers']]})
        return video

    def _prune(self):
        files = [p for p in self.directory.iterdir() if p.is_file() and p.suffix in ('.avi', '.json')]
        total = sum(p.stat().st_size for p in files)
        groups = {}
        for path in files:
            groups.setdefault(path.stem, []).append(path)
        for _, paths in sorted(groups.items()):
            if total <= self.limit_bytes:
                break
            for path in paths:
                try:
                    size = path.stat().st_size
                    path.unlink()
                    total -= size
                except OSError:
                    pass

    def summary(self):
        return {'saved': self.saved, 'suppressed': self.suppressed, 'directory': str(self.directory)}


def from_config(runtime, cfg, capture, status, emit=None, busy=None):
    section = (cfg.get('diagnostics') or {}).get('motion_video') or {}
    if not section.get('enabled', False):
        return None
    return MotionVideo(Path(runtime)/'recordings'/'motion', capture, status,
                       fps=section.get('fps', 10), pre_s=section.get('pre_s', 10), post_s=section.get('post_s', 8),
                       max_clip_s=section.get('max_clip_s', 60), min_gap_s=section.get('min_gap_s', 30),
                       max_per_run=section.get('max_per_run', 40),
                       limit_bytes=int(float(section.get('limit_mb', 3072))*2**20),
                       quality=section.get('quality', 85), reverse_units=section.get('reverse_units', 32),
                       reverse_window_s=section.get('reverse_window_s', 1.5),
                       reverse_repeat=section.get('reverse_repeat', 2),
                       reverse_repeat_window_s=section.get('reverse_repeat_window_s', 10),
                       lost_s=section.get('lost_s', 5),
                       emit=emit, busy=busy)
