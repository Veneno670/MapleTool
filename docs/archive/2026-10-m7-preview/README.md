# 旧七页预览窗口与离线回放（2026-10-29 归档）

正式主界面（`src.ui.host` → `WorkspaceWindow`）不使用这些模块。按用户 2026-10-29 的整理决定归档；源码以 `.py.txt` / `.cmd.txt` 保存原文，避免被误执行或被 pytest 收集。也可从 Git 历史（`8130a9b` 及之前）恢复原文件。

## 源码（原位置 `src/ui/`）

| 文件 | 用途 |
| --- | --- |
| `app.py` | 旧独立入口：`--demo` / `--replay` / `--resources` / `--validate-case`；`--patrol-editor` 已由 `src/ui/editor_app.py` 接替 |
| `window.py` | 旧七页 `M7Window` |
| `overview.py`、`settings_panel.py`、`tools_panel.py`、`anticheat_panel.py`、`render_panel.py`、`patrol_editor.py`、`recording.py` | `M7Window` 的页面和组件 |
| `replay.py`、`offline_check.py` | 离线回放后端与一键离线验收 |
| `qa_capture.py`、`offline_qa.py`、`render_qa.py`、`render_handoff_qa.py`、`render_library_qa.py`、`route_demo_qa.py`、`workspace_qa.py` | 离屏截图验收脚本 |

## 启动脚本（原位置 `scripts/launchers/`）

`run_m7_preview.cmd`、`run_m7_replay.cmd`、`run_m7_offline_check.cmd`。`run_mapletool.cmd --preview` / `src.ui.host --preview` 同时移除。

## 测试（原位置 `tests/ui/`）

整文件归档：`test_recording.py`、`test_render_handoff.py`、`test_tools_panel.py`。其余测试文件中只针对上述模块的测试函数已删除，见对应提交。

## 未归档、仍在使用

- 演示后端 `demo.py`、`demo_scene.py`、`resume_simulator.py` 和故障注入 `faults.py` 移到 `tests/ui/fakes/`，作为 UI 测试替身。
- `src/ui/demo_config.yaml` 是 `config_store.defaults()` 的默认配置，留在原处。
- 文档 [M7_OFFLINE.md](M7_OFFLINE.md) 随本目录归档。

## 2026-10-30 补充归档的文档

- [M7_SPEC.md](M7_SPEC.md)：七页独立控制台的设计基线（原 `docs/M7_SPEC.md`）。
- [M7_LIVE_INTEGRATION_SPEC.md](M7_LIVE_INTEGRATION_SPEC.md)：主界面接入真实后端的开发说明（原 `docs/M7_LIVE_INTEGRATION_SPEC.md`）。接入已完成，现行用法见 [M7_LIVE](../../guides/M7_LIVE.md)。
