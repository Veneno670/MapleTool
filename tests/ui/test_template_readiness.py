"""保存角色设置前检查新版人物识别模板是否可用；保存只在重启后生效。"""
import json

import cv2
import numpy as np

from src.ui.character_profiles import CharacterProfiles
from src.ui.live_config import LiveConfigStore
from src.ui.workspace.settings import WorkspaceSettings
from src.common.config import load_config


def project(tmp_path):
    (tmp_path/'config').mkdir()
    (tmp_path/'config/default.yaml').write_text(
        'character: {name: Tester}\nphysics: {speed_percent: 100, jump_percent: 100}\n', encoding='utf-8')
    frame = np.full((768, 1366, 3), 40, np.uint8)
    frame[460:486, 600:750] = (125, 90, 35)
    cv2.putText(frame, 'PLAYER', (612, 480), cv2.FONT_HERSHEY_SIMPLEX, .7, (255,255,255), 2)
    profiles = CharacterProfiles(tmp_path)
    profiles.capture('Tester', frame, (600,460,150,26), feet=(670,453))
    return tmp_path


def test_save_requires_restart_and_preserves_templates(app, paths, tmp_path):
    root = project(tmp_path)
    startup = load_config(root/'config')
    source = CharacterProfiles(root).template_dir('Tester')
    originals = {p.name:p.read_bytes() for p in source.iterdir()}
    settings = WorkspaceSettings(paths, startup, store=LiveConfigStore(root,startup=startup))
    settings.speed.setValue(120)
    assert settings.dirty
    settings.save()
    assert not settings.dirty and settings.restart_pending, settings.message.text()
    assert startup['physics']['speed_percent'] == 100
    assert load_config(root/'config')['physics']['speed_percent'] == 120
    assert originals == {p.name:p.read_bytes() for p in source.iterdir()}
    settings.close()


def test_missing_feet_calibration_rejects_save(app, paths, tmp_path):
    root = project(tmp_path)
    source = CharacterProfiles(root).template_dir('Tester')
    (source/'meta.json').write_text(json.dumps({'client_size':[1366,768]}), encoding='utf-8')
    startup = load_config(root/'config')
    settings = WorkspaceSettings(paths, startup, store=LiveConfigStore(root,startup=startup))
    settings.speed.setValue(120)
    settings.save()
    assert settings.dirty and '脚底' in settings.message.text()
    assert load_config(root/'config')['physics']['speed_percent'] == 100
    settings.close()


def test_narrow_nameplate_rejects_save_with_recapture_hint(app, paths, tmp_path):
    root = project(tmp_path)
    source = CharacterProfiles(root).template_dir('Tester')
    narrow = np.full((18, 45, 3), (125, 90, 35), np.uint8)
    cv2.putText(narrow, 'AB', (6, 14), cv2.FONT_HERSHEY_SIMPLEX, .45, (255, 255, 255), 1)
    (source/'nametag.png').write_bytes(cv2.imencode('.png', narrow)[1].tobytes())
    startup = load_config(root/'config')
    settings = WorkspaceSettings(paths, startup, store=LiveConfigStore(root,startup=startup))
    settings.speed.setValue(120)
    settings.save()
    assert settings.dirty and '48×8px' in settings.message.text() and '重新截取' in settings.message.text()
    settings.close()


def test_saved_draft_with_obsolete_backend_field_still_loads(app, paths, tmp_path):
    settings = WorkspaceSettings(paths, load_config())
    draft = {**settings.defaults(), 'localization_backend': 'legacy'}
    settings.path.parent.mkdir(parents=True, exist_ok=True)
    settings.path.write_text(json.dumps(draft), encoding='utf-8')
    settings.load()
    assert settings.save_btn.isEnabled() and not settings.dirty
    settings.close()


def test_pending_page_resize_is_cancelled_when_window_destroyed(app, paths, tmp_path, monkeypatch):
    from src.ui.workspace.window import WorkspaceWindow
    import shiboken6
    window = WorkspaceWindow(paths, root=tmp_path)
    app.processEvents()
    calls = []
    monkeypatch.setattr(window.content_scroll, 'fit_design', lambda: calls.append('resize'))
    window.change_page(2)
    window.close()
    shiboken6.delete(window)
    app.processEvents()
    assert calls == []
