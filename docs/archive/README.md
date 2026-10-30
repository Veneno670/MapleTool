# 历史文档归档

这里保存已经被新实现替代的阶段方案、审核和界面验收记录，不作为当前功能说明。
当前人物识别与脱困依据见 [06 重构总纲](../design/06_人物识别与脱困重构_实施总纲.md)，使用说明见 [项目 README](../../README.md)。

2026-10-20 整理。旧 UI 对照截图已移出当前检出，原件保存在本机项目外的目录归档，也可从 Git 历史恢复。
本机归档位置和校验清单见 `.runtime/analysis/cleanup-20261020/` 的清理记录。

## 恢复范围

- 本机保留归档位于 `E:\MapleTool-archives\20261020-160649`：`source-quarantine/` 保存移出的历史数据和旧 UI 对照图，`document-originals/` 保存旧文档原件，`archive_manifest.json` 记录校验信息。原件按归档中的项目相对路径查找，恢复前先确认不会覆盖更新的文件。
- 用户已删除可丢弃的 `discardable/`；其中的临时配置、缓存、运行 QA 输出和未完成压缩文件不再属于可恢复资料。本文档中的历史 `.runtime` 路径只是来源记录，不表示当前仍存在对应文件。
- 曾被 Git 跟踪的文档或图片可以从相应历史提交提取；从未入库且已删除、又没有其他备份的运行截图不能从 Git 恢复。重新截图只能形成新的验证证据。
- 当前程序不读取 E 盘归档；使用和规范入口见[文档索引](../README.md)。

## 文档索引

2026-10-30 文档分区：现行文档按用途移入 `docs/guides/`、`specs/`、`reports/`、`plans/`，`M7_SPEC`、`M7_LIVE_INTEGRATION_SPEC` 移入旧预览归档，地图边缘风险预案移入旧版识别归档；过程见[代码结构整理记录](../plans/2026-10-29-code-structure-cleanup.md)。

2026-10-29 补充整理：

- [旧巡逻策略](2026-10-legacy-strategies/README.md)：dynamic、三锚点与静态巡逻的源码、测试和删除清单；只保留 sweep 执行的四种巡逻。
- [旧版人物与小地图识别](2026-10-legacy-recognition/README.md)：删除清单、归档的评估/A7 实验脚本与标定数据、新版已知差异。
- [旧七页预览窗口与离线回放](2026-10-m7-preview/README.md)：`M7Window`、演示/回放/离线验收入口和截图验收脚本，以 `.py.txt` 保存。

2026-10-22 补充整理：

- [M3/M4/M5 阶段计划及验证记录](2026-10-stages/README.md)：20 个文件从文档根层归档，包含 19 篇 Markdown 和 1 个验证 JSON。保留阶段结论及未验收项。
- [早期失效诊断工具](legacy-tools/README.md)：4 个源码文件从 `tools/` 归档，以 `.py.txt` 保存原文和原路径，避免误执行或被测试自动收集。

以下为此前归档：

- [02A_定点模式人物识别实施记录.md](2026-10-pre-06/docs/design/02A_定点模式人物识别实施记录.md)（原位置：`docs/design/02A_定点模式人物识别实施记录.md`）
- [02A_定点模式人物识别重构开发方案.md](2026-10-pre-06/docs/design/02A_定点模式人物识别重构开发方案.md)（原位置：`docs/design/02A_定点模式人物识别重构开发方案.md`）
- [02A_定点模式实机标定计划.md](2026-10-pre-06/docs/design/02A_定点模式实机标定计划.md)（原位置：`docs/design/02A_定点模式实机标定计划.md`）
- [2026-10-18_定点识别实现复审.md](2026-10-pre-06/docs/reviews/2026-10-18_定点识别实现复审.md)（原位置：`docs/reviews/2026-10-18_定点识别实现复审.md`）
- [2026-10-18_定点识别实现审核.md](2026-10-pre-06/docs/reviews/2026-10-18_定点识别实现审核.md)（原位置：`docs/reviews/2026-10-18_定点识别实现审核.md`）
- [2026-10-18_定点识别第三轮审核.md](2026-10-pre-06/docs/reviews/2026-10-18_定点识别第三轮审核.md)（原位置：`docs/reviews/2026-10-18_定点识别第三轮审核.md`）
- [PLAYER_RECOGNITION_CODE_MAP.md](2026-10-pre-06/docs/PLAYER_RECOGNITION_CODE_MAP.md)（原位置：`docs/PLAYER_RECOGNITION_CODE_MAP.md`）
- [PLAYER_JOINT_IDENTITY.md](2026-10-pre-06/docs/PLAYER_JOINT_IDENTITY.md)（原位置：`docs/PLAYER_JOINT_IDENTITY.md`）
- [PERCEPTION_CONTINUITY.md](2026-10-pre-06/docs/PERCEPTION_CONTINUITY.md)（原位置：`docs/PERCEPTION_CONTINUITY.md`）
- [M7_PLAN.md](2026-10-pre-06/docs/M7_PLAN.md)（原位置：`docs/M7_PLAN.md`）
- [M7_IMPLEMENTATION.md](2026-10-pre-06/docs/M7_IMPLEMENTATION.md)（原位置：`docs/M7_IMPLEMENTATION.md`）
- [M7_REPORT.md](2026-10-pre-06/docs/M7_REPORT.md)（原位置：`docs/M7_REPORT.md`）
- [M7_INTEGRATION.md](2026-10-pre-06/docs/M7_INTEGRATION.md)（原位置：`docs/M7_INTEGRATION.md`）
- [M7_USAGE.md](2026-10-pre-06/docs/M7_USAGE.md)（原位置：`docs/M7_USAGE.md`）
- [M7_UI_AUDIT.md](2026-10-pre-06/docs/M7_UI_AUDIT.md)（原位置：`docs/M7_UI_AUDIT.md`）
- [M7_UI_FIDELITY_AUDIT.md](2026-10-pre-06/docs/M7_UI_FIDELITY_AUDIT.md)（原位置：`docs/M7_UI_FIDELITY_AUDIT.md`）
- [design-qa.md](2026-10-pre-06/design-qa.md)（原位置：`design-qa.md`）
