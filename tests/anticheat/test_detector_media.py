from pathlib import Path
from types import SimpleNamespace
import threading
import time

import cv2
import numpy as np
import pytest

from src.anticheat.media import DetectorMedia, play_alert


def test_real_video_is_playable_and_one_recording_spans_countdown_active_cooldown(tmp_path):
    image = np.zeros((96, 160, 3), np.uint8)
    image[:, :80] = (0, 180, 30)
    capture = SimpleNamespace(get_frame=lambda: SimpleNamespace(image=image))
    events, started = [], threading.Event()
    def emit(event):
        events.append(event)
        if event['result'] == 'recording_started': started.set()
    media = DetectorMedia(None, tmp_path, {'record_video': True}, emit)
    media.offer_frame(capture.get_frame())
    try:
        media.on_state('COUNTDOWN', 1.)
        assert started.wait(2)
        media.on_state('ACTIVE', 2.)
        media.on_state('COOLDOWN', 3.)
        assert not media._episode['video_stop'].is_set()
        time.sleep(.22)
        media.on_state('IDLE', 4.)
        media.close()
        assert [e['result'] for e in events] == ['recording_started', 'recording_finished']
        result = events[-1]
        assert result['frames'] >= 2 and result['trigger_monotonic'] == 1.
        path = Path(result['video_path'])
        assert path.with_suffix('.json').is_file()
        video = cv2.VideoCapture(str(path))
        try:
            ok, frame = video.read()
            assert ok and frame.shape == image.shape
            assert video.get(cv2.CAP_PROP_FPS) == 30.
            assert abs(float(frame[:, :70, 1].mean())-180) < 10
        finally:
            video.release()
    finally:
        media.close()


def test_audio_and_recording_fail_independently_and_shutdown_cancels_sound(tmp_path):
    sound_entered, cancelled = threading.Event(), threading.Event()
    def player(path, stop, *, duration_s):
        assert duration_s == 10.
        sound_entered.set()
        if stop.wait(2): cancelled.set()
    events = []
    capture_called = threading.Event()
    # Capture errors must never escape into the detector callback or stop sound.
    def broken_capture():
        capture_called.set()
        raise OSError('capture failed')
    media = DetectorMedia(SimpleNamespace(get_frame=broken_capture), tmp_path,
                          dict(record_video=True, alert_sound_enabled=True, alert_sound_path='test.wav'),
                          events.append, player=player)
    media.on_state('ACTIVE', 10.)
    assert sound_entered.wait(2)
    # 录像线程真的截过一次图再切 IDLE：否则停止信号先到，按设计记为「没有画面」而不是截图失败（偶发失败的原因）
    assert capture_called.wait(2)
    media.on_state('ACTIVE', 11.)
    media.on_state('IDLE', 12.)
    media.close()
    assert cancelled.is_set()
    assert sum(e['result'] == 'sound_started' for e in events) == 1
    assert any(e['result'] == 'recording_error' and 'capture failed' in e['error'] for e in events)


def test_new_detector_episode_can_start_recording_again(tmp_path):
    events = []
    media = DetectorMedia(SimpleNamespace(get_frame=lambda: None), tmp_path,
                          dict(record_video=False, alert_sound_enabled=True, alert_sound_path='missing'),
                          events.append, player=lambda *a, **k: None)
    media.on_state('COUNTDOWN', 1.)
    media.on_state('ACTIVE', 2.)
    media.on_state('IDLE', 3.)
    media.on_state('ACTIVE', 4.)
    media.close()
    assert len({e['media_id'] for e in events}) == 2
    assert sum(e['result'] == 'sound_started' for e in events) == 2


@pytest.mark.parametrize('length_ms,plays', [(20000, 1), (2000, 5)])
def test_sound_is_cut_at_ten_seconds_and_short_files_repeat(tmp_path, length_ms, plays):
    path = tmp_path/'提示音.wav'; path.write_bytes(b'test')
    now, commands = [0.], []
    class Audio:
        start, duration = 0., 0.
        def command(self, text):
            commands.append(text)
            if text.endswith(' length'): return str(length_ms)
            if text.startswith('play '):
                self.start, self.duration = now[0], int(text.rsplit(' ', 1)[-1])/1000
            if text.endswith(' mode'):
                return 'playing' if now[0]-self.start < self.duration-.00001 else 'stopped'
            return ''
    class Stop:
        def is_set(self): return False
        def wait(self, seconds): now[0] += seconds; return False
    play_alert(path, Stop(), audio_factory=Audio, clock=lambda: now[0])
    assert now[0] == pytest.approx(10.)
    play_commands = [c for c in commands if c.startswith('play ')]
    assert len(play_commands) == plays
    assert all(' from 0 to ' in c and int(c.rsplit(' ', 1)[-1]) <= 10000 for c in play_commands)
    assert commands[-2].startswith('stop ') and commands[-1].startswith('close ')


def test_missing_audio_file_reports_error_without_crashing_detector(tmp_path):
    events = []
    media = DetectorMedia(None, tmp_path, dict(record_video=False, alert_sound_enabled=True,
                                              alert_sound_path=str(tmp_path/'missing.wav')), events.append)
    media.on_state('ACTIVE', 1.)
    media.close()
    assert any(e['result'] == 'sound_error' for e in events)


def test_detector_passes_saved_output_device_to_audio_player(tmp_path):
    calls,events=[],[]
    def player(path,stop,**kwargs):calls.append(kwargs)
    media=DetectorMedia(None,tmp_path,dict(record_video=False,alert_sound_enabled=True,
                       alert_sound_path='selected.wav',alert_sound_device='headset'),events.append,player=player)
    media.on_state('ACTIVE',1.)
    media.close()
    assert calls == [{'duration_s':10.,'output_device':'headset'}]
    assert next(e for e in events if e['result']=='sound_started')['output_device']=='headset'


def test_play_alert_falls_back_to_system_default_when_device_unavailable(tmp_path, monkeypatch):
    path = tmp_path/'alert.wav'; path.write_bytes(b'test')
    now, commands = [0.], []

    class Audio:
        def command(self, text):
            commands.append(text)
            if text.endswith(' length'):
                return '1000'
            if text.endswith(' mode'):
                return 'stopped'
            return ''

    class Stop:
        def is_set(self):
            return False

        def wait(self, seconds):
            now[0] += seconds
            return False

    def missing_device(*args, **kwargs):
        raise OSError('指定的提示音输出设备不可用')

    monkeypatch.setattr('src.anticheat.audio.play_on_output', missing_device)
    play_alert(path, Stop(), duration_s=0.1, output_device='missing-headset',
               audio_factory=Audio, clock=lambda: now[0])
    assert any(c.startswith('play ') for c in commands)
