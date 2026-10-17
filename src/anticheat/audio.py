"""Explicit output routing for local alerts. Qt multimedia stays in its own event loop."""
from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer, Qt, QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaDevices, QMediaPlayer
import shiboken6


def audio_outputs():
    return [(bytes(device.id()).hex(), device.description()) for device in QMediaDevices.audioOutputs()]


def resolve_output(device_id):
    device = next((d for d in QMediaDevices.audioOutputs() if bytes(d.id()).hex() == device_id), None)
    if device is None:
        raise OSError('指定的提示音输出设备不可用，请连接设备或重新选择播放通道')
    return device


def play_on_output(path, stop, device_id, *, duration_s=10.):
    if QCoreApplication.instance() is None:
        raise RuntimeError('音频输出设备播放需要控制台应用运行')
    # All playback QObjects and timers are created, used, and destroyed on this worker thread.
    device = resolve_output(device_id)
    loop = QEventLoop()
    output = QAudioOutput(device, loop)
    player = QMediaPlayer(loop)
    player.setAudioOutput(output)
    player.setLoops(QMediaPlayer.Infinite)
    deadline, startup, cancellation = QTimer(loop), QTimer(loop), QTimer(loop)
    deadline.setSingleShot(True)
    deadline.setTimerType(Qt.TimerType.PreciseTimer)
    startup.setSingleShot(True)
    errors, started = [], [False]

    def fail(message):
        errors.append(message)
        loop.quit()

    def state_changed(state):
        if state == QMediaPlayer.PlaybackState.PlayingState and not started[0]:
            started[0] = True
            startup.stop()
            deadline.start(max(1, round(duration_s*1000)))

    def check():
        if stop.is_set():
            loop.quit()
        elif not any(bytes(d.id()).hex() == device_id for d in QMediaDevices.audioOutputs()):
            fail('提示音输出设备已断开，已停止播放')

    player.playbackStateChanged.connect(state_changed)
    player.errorOccurred.connect(lambda _code, text: fail(text or '提示音解码/播放失败'))
    deadline.timeout.connect(loop.quit)
    startup.timeout.connect(lambda: fail('提示音加载超时'))
    cancellation.timeout.connect(check)
    try:
        if stop.is_set():
            return
        player.setSource(QUrl.fromLocalFile(str(path)))
        startup.start(5000)
        cancellation.start(50)
        player.play()
        if not errors:
            loop.exec()
    finally:
        deadline.stop(); startup.stop(); cancellation.stop()
        player.stop()
        player.setSource(QUrl())
        player.setAudioOutput(None)
        shiboken6.delete(loop)
    if errors:
        raise OSError(errors[0])
