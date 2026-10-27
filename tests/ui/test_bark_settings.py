from src.common.bark import load_settings
from src.ui.bark_settings import BarkSettings

URL = 'https://api.day.app/fake-device-key/'


def test_save_and_reopen_without_character_templates(app, tmp_path):
    path = tmp_path/'config/bark.local.json'
    panel = BarkSettings(path)
    panel.enabled.setChecked(True)
    panel.url.setText(URL+'测试/内容')
    panel.manual.setChecked(False)
    panel.save()
    assert load_settings(path) == dict(enabled=True, url=URL, manual_stop=False)
    reopened = BarkSettings(path)
    assert reopened.enabled.isChecked() and not reopened.manual.isChecked()
    assert reopened.url.text() == URL
    assert reopened.url.echoMode() == reopened.url.EchoMode.Password
    panel.close(); reopened.close()


def test_test_button_sends_unsaved_address_without_enabling(app, tmp_path, monkeypatch):
    import src.ui.bark_settings as ui
    calls = []
    monkeypatch.setattr(ui, 'send_push', lambda *args: calls.append(args))
    path = tmp_path/'config/bark.local.json'
    panel = BarkSettings(path)
    panel.url.setText(URL)
    panel.test()
    assert panel._job['done'].wait(2)
    panel.poll()
    assert calls[0][0] == URL and '测试' in calls[0][1]
    assert not path.exists() and not panel.enabled.isChecked()
    assert panel.test_button.isEnabled() and '服务已接受' in panel.status.text()
    panel.close()


def test_test_failure_is_safe_and_preview_is_disabled(app, tmp_path, monkeypatch):
    import src.ui.bark_settings as ui
    def fail(*_): raise RuntimeError(URL)
    monkeypatch.setattr(ui, 'send_push', fail)
    panel = BarkSettings(tmp_path/'bark.local.json')
    panel.url.setText(URL)
    panel.test()
    assert panel._job['done'].wait(2)
    panel.poll()
    assert '失败' in panel.status.text() and URL not in panel.status.text()
    preview = BarkSettings(tmp_path/'preview.json', preview=True)
    assert not preview.test_button.isEnabled() and not preview.save_button.isEnabled()
    panel.close(); preview.close()
