from pathlib import Path

from src.ui.contracts import UiEvent
from src.ui.lie_records import LieRecords
from src.ui.workspace.settings import WorkspaceSettings


def test_sound_preview_uses_unsaved_settings_and_can_stop(app, paths, tmp_path, monkeypatch):
    import threading
    from PySide6.QtTest import QTest
    entered = threading.Event()
    calls = []
    def play(path, stop, **kwargs):
        calls.append((path, kwargs))
        entered.set()
        stop.wait(2)
    monkeypatch.setattr('src.ui.workspace.settings.play_alert', play)
    monkeypatch.setattr('src.ui.workspace.settings.audio_outputs', lambda: [('headset', '耳机')])
    settings = WorkspaceSettings(paths, {})
    audio = tmp_path / 'preview.wav'; audio.write_bytes(b'audio')
    settings.sound_path.setText(str(audio))
    settings.sound_device.setCurrentIndex(1)
    settings.sound_test.click()
    assert entered.wait(1)
    assert calls == [(str(audio), dict(duration_s=10., output_device='headset'))]
    settings.sound_test.click()
    for _ in range(30):
        QTest.qWait(10)
        if settings._sound_preview is None: break
    assert settings._sound_preview is None
    assert '停止' in settings.sound_status.text()
    assert not settings.path.exists()


def test_sound_preview_reports_failure(app, paths, tmp_path, monkeypatch):
    from PySide6.QtTest import QTest
    def fail(*args, **kwargs): raise OSError('设备不可用')
    monkeypatch.setattr('src.ui.workspace.settings.play_alert', fail)
    settings = WorkspaceSettings(paths, {})
    audio = tmp_path / 'preview.wav'; audio.write_bytes(b'audio')
    settings.sound_path.setText(str(audio))
    settings.sound_test.click()
    for _ in range(30):
        QTest.qWait(10)
        if settings._sound_preview is None: break
    assert '设备不可用' in settings.sound_status.text()
    assert settings.sound_test.text() == '测试播放'


def test_sound_dialog_owned_by_real_host(app, paths, tmp_path, monkeypatch):
    from PySide6.QtCore import Qt
    from src.ui.workspace.window import WorkspaceWindow
    monkeypatch.setattr('src.ui.workspace.settings.audio_outputs', lambda: [])
    window = WorkspaceWindow(paths, root=tmp_path, startup={})
    window.show()
    window.nav.setCurrentRow(2)
    app.processEvents()
    audio = tmp_path / '提示音.mp3'
    audio.write_bytes(b'audio')
    selection = str(audio)
    def choose(parent, *args):
        parent.winId()  # Native Windows dialogs request an owner HWND.
        assert parent is window
        assert not window.settings.testAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        assert not window.pages.testAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        return selection, ''
    monkeypatch.setattr('src.ui.workspace.settings.QFileDialog.getOpenFileName', choose)
    try:
        window.settings.choose_sound()
        app.processEvents()
        assert window.settings.sound_path.text() == str(audio.resolve())
        assert window.settings.alert_sound.isChecked()
        selection = ''
        window.settings.choose_sound()
        app.processEvents()
        assert window.settings.sound_path.text() == str(audio.resolve())
        assert window.settings.save_btn.isVisible()
    finally:
        window.settings.discard()
        window.close()


def test_sound_picker_and_media_settings_survive_save(app, paths, tmp_path, monkeypatch):
    monkeypatch.setattr('src.ui.workspace.settings.audio_outputs',lambda:[('speaker','扬声器'),('headset','耳机')])
    audio = tmp_path/'提示音.mp3'; audio.write_bytes(b'local audio')
    monkeypatch.setattr('src.ui.workspace.settings.QFileDialog.getOpenFileName',
                        lambda *args: (str(audio), ''))
    settings = WorkspaceSettings(paths, {})
    settings.sound_choose.click()
    assert settings.alert_sound.isChecked()
    assert settings.sound_path.text() == str(audio.resolve())
    settings.record_video.setChecked(False)
    settings.sound_device.setCurrentIndex(settings.sound_device.findData('headset'))
    settings.save()
    assert not settings.dirty
    restored = WorkspaceSettings(paths, {})
    assert restored.alert_sound.isChecked() and not restored.record_video.isChecked()
    assert Path(restored.sound_path.text()) == audio
    assert restored.sound_device.currentData() == 'headset'
    monkeypatch.setattr('src.ui.workspace.settings.audio_outputs',lambda:[('speaker','扬声器')])
    restored.sound_refresh.click()
    assert restored.sound_device.currentData() == 'headset'
    assert '未连接' in restored.sound_device.currentText()
    audio.unlink()
    restored.save()
    assert '提示音文件' in restored.message.text()


