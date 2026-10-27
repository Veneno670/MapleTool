# 主界面目录迁移

2026-10-27 已完成代码迁移和离线回归，尚未进行迁移后的真实游戏巡逻验收。

## 目录及入口

- 原根目录 `m7/` 已迁入 `src/ui/`，包括界面、角色配置、路线编辑、核心适配器、图标、演示配置与离线回放工具。
- 原根目录 `tests_m7/` 已迁入 `tests/ui/`。默认 `pytest` 会递归发现这些测试。
- 日常入口仍为根目录 `启动主UI.bat`，调用 `scripts/launchers/启动主UI.vbs`，运行 `src.ui.host`。
- `scripts/launchers/run_mapletool.cmd` 提供同一界面的控制台调试入口。`python -m src.app` 也统一启动正式界面。
- 预览、路线编辑、回放和离线检查脚本仍在 `scripts/launchers/`，模块路径已改为 `src.ui.*`。

## 旧组件检查

原 `src/ui/main_window.py` 包含旧窗口、事件信号中继及旧日志格式函数。检索确认现用主界面没有导入它；引用者只有旧 `src/app.py` 和一条测谎事件显示测试。

现用 `src.ui.event_mapping.normalize_event` 已覆盖瞬时误触发的日志语义，相关测试改为验证该实现。旧窗口源码及专用 `run_console.cmd` 已删除，无需保留重复组件。旧包的缓存和空初始化文件收至 `.runtime/migration-ui/old-package-cache/`，不再作为代码导入。

## 兼容及路径

Python 导入、动态模块字符串、提权重新启动模块、仓库根目录计算、角色截图脚本、技能提取工具、源码哈希范围及当前文档已同步。图标、演示 YAML 和资源样例随包迁移。

`.runtime/m7/`、离线包 schema/producer 标识及现有角色配置、地图、路线路径保持不变，避免已有数据失联。历史归档保留当时的模块名；当前文档页首说明迁移后的目录与旧入口退役状态。

## 验证

- 核对原目录 158 个已跟踪文件：新位置全部存在；旧根目录 `m7/`、`tests_m7/` 不再存在。
- 扫描 `src/`、`tests/`、`scripts/`、`tools/`：Python 语法有效，无旧包导入。
- 使用假 Python 入口从项目外工作目录验证 5 个 CMD 的根目录、模块和参数，不启动真实 UI 或游戏控制；VBS 模块指向 `src.ui.host`。
- `python -m src.app --help`、`python -m src.ui.app --help` 均正常退出。
- 默认测试收集：1801 项，无收集错误。
- 全部 UI 测试及受影响的测谎、配置、定点、职业技能、日志测试：432 通过、2 跳过。详细结果位于本机 `.runtime/migration-ui/regression.xml`。
- 预览与适配器隔离测试允许 `src.ui` 自身，但仍禁止其导入其他生产核心模块。
