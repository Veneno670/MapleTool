# 项目目录整理 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 按用户已确认的范围，清理临时目录、归档失效工具、整理文档状态。

**Architecture:** 在用户当前项目中执行文件整理；现行模块、启动入口和运行数据保持原位置。历史文档迁移时同步相对链接与索引，保留历史正文及验收边界。

**Tech Stack:** PowerShell 文件操作、Python 静态校验、Git diff。

**Spec:** 用户 2026-10-22 确认的三项整理范围；项目 README、docs/README.md、docs/archive/2026-10-m7-preview/M7_SPEC.md。

## Global Constraints

- 本次不改运行逻辑、配置值、模型、地图、路线、虚拟环境和历史录像。
- 删除只限核对过的项目内临时目录；不跟随目录链接，不清理正在使用的 pytest 临时目录。
- 归档工具使用 `.py.txt` 后缀，保留源码内容，避免被误当现行命令或测试收集。
- 旧任务书和报告不视为当前待办；未验收事项不能改写成通过。
- 在当前目录整理是用户指定目标；无需另建工作树或提交其他修改。

## Review Focus

- 归档后现行入口是否仍引用失效工具：静态搜索检查。
- 文档迁移是否新增断链：迁移前后比较 Markdown 本地链接。
- 删除是否越界或涉及链接：PowerShell 校验绝对路径和 ReparsePoint。
- 历史正文是否丢失：仅修改链接及添加状态说明，校验工具字节哈希。
- 是否误改运行代码：比较整理前后的 Git 文件哈希与 diff。

## Tasks

- [x] 1. 清理根目录 pytest/pip/torchinductor 临时目录及源码区 Python 字节码缓存，记录释放量；补充临时目录忽略规则。
- [x] 2. 将 tools/input_test.py、window_debug.py、capture_viewer.py、phase1_metrics.py 归档到 docs/archive/legacy-tools/，建立原路径及失效原因索引。
- [x] 3. 将 M3/M4/M5 阶段文档归档到 docs/archive/2026-10-stages/；将现行 M5_EDGE_MARGIN_PLAN.md 改为 M5_EDGE_MARGIN.md；同步链接、状态和索引。
- [x] 4. 校验归档哈希、链接、Git diff 与运行文件范围，记录结果。

## Execution notes

用户已授权执行上述整理，按此范围直接实施。此任务不新增功能，不编写镜像式测试、不运行会驱动游戏的旧工具。静态校验是本次验证依据，不宣称全量功能测试通过。

2026-10-22 执行结果：

- 清理 29 个目录（根层临时目录 6 个、源码和测试区字节码缓存 23 个），实际删除 31.72 MiB。初次检查与执行之间临时文件已变化，释放量以删除前清单为准。
- 归档 20 个阶段文件（19 篇 Markdown、1 个 JSON）、4 个工具源码；现行端点内缩文档更名，共 25 个迁移。
- 4 个工具源码及验证 JSON 的 SHA-256 与迁移前一致；运行代码、配置、数据及入口文件与整理前哈希一致。
- 本轮扫描范围内 Markdown 本地文件链接无缺失目标，迁移后无新增断链；现行源码无旧工具引用；Git 补丁空白检查通过。
- 操作清单、迁移映射及机器校验结果保存在本机 `.runtime/analysis/structure-20261022/`，不作为运行依赖。
