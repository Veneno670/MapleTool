# 文档索引与适用范围

本目录按用途分为六个现行分区，另设 `images/`（接线图等静态图示）与 `archive/`（已退役功能、已完成历史阶段文档与早期参考设计）。安装、双机接线与日常启动见[项目 README](../README.md)。

> 文档发布日期不等于实机验收日期；具体行为与默认参数以当前源码和 `config/default.yaml` 为准。

## 当前架构要点（2026-12-07）

- **纯双机架构**：PC2 仅跑游戏（1366×768 窗口化），画面经采集卡（`capture.backend: card`）送至 PC1，键鼠统一经 ESP32-S3 双接口硬件 HID 固件（`input.backend: esp32`，固件 4）发回 PC2。旧本机窗口捕获（`src/window/`）与 Win32 SendInput 路径已移除。
- **巡逻与战斗**：界面开放**单平台**（守站点 + 追怪 / 吃花 + ≤1240px 工作范围）与**多平台闭环**（双台支持追怪补刀与跨台吃花）。旧 `dynamic`、三锚点、静态巡逻及无路线全地图扫荡规划（`sweep/plan.py`、`combat/memory.py`）均已移除。
- **识别与定位**：人物识别唯一实现为 `src/player/tracking/`（名字 → 勋章 → 外貌，含镜头世界坐标 `localization.visual` 与头部样本朝向观察）；小地图黄点与红/橙点在 `src/minimap/`。怪物识别默认在有权重地图走 YOLO（`data/models/mobs/`），无权重自动回退模板匹配，并配合血条空血早放键（`release_on_empty_bar`）；旧淡入期独立识别（`spawn_fade.py`）已移除。
- **拟人化与防特征**：覆盖硬件层（固件 4 双独立接口与自适应 DDA）、按键层（偏右对数正态 `input/humanize.py`、松键错峰、瞬移与施法间隔约束）、战斗层（`combat/human_rhythm.py` 节律漂移与波次对齐微停顿）与测谎鼠标层（`anticheat/clean_follow.py` + `human_habit` 真人手玩习惯、`anticheat/idle_mouse.py` 键盘互斥）。
- **主界面与代码结构**：五页 Apple macOS 深色工作区（`src/ui/workspace/`），路线编辑器内置于「地图路线」页（独立编辑器入口已移除）；本机 HTTP 桥接默认关闭（`bridge.enabled: false`）。

## guides/：使用与操作说明

| 文档 | 内容 |
|---|---|
| [使用手册](guides/USER_GUIDE.md) | 地图导入与路线编辑、停止通知与掉线检测、角色模板与技能、配置合并、诊断与性能档位、命令行桥接、常见问题 |
| [长测日志与复盘](guides/LONG_RUN_LOGGING.md) | 运行记录结构、磁盘容量预算、`review_run.py` 与 `summarize_run.py` 复盘命令 |
| [怪物识别说明](guides/MOB_DETECTION.md) | YOLO 默认识别与权重切换、模板匹配回退与动作集、实测对比记录 |
| [攻击判定框内缩](guides/ATTACK_INSET.md) | 看不见人物时攻击框分档内缩规则与实测依据 |

## specs/：现行规格、接口与需求

| 主题 | 文档 | 适用范围 |
|---|---|---|
| 人物识别 | [人物识别重写开发说明](specs/PLAYER_RECOGNITION_REWRITE.md)、[识别需求](specs/PLAYER_RECOGNITION_REQUIREMENTS.md) | 现行 `src/player/tracking/` 的核心依据 |
| 统一脱困与停止 | [脱困需求](specs/RECOVERY_REQUIREMENTS.md)、[停止分类](specs/STOP_REASONS.md) | 与 `design/06B` 配套的异常分类与恢复边界 |
| 巡逻与边界 | [巡逻端点规则](specs/PATROL_BOUNDARIES.md)、[指定平台巡逻规格](specs/M5_FIXED_PATROL_SPEC.md)、[防击落端点内缩](specs/M5_EDGE_MARGIN.md) | 巡逻端点规则对所有模式最优先；单平台守站点/追怪/吃花细则见 [B13](backlog/MOB_CHASE.md) |
| 攻击与物理 | [攻击节奏](specs/ATTACK_CADENCE.md)、[攻击重叠规则](specs/ATTACK_OVERLAP.md)、[客户端物理常量](specs/CLIENT_PHYSICS.md) | 持续按住/点按模式、命中判定与 `Physics.wzjson` 运动模型 |
| 核心与测谎接口 | [核心接口](specs/INTERFACES.md)、[测谎模块接口](specs/M6_INTERFACE.md) | 核心状态、事件与测谎暂停/恢复/录像/提示音契约（忽略早期历史缺口表） |

