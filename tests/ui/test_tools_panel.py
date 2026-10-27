import pytest
from src.ui.tools_panel import ToolsPanel, read_log, tool_catalog


def test_tools_disabled_and_log_is_explicit(app, paths, tmp_path):
    p=ToolsPanel(paths)
    assert all(not b.isEnabled() for b in p.tool_buttons)
    assert not p.advanced.isChecked()
    assert len(tool_catalog()) >= 6
    log=tmp_path/"session.jsonl"; log.write_text('{"type":"cast"}\n',encoding="utf-8")
    assert 'cast' in read_log(log)
    log.write_bytes(b"x"*(2**20+1))
    with pytest.raises(ValueError): read_log(log)


def test_settings_preserves_startup_and_readonly_groups(app,paths):
    from src.ui.config_store import PreviewConfigStore,defaults
    from src.ui.settings_panel import SettingsPanel
    cfg=defaults(); cfg["anticheat"]={"auto_resume":True}
    p=SettingsPanel(PreviewConfigStore(paths),cfg)
    assert "测谎" in p.readonly_groups
    assert "True" in p.readonly_groups["测谎"].text()
    assert "未接入" in p.runtime_toggle.text()
    assert not p.runtime_toggle.isEnabled()
