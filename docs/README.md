# 文档索引与适用范围

2026-10-30 按用途重新分区。本索引区分使用说明、现行规格、记录报告、执行计划、待开发方案和归档；文档的发布日期不等于实机验收日期。安装与启动见[项目 README](../README.md)。

## 现状要点（2026-10-30）

- **巡逻**：全地图、单平台、指定多平台三种，都由 `strategy=sweep` 执行；单平台始终守站点，带追怪 / 吃花两个开关和不超过 1240px 的工作范围（2026-11-04 原定点、单平台巡逻合并，定时巡逻与两端往返去掉，见 [B13 怪物追击](backlog/MOB_CHASE.md)）。`dynamic`、三锚点与静态巡逻已退役，见[旧巡逻策略归档](archive/2026-10-legacy-strategies/README.md)。
- **人物与小地图识别**：人物识别只保留 `src/player/tracking/`（11-18 删了旧识别器），小地图定位在 `src/minimap/`。旧版识别及切换开关已删除，见[旧版识别归档](archive/2026-10-legacy-recognition/README.md)。[06A](design/06A_人物识别模块开发文档.md) 所述实现已删除，06 总纲与 [06B 统一脱困](design/06B_统一脱困模块开发文档.md) 仍为现行依据。
- **主界面**：五页 `WorkspaceWindow`；旧七页窗口、演示与离线回放已归档，见[旧预览归档](archive/2026-10-m7-preview/README.md)。
- **代码结构**：`src/combat/loop.py` 只保留状态与 tick 调度，其余职责在 `src/combat/control/`。整理过程见[代码结构整理记录](plans/2026-10-29-code-structure-cleanup.md)；双机之后的拆分见 [2026-11-27 整理](plans/2026-11-27-code-structure-cleanup.md)。
- **2026-11-10 整理**：删除旧预览留下、只剩测试在用的界面代码（离线包与离线资源、演示配置存储、旧地图面板与诊断面板、路线库 `RenderLibrary`、路线重命名），`src/ui/offline.py` 改名 `src/ui/validation.py`；删除无调用方的零散函数和 `config/default.yaml` 中不再读取的键（`skill_sweep`、`skill_boundary_active` 两段及 7 个单项）。运行逻辑未改。

## guides/：使用与操作说明

| 文档 | 内容 |
|---|---|
| [使用手册](guides/USER_GUIDE.md) | 地图路线、停止通知与掉线检测、角色模板与技能、配置、诊断、命令行桥接、常见问题 |
| [M7_LIVE](guides/M7_LIVE.md) | 主界面真实接入：入口、启动流程、运行与停止 |
| [高清巡逻编辑器](guides/M7_RENDER_EDITOR.md)、[路线演示](guides/M7_ROUTE_DEMO.md) | 路线编辑、生成、保存与离线演示 |
| [独立实时画面](guides/INDEPENDENT_PREVIEW.md) | 预览刷新与同帧识别标注 |
| [开机前检查](guides/PRESTART_CHECKLIST.md) | 实机测试前逐项确认 |
| [长测日志](guides/LONG_RUN_LOGGING.md) | 运行记录内容、容量预算与汇总命令 |
| [低资源地图导入](guides/MAP_IMPORT_LOW_RESOURCE.md) | 图集格式兼容与导入资源约束 |
| [怪物识别说明](guides/MOB_DETECTION.md) | 怪物动作模板、攻击帧去重、淡入期识别的实测记录 |
| [攻击判定框内缩](guides/ATTACK_INSET.md) | 看不见人物时攻击框缩多少、分档依据与实测数据 |

## specs/：现行规格、接口与需求

