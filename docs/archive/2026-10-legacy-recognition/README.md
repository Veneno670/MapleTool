# 旧版人物与小地图识别（2026-10-29 删除）

用户 2026-10-29 决定只保留新版识别（`src/player/standalone/`）。旧实现及新旧切换开关删除；源码可从 Git 历史（`cc11f90` 及之前）恢复。

## 删除的运行代码

- `src/player/` 的 `tracker.py`（SelfTracker）、`identity.py`、`evidence.py`、`appearance.py`、`camera.py`、`scene.py`、`others.py`（OtherDotDetector）、`backend.py`（`localization.backend` 开关）；`templates.py` 只保留截图用的掩码工具。
- 主界面配置页“人物与小地图识别”下拉框；旧配置/草稿中的 `localization.backend`、`localization_backend` 读取时丢弃。
- `config/default.yaml` 中只被旧版读取的 `perception.self_tracking.*` 阈值、`minimap.others.max_missed`/`red_hsv`。

保留：`src/player/contract.py`（数据契约）；`src/minimap/tracker.py`（`MapIdentifier` 地图识别仍用其中的 `MinimapTracker`，定位不再使用）。

## 归档的脚本、测试与数据（`.txt` 后缀保存原文）

| 原位置 | 说明 |
| --- | --- |
| `scripts/evaluate_perception.py`、`validate_m4_fix.py` | M4 感知评估（依赖 SelfTracker） |
| `scripts/replay_self_tracking.py` | 06A §11 人物识别离线回放 |
| `scripts/exp_skill_sweep.py`、`exp_skill_boundary_active.py`、`analyze_skill_sweep.py`、`skill_sweep_model.py` | A7 技能范围标定实验 |
| `tests/test_perception_evaluation.py`、`test_skill_boundary_active.py`、`test_skill_sweep.py` | 上述脚本的测试 |
| `config/a7_mp_glyphs.json`、`a7_boundary_positions.json` | A7 HUD 字形与边界标定数据（HealthReader 已于同日删除） |

旧版专属测试（`test_player_evidence/identity/others/scene/tracker.py`、`_player_synth.py` 等）直接删除。

## 已知差异

`tests/test_localization.py` 中三张早期小地图截图（R9 绳顶、黄点压在黄色涂鸦上 ×2）旧版能定位，新版找不到黄点；已标为 `xfail(strict=True)` 保留。

## 2026-10-30 补充归档的文档

- [M8_PLAYER_EDGE_RISK.md](M8_PLAYER_EDGE_RISK.md)：地图尽头时角色不在画面中心导致认错人的风险预案（原 `docs/backlog/M8_PLAYER_EDGE_RISK.md`，待开发编号 B02）。分析对象是旧版的"居中先验"，该实现已删除；新版识别如出现类似问题需另立方案。
