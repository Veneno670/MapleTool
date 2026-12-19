"""Detector-triggered game video and a bounded local audio alert, off the detector thread."""
from datetime import datetime
import ctypes
import json
import logging
from pathlib import Path
import threading
import time
import uuid

import cv2

log = logging.getLogger(__name__)


class WindowsAudio:
    """MCI handles WAV/MP3/WMA using Windows' installed media decoders."""
    def __init__(self):
        self.winmm = ctypes.WinDLL('winmm')
        self.winmm.mciSendStringW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p,
                                             ctypes.c_uint, ctypes.c_void_p]
        self.winmm.mciSendStringW.restype = ctypes.c_uint

    def command(self, text):
        output = ctypes.create_unicode_buffer(512)
        code = self.winmm.mciSendStringW(text, output, len(output), None)
        if code:
            error = ctypes.create_unicode_buffer(256)
            self.winmm.mciGetErrorStringW(code, error, len(error))
            raise OSError(error.value or f'音频播放错误 {code}')
        return output.value


def play_alert(path, stop, *, duration_s=10., output_device='', audio_factory=WindowsAudio, clock=time.monotonic):
    """Always starts at zero; repeats short files and cuts long files at the deadline."""
    path = Path(path).resolve(strict=True)
    if not path.is_file() or '"' in str(path):
        raise ValueError('提示音文件无效')
    if output_device:
        from src.anticheat.audio import play_on_output
        try:
            return play_on_output(path, stop, output_device, duration_s=duration_s)
        except (OSError, RuntimeError) as exc:
            if stop.is_set():
                return
            log.warning('指定提示音输出设备不可用（%s），已自动改用系统默认扬声器播放', exc)
    audio = audio_factory()
    alias = 'maple_alert_' + uuid.uuid4().hex
    opened = False
    try:
        audio.command(f'open "{path}" alias {alias}')
        opened = True
        audio.command(f'set {alias} time format milliseconds')
        length = int(audio.command(f'status {alias} length'))
        if length <= 0:
            raise ValueError('提示音文件没有可播放的内容')
        deadline = clock()+duration_s
        while not stop.is_set() and clock() < deadline:
            remaining_ms = max(1, int((deadline-clock())*1000))
            audio.command(f'play {alias} from 0 to {min(length, remaining_ms)}')
            while not stop.is_set() and clock() < deadline:
                if stop.wait(min(.05, max(0., deadline-clock()))):
                    break
                if audio.command(f'status {alias} mode') != 'playing':
                    break
    finally:
        if opened:
            try:
                audio.command(f'stop {alias}')
            except OSError:
                pass
            finally:
                try:
                    audio.command(f'close {alias}')
                except OSError:
                    pass