| 主题 | 文档 | 适用范围 |
|---|---|---|
| 核心与 UI 接口 | [INTERFACES](specs/INTERFACES.md)、[M7_CORE_ADAPTER](specs/M7_CORE_ADAPTER.md) | 注意页首更新和各节的历史基线说明；不能把早期缺口表当作当前未完成清单 |
| UI 定稿 | [M7_UI_APPROVED](specs/M7_UI_APPROVED.md)、[字体规格](specs/M7_TYPOGRAPHY.md) | 五页工作区的交互与布局依据 |
| 指定路线与定点巡逻 | [固定巡逻规格](specs/M5_FIXED_PATROL_SPEC.md)、[定点巡逻规格](specs/M8_ANCHOR_PATROL_SPEC.md)、[端点内缩](specs/M5_EDGE_MARGIN.md)、[巡逻端点规则](specs/PATROL_BOUNDARIES.md) | 各自的路线与模式要求；巡逻端点规则对所有模式最优先 |
| 人物识别、停止与脱困需求 | [识别需求](specs/PLAYER_RECOGNITION_REQUIREMENTS.md)、[停止分类](specs/STOP_REASONS.md)、[脱困需求](specs/RECOVERY_REQUIREMENTS.md) | 专项设计的需求来源 |
| 攻击 | [攻击节奏](specs/ATTACK_CADENCE.md)、[攻击重叠规则](specs/ATTACK_OVERLAP.md) | 按住/点按模式、施法间隔与命中判定 |
| 测谎接口 | [M6_INTERFACE](specs/M6_INTERFACE.md) | 检测、暂停与恢复接口 |
| 客户端物理常量 | [CLIENT_PHYSICS](specs/CLIENT_PHYSICS.md) | 客户端快照常量、地面/空中模型与延迟补偿；未经实机验收的部分在文中标明 |

## reports/：发现、审计、实测与迁移记录

| 文档 | 内容 |
|---|---|
| [FINDINGS](reports/FINDINGS.md) | 按编号累积的实测发现与结论 |
| [客户端数据审计](reports/CLIENT_DATA_AUDIT.md) | 实测参数逐项对照客户端来源 |
| [固定巡逻报告](reports/M5_FIXED_PATROL_REPORT.md) | 指定平台巡逻的实现与验证记录 |
| [出生身份与清债修订](reports/M5_SPAWN_DEBT_REVISION.md) | 出生点种类与清债算法的修订草案及实装记录；清债调度随 dynamic 退役，`MobMemory` 仍供全地图巡逻的自适应塔楼使用 |
| [并行感知性能](reports/CPU_PARALLEL_PERCEPTION.md) | 2026-10-14 的耗时记录 |
| [UI 目录迁移](reports/UI_DIRECTORY_MIGRATION.md) | `m7/` 迁入 `src/ui/` 的过程与验证 |
| [定点长测逻辑检查](reports/2026-10-27_定点巡逻长测逻辑检查.md) | 2026-10-27 长测的行为与状态检查 |
| [吃花错过分析](reports/2026-11-11_吃花错过分析.md) | 2026-11-11 日志分析：错过集中在队友未按时放花的 5 段；误记吃到与白等两个待改问题，未实施 |

## plans/：带日期的执行计划

计划记录当时的任务、范围与结果；旧分支、旧路径和旧步骤不代表当前待执行任务。最新一份是 [2026-11-27 代码结构整理](plans/2026-11-27-code-structure-cleanup.md)。

## design/：专项设计与早期参考

- [06 总纲](design/06_人物识别与脱困重构_实施总纲.md)、[06B 统一脱困](design/06B_统一脱困模块开发文档.md)、[06 交付说明](design/06_离线交付说明.md)：脱困为现行依据；06A 的人物识别实现已删除，保留为需求与设计依据。
- [设计决策 DECISIONS](design/DECISIONS.md) 覆盖早期 00~05 中对应条目；00~05 只用于理解设计思路，实施前需核对当前源码。

## backlog/：待开发方案

见[待开发方案汇总](backlog/README.md)。状态为“未实施”的内容不属于当前功能承诺。

## archive/：已退役功能与历史阶段

见[历史文档索引](archive/README.md)。归档中的源码以 `.txt` 后缀保存，不参与导入或测试；也可从 Git 历史恢复。

## 如何处理新旧规范

- 先确定修改涉及的领域和运行模式，再读对应专项规范及其后续修订。不能把某次开发任务的白名单推广为永久限制，也不能仅凭较新的日期覆盖其他领域的规范。
- 统一脱困按 06 总纲规定的优先级：需求是设计依据，总纲与 06B 冲突时以总纲为准。
- 规格描述目标行为，报告和测试记录描述特定时点的验证情况。发现尚未解释的冲突时记录具体条目与代码差异，不将旧报告的通过结论直接当作当前验收结果。

## 新文档与状态维护

- 使用说明放 `guides/`，现行规格放 `specs/`，一次性检查、实测与迁移记录放 `reports/`，执行计划按日期放 `plans/`，未实施的方案放 `backlog/` 并登记状态。
- 功能退役或方案被替代时，将文档与相关源码移入 `archive/<时期或主题>/`，建立清单，并同步引用它的链接。
- 同一文档经历“方案 → 实现 → 实测”时，页首说明最终适用范围，历史章节保留当时日期。