## design/：现行专项设计与算法参考

| 文档 | 内容与适用范围 |
|---|---|
| [06 重构实施总纲](design/06_人物识别与脱困重构_实施总纲.md) | 统一脱困的最高架构约束（其中 06A 人物识别实现已由 `specs/PLAYER_RECOGNITION_REWRITE.md` 取代） |
| [06B 统一脱困模块开发文档](design/06B_统一脱困模块开发文档.md) | `src/recovery/` 现行线索、恢复阶梯、核验与预算设计 |
| [小地图显示不全时的世界坐标换算](design/小地图显示不全情况的世界坐标转换伪代码.md) | 卷轴小地图画布对齐与坐标转换算法参考 |
| [设计决策 DECISIONS](design/DECISIONS.md) | 对早期 00~05 设计的确认修订记录 |

## reports/：实测发现、验证标准与当前审核清单

| 文档 | 内容 |
|---|---|
| [FINDINGS](reports/FINDINGS.md) | 按 F 编号累积的客户端与实机实测发现（配置注释大量引用） |
| [客户端数据审计](reports/CLIENT_DATA_AUDIT.md) | 实测参数逐项对照客户端资源来源 |
| [实测验证标准](reports/2026-11-25_实测验证标准.md) | `scripts/diagnostics/review_run.py` 对照的实测通过红线 |
| [硬件层审核报告](reports/2026-12-03_硬件层审核报告.md) | 双机 + ESP32 固件 4 + GC553 硬件与底层时序审核清单（H1~H12，阶段 1~2 已落地，阶段 3~4 待实施） |
| [长测日志拟人化缺陷分析与修改清单](reports/2026-12-03_长测日志拟人化缺陷分析与修改清单.md) | 长测行为与时序拟人化审计（P0~P2 已落代码，含待实机核验总清单） |
| [瞬移与施法间隔审查](reports/2026-12-04_瞬移与施法间隔审查.md) | 施法↔瞬移双向间隔统计分析与统一约束方案 |

## plans/：近期重构记录

- [2026-11-27 代码结构整理](plans/2026-11-27-code-structure-cleanup.md)：双机落地后的大文件拆分、重复逻辑合并与旧测谎重启模式清理。更早的 2026-10 计划已归档至 `archive/2026-10-plans/`。

## backlog/：待开发方案与状态跟踪

见[待开发方案汇总](backlog/README.md)。除已明确标注“已实现”的条目（如 B13 单平台追怪吃花、B15 瞬移间隔）外，其余均为待评审或已暂停思路，不代表当前已实现功能。

## archive/：历史文档与已退役资料

见[历史文档归档索引](archive/README.md)，包含早期设计 00~05 与 06A、已退役巡逻策略与旧人物识别、M7 旧预览与视觉定稿、历史阶段交付说明、旧版实测清单及前期开源调研。

## 文档维护约定

- 使用说明放 `guides/`，现行规格放 `specs/`，专项架构放 `design/`，持续生效的审核/验证清单放 `reports/`，正在进行或最近一次重构记录放 `plans/`，未实施思路放 `backlog/` 并登记状态。
- 功能退役、阶段交付完成或清单被新版本替代时，及时移入 `archive/` 并在归档索引中登记，保持现行目录精简。
