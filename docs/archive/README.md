# 历史文档归档

这里保存已经被新实现替代、已退役或仅记录特定历史阶段的方案、审核、报告和界面交接文档，不作为当前功能说明。
现行文档总览见[文档索引](../README.md)，安装与启动见[项目 README](../../README.md)。

## 2026-12-07 整理归档

按功能退役与版本演进，将 2026-10 至 2026-11 的历史阶段文档从现行目录迁入以下子目录：

- **`2026-10-m7-design/`**：2026-10-13~14 主界面视觉定稿与接入过渡文档（`M7_UI_APPROVED.md`、`M7_TYPOGRAPHY.md`、`M7_CORE_ADAPTER.md` 及 `m7-design/` 定稿参考截图）。
- **`2026-10-milestones/`**：早期里程碑交付说明与已替代规格：
  - `PRESTART_CHECKLIST.md`（2026-10-09 立项开工清单，单机 WGC/SendInput 阶段）
  - `M7_LIVE.md`、`M7_RENDER_EDITOR.md`、`M7_ROUTE_DEMO.md`、`INDEPENDENT_PREVIEW.md`、`MAP_IMPORT_LOW_RESOURCE.md`（2026-10-12~15 各功能交付记录；独立路线编辑器已于 2026-12 移除，现行操作统一见 `docs/guides/USER_GUIDE.md`）
  - `M8_ANCHOR_PATROL_SPEC.md`（旧定点巡逻规格；已于 2026-11-04 合并为单平台守站点/追怪/吃花，定时巡逻与两端往返已移除）
- **`2026-10-early-design/`**：2026-10 早期总体与分模块参考设计（`00_系统架构与数据流总览.md` ~ `05_战斗状态机与多层巡逻决策.md`）、已删除实现的 `06A_人物识别模块开发文档.md`（现行人物识别见 `docs/specs/PLAYER_RECOGNITION_REWRITE.md`）以及 `06_离线交付说明.md`。
- **`2026-10-plans/`**：2026-10 已完成的阶段执行计划（`2026-10-12` ~ `2026-10-31`，含 M7 接口对齐、独立预览、目录清理、10-29 代码结构整理与跌落回位草案）。
- **`2026-10-11-reports/`**：2026-10~11 已被新版本取代的阶段报告、迁移日志与旧版实测清单（`CPU_PARALLEL_PERCEPTION.md`、`M5_FIXED_PATROL_REPORT.md`、`M5_SPAWN_DEBT_REVISION.md`、`UI_DIRECTORY_MIGRATION.md`、`2026-10-27_定点巡逻长测逻辑检查.md`、`2026-11-11_吃花错过分析.md`、`2026-11-18_模块整理与优化建议.md`、`2026-11-22_实测清单.md`、`2026-11-24_双机实测清单.md`、`2026-11-25_待验证总清单.md`）。
- **`2026-10-research/`**：2026-10-31 进阶移动、怪物追击与开源脚本对比调研（`2026-10-31-*.md`）。

## 2026-10-29 整理归档

- [旧巡逻策略](2026-10-legacy-strategies/README.md)：`dynamic`、三锚点与静态巡逻的源码、测试和删除清单。
- [旧版人物与小地图识别](2026-10-legacy-recognition/README.md)：删除清单、归档的评估 / A7 实验脚本、标定数据与 B02 预案（`M8_PLAYER_EDGE_RISK.md`）。
- [旧七页预览窗口与离线回放](2026-10-m7-preview/README.md)：`M7Window`、演示 / 回放 / 离线验收入口和截图验收脚本（源码以 `.py.txt` 保存）。

## 2026-10-22 整理归档

- [M3/M4/M5 阶段计划及验证记录](2026-10-stages/README.md)：20 个文件从文档根层归档（19 篇 Markdown + 1 个验证 JSON）。
- [早期失效诊断工具](legacy-tools/README.md)：4 个从 `tools/` 归档的旧脚本（以 `.py.txt` 保存）。

## 2026-10-20 早期归档（`2026-10-pre-06/`）

本机额外保留的旧 UI 对照截图原件曾备份于 `E:\MapleTool-archives\20261020-160649`（当前程序不读取）。仓库内保留的早期文档清单：

- [02A_定点模式人物识别实施记录.md](2026-10-pre-06/docs/design/02A_定点模式人物识别实施记录.md)
- [02A_定点模式人物识别重构开发方案.md](2026-10-pre-06/docs/design/02A_定点模式人物识别重构开发方案.md)
- [02A_定点模式实机标定计划.md](2026-10-pre-06/docs/design/02A_定点模式实机标定计划.md)
- [2026-10-18_定点识别实现复审.md](2026-10-pre-06/docs/reviews/2026-10-18_定点识别实现复审.md)
- [2026-10-18_定点识别实现审核.md](2026-10-pre-06/docs/reviews/2026-10-18_定点识别实现审核.md)
- [2026-10-18_定点识别第三轮审核.md](2026-10-pre-06/docs/reviews/2026-10-18_定点识别第三轮审核.md)
- [PLAYER_RECOGNITION_CODE_MAP.md](2026-10-pre-06/docs/PLAYER_RECOGNITION_CODE_MAP.md)
- [PLAYER_JOINT_IDENTITY.md](2026-10-pre-06/docs/PLAYER_JOINT_IDENTITY.md)
- [PERCEPTION_CONTINUITY.md](2026-10-pre-06/docs/PERCEPTION_CONTINUITY.md)
- [M7_PLAN.md](2026-10-pre-06/docs/M7_PLAN.md)
- [M7_IMPLEMENTATION.md](2026-10-pre-06/docs/M7_IMPLEMENTATION.md)
- [M7_REPORT.md](2026-10-pre-06/docs/M7_REPORT.md)
- [M7_INTEGRATION.md](2026-10-pre-06/docs/M7_INTEGRATION.md)
- [M7_USAGE.md](2026-10-pre-06/docs/M7_USAGE.md)
- [M7_UI_AUDIT.md](2026-10-pre-06/docs/M7_UI_AUDIT.md)
- [M7_UI_FIDELITY_AUDIT.md](2026-10-pre-06/docs/M7_UI_FIDELITY_AUDIT.md)
- [design-qa.md](2026-10-pre-06/design-qa.md)