class DetectorMedia:
    def __init__(self, capture, directory, cfg, emit, *, player=play_alert):
        self.capture, self.directory, self.cfg, self.emit = capture, Path(directory), cfg, emit
        self.player = player
        self._lock = threading.RLock()
        self._episode = None
        self._jobs = []
        self._closed = False
        self._frame = None

    def offer_frame(self, packet):
        # Retain only the latest immutable capture packet. No additional game capture calls.
        self._frame = packet

    def _event(self, episode, result, **extra):
        event = dict(type='lie_detector_media', media_id=episode['id'],
                     trigger_monotonic=episode['trigger'], result=result)
        event.update(extra)
        self.emit(event)

    def on_state(self, state, timestamp):
        # Only short state mutations here: never encode, open files or play on M6's thread.
        with self._lock:
            if self._closed:
                return
            self._jobs = [job for job in self._jobs if job[0].is_alive()]
            if state in ('COUNTDOWN', 'ACTIVE') and self._episode is None:
                episode = dict(id=uuid.uuid4().hex, trigger=timestamp, video_stop=threading.Event())
                self._episode = episode
                if self.cfg.get('record_video', True):
                    self._spawn(self._record, episode, episode['video_stop'])
                if self.cfg.get('alert_sound_enabled', False):
                    self._spawn(self._sound, episode, threading.Event())
            elif state == 'IDLE' and self._episode is not None:
                self._episode['video_stop'].set()
                self._episode = None

    def _spawn(self, target, episode, stop):
        worker = threading.Thread(target=target, args=(episode, stop), daemon=True,
                                  name='LieMedia-'+episode['id'][:8])
        self._jobs.append((worker, stop))
        worker.start()

    def _sound(self, episode, stop):
        try:
            path = self.cfg.get('alert_sound_path', '')
            if not path:
                raise ValueError('未选择提示音文件')
            device = self.cfg.get('alert_sound_device', '')
            self._event(episode, 'sound_started', audio_path=str(path), duration_s=10,
                        output_device=device or 'system_default')
            self.player(path, stop, duration_s=10., **({'output_device':device} if device else {}))
            self._event(episode, 'sound_finished')
        except Exception as exc:
            log.warning('提示音播放失败：%s', exc)
            self._event(episode, 'sound_error', error=str(exc))

    def _record(self, episode, stop):
        writer, output, frames, size = None, None, 0, None
        started = time.monotonic()
        fps = 30.
        reason, error = 'detector_idle', ''
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            output = self.directory / (datetime.now().strftime('%Y%m%d-%H%M%S-%f')
                                       + '-'+episode['id'][:8]+'.avi')
            next_frame = started
            while not stop.is_set():
                now = time.monotonic()
                if now-started >= 600:
                    reason = 'duration_limit'
                    break
                if output.exists() and output.stat().st_size >= 512*2**20:
                    reason = 'byte_limit'
                    break
                pkt = (self._frame if self._frame is not None
                       else getattr(self.capture, 'latest', None) if self.capture is not None
                       else None)
                if pkt is None and self.capture is not None:
                    pkt = self.capture.get_frame()
                if pkt is not None:
                    image = pkt.image
                    current_size = (image.shape[1], image.shape[0])
                    if writer is None:
                        size = current_size
                        writer = cv2.VideoWriter(str(output), cv2.VideoWriter_fourcc(*'MJPG'), fps, size)
                        if not writer.isOpened():
                            raise OSError('无法打开 AVI/MJPEG 录像编码器')
                        self._event(episode, 'recording_started', video_path=str(output))
                    if current_size != size:
                        reason = 'window_size_changed'
                        break
                    writer.write(image)
                    frames += 1
                next_frame += 1/fps
                # Repeat latest captured image when unchanged, preserving wall-clock duration.
                # If encoding falls behind, duplicate on following ticks instead of speeding video up.
                stop.wait(max(0., next_frame-time.monotonic()))
        except Exception as exc:
            reason, error = 'error', str(exc)
        finally:
            if writer is not None:
                writer.release()
            if not frames and not error:
                reason, error = 'no_frames', '录制期间没有游戏画面'
            data = dict(video_path=str(output) if output is not None and frames else None,
                        frames=frames, fps=fps, duration_s=round(time.monotonic()-started, 3),
                        reason=reason, error=error, media_id=episode['id'])
            if output is not None:
                try:
                    output.with_suffix('.json').write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                                          encoding='utf-8')
                except OSError as exc:
                    data['error'] = str(exc)
            self._prune()
            self._event(episode, 'recording_error' if data['error'] else 'recording_finished', **data)

    def _prune(self):
        keep = max(1, int(self.cfg.get('max_recordings', 30)))
        try:
            avis = sorted(self.directory.glob('*.avi'))
            for old in avis[:-keep]:
                old.unlink(missing_ok=True)
                old.with_suffix('.json').unlink(missing_ok=True)
        except OSError:
            pass

    def close(self):
        with self._lock:
            self._closed = True
            jobs = list(self._jobs)
            for _, stop in jobs:
                stop.set()
        for worker, _ in jobs:
            worker.join(timeout=2.)
