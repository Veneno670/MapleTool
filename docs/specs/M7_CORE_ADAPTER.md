# M7 真实核心接口适配准备层

> 2026-11-10 代码整理：`CoreBackend.readiness()` 没有调用方，已删除；接入状态只看 `capabilities()`。离线包（`src/ui/offline.py` 的 `save_case`/`load_case`）已删除，其中的快照与拓扑校验移到 `src/ui/validation.py`。

> **2026-10-14 接入更新：** `src.ui.host` 已创建真实核心并注入五页 `WorkspaceWindow`。`CoreBackend.start_combat` 调用公开 `start_combat_request`，前台切换前后检查取消；`cancel_start` 转发到与停止共享的会话锁/代次。路线列表读取当前核心地图，保存仍只走嵌入编辑器。取消恢复和 `anticheat.resume` 已提供。可用能力齐全时 `readiness.ui_ready=true`；它表示接口就绪，不能代替实机验收。可选 `capture_logs=true` 接收实际 Python 运行日志并在关闭时解除订阅。原始图、定位和工作区色彩标注仍绑定同一帧。详见 [M7_LIVE.md](../guides/M7_LIVE.md)。下文保留旧版本准备层历史。

2026-10-13。接口基线：`m6` 分支提交 `5af89170c1a02ba885b1597319c2866787b917ae` 的 `docs/specs/INTERFACES.md`，并核对该提交的 `src/core.py`、感知与拓扑公开结构。

本轮交付 `src/ui/core_adapter.py` 中的 `CoreBackend`：由未来宿主显式传入已存在的核心对象。适配器不导入生产模块、不构造或启动 ConsoleCore、不读取桥接令牌、不更改现有启动入口。当前 CLI 继续只提供模拟与离线功能。

## 已准备的映射

| M7 契约 | 核心公开接口 | 当前行为 |
|---|---|---|
| `snapshot()` | `status()`、`combat_status()`、`perception_status()` | 深复制并校验状态，派生窗口、前台、导航就绪、捕获 FPS 字段 |
| `FrameView` | 一次读取 `perception.latest`，使用 `observation.packet`、`brief(now)`、`overlay(now)` | 原图、标注、定位同帧，避免与较新的 `status().pose` 混用 |
| `topology` | `motion.graph` 的平台线段、绳梯、边 | 复制为 M7 纯数据；无图或地图错误时导航不就绪 |
| `drain_events(limit)` | `add_sink(callback)` | 线程安全有界队列，保留原始 `ts`，使用接收墙钟时间显示；溢出丢弃最旧事件并计数 |
| `set_allowed()` | `set_allowed()` | 默认拒绝写入，仅宿主显式启用命令时可转发 |
| `stop_combat()` | `stop_combat()` | 同上，复制返回结果 |
| `emergency_stop()` | `emergency_stop(reason)` | 同上，不自行模拟已停止状态 |
| `cancel_auto_resume()` | 可选公开同名方法 | 核心提供时报告能力；缺失时明确返回未接入异常，不调用私有取消方法 |
| `close()` | 适配器自身生命周期 | 清空事件，取消快照发布，回调转为空操作；借用核心由宿主负责 shutdown |

过期或感知错误时清除怪物与技能范围，原图作为历史画面；标注生成异常时退回同帧原图并提供 `overlay_error`。无感知快照时可读取原始捕获帧，但感知仍标记过期、导航不就绪。M6 坐标元组转换为 JSON 契约的列表。HP 未知继续保持 null。

## 启动和路线的明确缺口

`capabilities()` 与 `readiness()` 提供接入状态。本版 `ui_ready=false`，**不得只替换 M7Window 的 Backend 就宣称真实接入完成**。

- 旧核心 `start_combat(approved=True, strategy=...)` 缺少原子请求编号和可撤销准备。适配器无论是否启用命令，都不调用该旧启动方法；`start_combat` 与 `cancel_start` 能力报告未就绪。`cancel_start` 只记录 M7 本地已取消的请求编号，因为本版本不会派发任何启动请求。
- 正式路线列表、草稿转换、签名重校验及正式保存未对接。M7 草稿不能直接写入 `data/maps/.../patrol_routes` 或用于真实启动。
- M6 恢复倒计时仅展示核心公开的 `anticheat.resume` 数据，不推算核心私有计时器。提供有效 `pending` 字段后才报告恢复状态能力；缺失仍是未知。自动恢复仍由 M6 执行。
- 导航、动作实验、重连与运行时测谎开关保持未接入。

默认 `commands_enabled=False`。未来宿主可显式构造 `CoreBackend(existing_core, commands_enabled=True)`，但这只允许已映射的公开命令，不解除真实启动缺口。当前 `src.ui.app`、管理员启动脚本和模拟 UI 都未引用此适配器。

## 采样与宿主约束

采样默认最多等待 1 秒，最多一个未结束的核心读取线程。超时或取消后，迟到结果不发布；旧调用仍未退出时拒绝启动新的采样，避免线程堆积。读取线程为 daemon，适配器关闭不会等待被阻塞的借用核心。

Python 无法中断挂死的核心调用；超时只限制 M7 等待，不代表核心已经停止。后续实机必须验证核心的关闭、截图和公开命令本身有界。公开停止、急停、允许控制和取消恢复目前直接映射，不承诺这些调用的执行时限。

该基线只有 `add_sink`，无 `remove_sink`。使用弱引用回调，关闭后不再入队，也不阻止适配器回收；核心的回调列表仍留一个空回调，未来应使用公开取消订阅接口，避免同一核心反复创建适配器。

## 后续接入顺序

1. 获取 M5/M6 最终接口与脱敏实测样本，重新核对能力与字段。
2. 由核心提供带原子取消的启动公开接口；确认停止/急停/关闭后迟到启动不会发键。
3. 增加正式路线转换、校验、保存接口，验证地图及物理签名与草稿隔离。
4. 建立独立真实宿主；管理员启动、核心创建/关闭、真实配置、资源及存储由宿主管理。
5. M7 UI 按能力禁用缺失功能，移除模拟专属操作并使用真实文案；配置写入与热重载限制明确展示。
6. 先做真实只读状态检查，再做停止/急停与启用控制，最后安排启动、失焦、测谎恢复及路线执行实测。

## 离线验证

`tests/ui/test_core_adapter.py` 使用合成公共接口替身，不构造真实核心或设备。覆盖状态复制、同帧绑定、定位来源、过期降级、无画面、地图错误、错误字段拒绝、事件溢出、采样超时/取消、迟到丢弃、读取恢复、只读默认、公开命令映射、旧启动拒绝、M6 可选能力及导入隔离。真实硬件和游戏调用未验证。

完整 M7 回归 **163 passed in 70.94s**；适配层专项 **12 passed**。compileall 与 git diff --check 通过。没有修改 `src/`、正式配置、其他分支或主程序入口。
