"""Opt-in real Bundle import through the production main-window widgets."""
import json
import os
from pathlib import Path
import time

import pytest
from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest

from src.ui.workspace.window import WorkspaceWindow


@pytest.mark.skipif(os.environ.get("MAPLE_TEST_BUNDLE_IMPORT") != "1", reason="explicit local Bundle integration only")
def test_main_ui_real_import_and_reopen(app, paths, tmp_path):
    root = Path(__file__).resolve().parents[2]
    window = WorkspaceWindow(paths, root=tmp_path, data_root=tmp_path / "data/maps", startup={})
    window.show()
    window.nav.setCurrentRow(1)
    app.processEvents()
    editor = window.editor
    editor.root_dir = tmp_path
    assert editor.bundle is None
    ticks = []
    heartbeat = QTimer()
    heartbeat.timeout.connect(lambda: ticks.append(time.monotonic()))
    heartbeat.start(50)
    try:
        editor.map_id_edit.setText("invalid")
        QTest.mouseClick(editor.import_btn, Qt.MouseButton.LeftButton)
        assert editor.import_future is None
        assert "地图 ID" in editor.status.text()
        editor.map_id_edit.setText("103000202")
        QTest.mouseClick(editor.import_btn, Qt.MouseButton.LeftButton)
        future = editor.import_future
        assert future is not None and not editor.import_btn.isEnabled()
        assert not editor.map_id_edit.isEnabled()
        assert "低资源模式" in editor.status.text()
        editor.import_map_id()
        assert editor.import_future is future  # duplicate submission is ignored
        deadline = time.monotonic() + 120
        while editor.import_future is not None and time.monotonic() < deadline:
            QTest.qWait(20)  # actual QTimer polls the worker; do not invoke poll_import manually
        assert editor.import_future is None, editor.status.text()
        assert editor.import_btn.isEnabled() and editor.map_id_edit.isEnabled()
        assert editor.bundle is not None, editor.status.text()
        assert editor.bundle.graph.map_id == "103000202"
        assert editor.canvas.image is not None
        assert "已从游戏 Bundle 生成地图与高清图" in editor.status.text()
        assert len(ticks) >= 10
        assert max(b - a for a, b in zip(ticks, ticks[1:])) < 3
        report = json.loads((tmp_path / "data/maps/103000202/render-report.json").read_text(encoding="utf-8"))
        assert report["status"] == "ok" and not report["missing"]
        import_result = json.loads((root / ".runtime/map-import-103000202-result.json").read_text(encoding="utf-8"))
        resources = import_result["resources"]
        assert resources["memory_limit_bytes"] == 2 * 1024 ** 3
        assert resources["peak_job_bytes"] < resources["memory_limit_bytes"]
        assert resources["cpu_affinity"].bit_count() == 1
        evidence = root / ".runtime/map-import-ui-check.png"
        assert window.grab().save(str(evidence))
        (root / ".runtime/map-import-ui-check.json").write_text(json.dumps({
            "import": import_result, "status": editor.status.text(),
            "heartbeat_ticks": len(ticks), "maximum_ui_gap_seconds": max(b - a for a, b in zip(ticks, ticks[1:])),
            "render_status": report["status"], "missing": report["missing"]
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        QTest.mouseClick(editor.import_btn, Qt.MouseButton.LeftButton)
        deadline = time.monotonic() + 30
        while editor.import_future is not None and time.monotonic() < deadline:
            QTest.qWait(20)
        assert editor.import_future is None and "直接打开" in editor.status.text()
    finally:
        heartbeat.stop()
        window.close()
