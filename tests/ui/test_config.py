import copy
import os
import pytest
import yaml


def test_save_preserves_unknowns_and_requires_restart(paths):
    from src.ui.config_store import PreviewConfigStore
    store = PreviewConfigStore(paths)
    original = store.load()
    startup = copy.deepcopy(original.values)
    path = paths.config_dir / "local.yaml"
    values = yaml.safe_load(path.read_text(encoding="utf-8"))
    values["anticheat"] = {"future_feature": {"enabled": True}}
    path.write_text(yaml.safe_dump(values), encoding="utf-8")
    loaded = store.load()
    saved = store.save({"sweep": {"tower_every_laps": 3}}, loaded.revision)
    assert saved.values["anticheat"]["future_feature"]["enabled"] is True
    assert saved.values["sweep"]["tower_every_laps"] == 3
    assert startup["sweep"]["tower_every_laps"] == 2
    assert path.with_suffix(".yaml.bak").exists()


@pytest.mark.parametrize("change", [
    {"physics": {"walk_speed": 999}},
    {"sweep": {"tower_every_laps": -1}},
    {"sweep": {"tower_every_laps": float("nan")}},
    {"sweep": {"tower_every_laps": True}},
    {"sweep": {"tower_trigger": "unknown"}},
    {"combat": {"skill": "missing"}},
    {"input": {"keys": {"attack": "INVALID"}}},
    {"input": {"keys": {"attack": "LEFT"}}},
    {"bot": {"map_id": "103010000"}},
])
def test_invalid_values_do_not_write(paths, change):
    from src.ui.config_store import PreviewConfigStore, ConfigValidationError
    store = PreviewConfigStore(paths)
    s = store.load()
    path = paths.config_dir / "local.yaml"
    before = path.read_bytes()
    with pytest.raises(ConfigValidationError):
        store.save(change, s.revision)
    assert path.read_bytes() == before


def test_conflict_and_write_failure_leave_original(paths, monkeypatch):
    from src.ui.config_store import PreviewConfigStore, ConfigConflictError
    store = PreviewConfigStore(paths)
    loaded = store.load()
    path = paths.config_dir / "local.yaml"
    path.write_bytes(path.read_bytes() + b"\n# external edit\n")
    before = path.read_bytes()
    with pytest.raises(ConfigConflictError):
        store.save({"sweep": {"tower_every_laps": 4}}, loaded.revision)
    loaded = store.load()
    def fail(*_):
        raise OSError("disk denied")
    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        store.save({"sweep": {"tower_every_laps": 4}}, loaded.revision)
    assert path.read_bytes() == before
    assert not list(paths.config_dir.glob("*.tmp"))


def test_settings_save_does_not_change_runtime(app, paths):
    from src.ui.config_store import PreviewConfigStore
    from src.ui.settings_panel import SettingsPanel
    store = PreviewConfigStore(paths)
    panel = SettingsPanel(store, store.load().values)
    panel.frequency.setValue(4)
    panel.save()
    assert panel.startup["sweep"]["tower_every_laps"] == 2
    assert store.load().values["sweep"]["tower_every_laps"] == 4
    assert "重启" in panel.message.text()
    panel.close()
