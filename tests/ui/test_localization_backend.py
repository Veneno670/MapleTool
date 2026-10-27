"""UI selection is per character, restart-only, and reversible."""
import json

import cv2
import numpy as np

from src.ui.character_profiles import CharacterProfiles
from src.ui.live_config import LiveConfigStore
from src.ui.workspace_settings import WorkspaceSettings
from src.common.config import load_config


def project(tmp_path):
    (tmp_path/'config').mkdir()
    (tmp_path/'config/default.yaml').write_text(
        'character: {name: Tester}\nphysics: {speed_percent: 100, jump_percent: 100}\n', encoding='utf-8')
    frame = np.full((768, 1366, 3), 40, np.uint8)
    frame[460:486, 600:750] = (125, 90, 35)
    cv2.putText(frame, 'PLAYER', (612, 480), cv2.FONT_HERSHEY_SIMPLEX, .7, (255,255,255), 2)
    profiles = CharacterProfiles(tmp_path)
    profiles.capture('Tester', frame, (600,460,150,26), (600,490,150,20), feet=(670,453))
    return tmp_path


def test_save_restart_and_switch_back_preserves_running_config_and_templates(app, paths, tmp_path):
    root = project(tmp_path)
    startup = load_config(root/'config')
    source = CharacterProfiles(root).template_dir('Tester')
    originals = {p.name:p.read_bytes() for p in source.iterdir()}
    settings = WorkspaceSettings(paths, startup, store=LiveConfigStore(root,startup=startup))
    assert settings.localization_backend.currentData() == 'legacy'
    settings.localization_backend.setCurrentIndex(settings.localization_backend.findData('standalone'))
    assert settings.dirty
    settings.save()
    assert not settings.dirty and settings.restart_pending, settings.message.text()
    assert startup.get('localization', {}).get('backend', 'legacy') == 'legacy'
    loaded = load_config(root/'config')
    assert loaded['localization']['backend'] == 'standalone'
    settings.close()
    reopened = WorkspaceSettings(paths, loaded, store=LiveConfigStore(root,startup=loaded))
    assert reopened.localization_backend.currentData() == 'standalone'
    reopened.localization_backend.setCurrentIndex(reopened.localization_backend.findData('legacy'))
    reopened.save()
    assert not reopened.dirty
    assert load_config(root/'config')['localization']['backend'] == 'legacy'
    assert originals == {p.name:p.read_bytes() for p in source.iterdir()}
    reopened.close()


def test_missing_new_templates_rejects_save_without_losing_old_selection(app, paths, tmp_path):
    root = project(tmp_path)
    source = CharacterProfiles(root).template_dir('Tester')
    (source/'meta.json').write_text(json.dumps({'client_size':[1366,768]}), encoding='utf-8')
    startup = load_config(root/'config')
    settings = WorkspaceSettings(paths, startup, store=LiveConfigStore(root,startup=startup))
    settings.localization_backend.setCurrentIndex(settings.localization_backend.findData('standalone'))
    settings.save()
    assert settings.dirty and '脚底' in settings.message.text()
    assert load_config(root/'config').get('localization', {}).get('backend', 'legacy') == 'legacy'
    settings.discard()
    assert settings.localization_backend.currentData() == 'legacy'
    settings.close()


def test_narrow_nameplate_rejects_standalone_save_with_recapture_hint(app, paths, tmp_path):
    root = project(tmp_path)
    source = CharacterProfiles(root).template_dir('Tester')
    narrow = np.full((18, 45, 3), (125, 90, 35), np.uint8)
    cv2.putText(narrow, 'AB', (6, 14), cv2.FONT_HERSHEY_SIMPLEX, .45, (255, 255, 255), 1)
    (source/'nametag.png').write_bytes(cv2.imencode('.png', narrow)[1].tobytes())
    startup = load_config(root/'config')
    settings = WorkspaceSettings(paths, startup, store=LiveConfigStore(root,startup=startup))
    settings.localization_backend.setCurrentIndex(settings.localization_backend.findData('standalone'))
    settings.save()
    assert settings.dirty and '48px' in settings.message.text()
    assert load_config(root/'config').get('localization', {}).get('backend', 'legacy') == 'legacy'
    settings.close()


def test_old_caller_preserves_saved_backend(app, paths, tmp_path):
    root = project(tmp_path)
    CharacterProfiles(root).save('Tester', {'localization':{'backend':'standalone'}})
    startup = load_config(root/'config')
    store = LiveConfigStore(root,startup=startup)
    settings = WorkspaceSettings(paths,startup,store=store)
    values = settings.values()
    del values['localization_backend']
    store.save(values, values)
    assert load_config(root/'config')['localization']['backend'] == 'standalone'
    settings.close()


def test_new_character_does_not_inherit_previous_backend(app, paths, tmp_path):
    root = project(tmp_path)
    profiles = CharacterProfiles(root)
    profiles.save('Tester', {'localization':{'backend':'standalone'}})
    profiles.save('Other', {'character':{'name':'Other'}})
    startup = load_config(root/'config')
    settings = WorkspaceSettings(paths,startup,store=LiveConfigStore(root,startup=startup))
    settings.character.setCurrentText('Other')
    settings.select_character()
    assert settings.localization_backend.currentData() == 'legacy'
    settings.discard()
    assert settings.localization_backend.currentData() == 'standalone'
    settings.close()


def test_overview_shows_running_backend_independent_of_draft(app):
    from dataclasses import replace
    from src.ui.demo import DemoBackend
    from src.ui.overview import OverviewPanel
    backend = DemoBackend()
    panel = OverviewPanel()
    snapshot = backend.snapshot()
    panel.set_snapshot(replace(snapshot, system=dict(snapshot.system, localization_backend='standalone')), backend.config)
    assert '新版人物识别' in panel.system_info.text()
    panel.set_snapshot(replace(snapshot, system=dict(snapshot.system, localization_backend='legacy')), backend.config)
    assert '旧版人物识别' in panel.system_info.text()
    panel.close()
    backend.close()


def test_pending_page_resize_is_cancelled_when_window_destroyed(app, paths, tmp_path, monkeypatch):
    from src.ui.workspace import WorkspaceWindow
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