def test_late_recording_result_attaches_to_correct_episode(tmp_path):
    records = LieRecords(tmp_path/'records.json')
    records.accept([UiEvent(1., 'lie_detector', {'state':'ACTIVE','monotonic':100.}),
                    UiEvent(2., 'lie_detector', {'state':'IDLE','monotonic':101.}),
                    UiEvent(3., 'lie_detector', {'state':'ACTIVE','monotonic':200.})], {})
    records.accept([UiEvent(4., 'lie_detector_media', dict(trigger_monotonic=100.,
                         result='recording_finished', video_path='old.avi', frames=120))], {})
    data = records.list()
    assert 'recording' not in data[0]
    assert data[1]['recording']['video_path'] == 'old.avi'
    assert LieRecords(records.path).list()[1]['recording']['frames'] == 120
    records.accept([UiEvent(5., 'lie_detector_media', dict(trigger_monotonic=100.,
                        result='sound_error', error='invalid audio'))], {})
    assert records.list()[1]['sound']['error'] == 'invalid audio'
    assert 'error' not in records.list()[1]['recording']


def test_record_detail_opens_local_video(app, paths, tmp_path, monkeypatch):
    from src.ui.workspace.records import WorkspaceTools
    video = tmp_path/'test.avi'; video.write_bytes(b'video')
    opened = []
    monkeypatch.setattr('src.ui.workspace.records.QDesktopServices.openUrl', lambda url: opened.append(url))
    tools = WorkspaceTools(paths, lambda: [dict(kind='测谎事件', recording={'video_path':str(video)})])
    tools.records_table.selectRow(0)
    assert tools.video_btn.isEnabled()
    tools.video_btn.click()
    assert opened[0].toLocalFile() == str(video).replace('\\','/')


def test_media_settings_persist_in_selected_character_without_mutating_runtime(tmp_path):
    import numpy as np
    from src.ui.character_profiles import CharacterProfiles
    from src.ui.live_config import LiveConfigStore
    from src.common.config import load_config
    config=tmp_path/'config';config.mkdir()
    (config/'default.yaml').write_text('character: {name: test}\nanticheat: {record_video: true}\n'
                                       'physics: {speed_percent: 100, jump_percent: 100}\n',encoding='utf-8')
    profiles=CharacterProfiles(tmp_path)
    from tests.ui.fakes.templates import readable_capture
    readable_capture(profiles, 'test')
    running=load_config(config)
    values=dict(character='test',job='法师（冰，雷）',skill='thunderbolt',attack='A',jump='ALT',
                speed=100,power=100,enabled=True,solve=True,resume=True,delay=2.,
                record_video=False,alert_sound=True,sound_path=str(tmp_path/'音频.wav'),sound_device='headset-id')
    LiveConfigStore(tmp_path,startup=running).save(values,{})
    loaded=load_config(config)['anticheat']
    assert loaded['record_video'] is False and loaded['alert_sound_enabled'] is True
    assert loaded['alert_sound_path'] == values['sound_path']
    assert loaded['alert_sound_device'] == 'headset-id'
    assert running['anticheat'] == {'record_video':True}


def test_selected_output_is_resolved_by_id_and_missing_device_is_rejected(app,monkeypatch):
    import pytest
    from types import SimpleNamespace
    import src.anticheat.audio as audio
    device=SimpleNamespace(id=lambda:b'headset',description=lambda:'耳机')
    monkeypatch.setattr(audio,'QMediaDevices',SimpleNamespace(audioOutputs=lambda:[device]))
    selected=audio.audio_outputs()[0][0]
    assert audio.resolve_output(selected) is device
    with pytest.raises(OSError,match='不可用'):
        audio.resolve_output('old-device-id')


def test_selected_output_routes_file_and_ten_second_limit_to_device_player(app,tmp_path,monkeypatch):
    import threading
    from src.anticheat.media import play_alert
    calls=[]
    audio=tmp_path/'test.mp3';audio.write_bytes(b'decode in backend')
    monkeypatch.setattr('src.anticheat.audio.play_on_output',
                        lambda path,stop,device_id,**kw:calls.append((path,device_id,kw)))
    play_alert(audio,threading.Event(),output_device='selected-headset')
    assert calls==[(audio.resolve(),'selected-headset',{'duration_s':10.})]
