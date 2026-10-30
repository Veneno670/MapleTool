# M7 主界面接入真实后端：开发说明

> **2026-10-27 目录迁移：** 现用主界面已从根目录 `m7/` 迁入 `src/ui/`，测试从 `tests_m7/` 迁入 `tests/ui/`；旧控制台及 `run_console.cmd` 已移除。下文旧控制台保留约定属于历史阶段。现行入口为根目录 `启动主UI.bat`，调试入口位于 `scripts/launchers/`。已有 `.runtime/m7/` 数据及文件格式标识保持兼容。

设计基线：2026-10-14，`main` 的 `d5628e3`。写给接手的开发 Agent；后续实施状态以页首更新为准。

> **接入实施更新：** 用户已要求继续真实接入，当前 `scripts/launchers/run_mapletool.cmd` 默认运行 `src.ui.host`，使用选定的五页 `WorkspaceWindow`。本轮实现说明和操作范围见 [M7_LIVE.md](../../guides/M7_LIVE.md)。角色配置、模板和本地 WZ 职业技能目录按用户追加要求独立存储。以下未接入描述为原基线，不代表当前代码；V1–V10 实机验收仍未执行。

> **UI 定稿与当前入口（2026-10-20 文档同步）：** 先读 [M7_UI_APPROVED.md](../../specs/M7_UI_APPROVED.md)。五页导航、总览手动连接与同帧识别叠加、嵌入路线编辑器、可编辑且重启生效的正式配置、分段性能统计及北京时间测谎记录工具，覆盖本文旧的七页结构、配置只读、独立 M6 页和另开编辑器描述。当前默认入口已经是 `src.ui.host`，真实模式保存正式配置；独立预览保留自己的模拟后端和输出边界。下文原“现状”、实施步骤及验收表保留接入前的基线含义，不表示这些步骤仍全部待做。当前功能入口和规范关系见[文档索引](../../README.md)。

## 0. 目标与范围

**目标：** V1 的最小闭环只用一个程序：M7 主窗口。管理员启动 M7 主窗口后，它在**同一个进程**里运行真实的 `ConsoleCore`，主窗口显示的就是真实状态、画面和事件。用户在主窗口勾选允许控制，选路线（全图巡逻，或高清编辑器保存的单/多平台路线），点开始、停止或急停，真实控制游戏。M6 测谎检测、暂停和自动恢复照常工作。

**做完的判断标准：** 用户不再需要同时打开 `scripts/launchers/run_console.cmd` 和 `scripts/launchers/run_m7_patrol_editor.cmd`，双击一个入口就能完成 L1–L6 同样的操作。

**不在本次范围：**
- 新的巡逻、战斗或测谎算法。`src/combat`、`src/anticheat`、`src/topology`、`src/perception` 的算法不改，只允许加本文列出的公开接口。
- 主界面视觉重做。**用户可能会自己改主界面 UI**，见第 9 节：接入代码和界面布局要分开，布局变了接入层不用跟着改。
- 导航实验、动作实验、重连等 `capabilities()` 里标为 `unavailable` 的功能，继续显示「未接入」。

## 1. 必须先读

| 文件 | 内容 |
|---|---|
| [历史接入清单](../2026-10-pre-06/docs/M7_INTEGRATION.md) | 原定的 10 步接入清单，仅供追溯；当前接入说明见 [M7_LIVE](../../guides/M7_LIVE.md) |
| `docs/specs/M7_CORE_ADAPTER.md` | `CoreBackend` 适配器已经做了什么、还缺什么 |
| `docs/specs/M6_INTERFACE.md` | M6 测谎的状态、事件、暂停与自动恢复（包括 2026-10-14 新增的瞬时误触发暂停） |
| `docs/specs/INTERFACES.md` | 主程序公开接口 |
| `docs/reports/M5_FIXED_PATROL_REPORT.md` 最后几节 | L1–L6 实机过程，以及编辑器 → 桥接 → 控制台这条现有路径 |
| `docs/specs/M5_EDGE_MARGIN.md` | 防击落端点内缩（路线状态里会带 `edge_guard`） |
| `src/ui/contracts.py` | M7 的 `Backend` 协议、`UiSnapshot`、`FrameView`、`UiEvent` |

## 2. 接入前的现状（历史基线）

### 2.1 两个进程（今天用户实际的用法）

```
scripts/launchers/run_console.cmd  ──►  src.app.main
                       ├─ ConsoleCore(cfg).start()      真实捕获/定位/感知/输入/战斗/M6
                       ├─ BridgeServer(127.0.0.1:47815)   写 .runtime/bridge.json（url+token）
                       └─ src.ui.MainWindow              旧的简易控制台窗口

scripts/launchers/run_m7_patrol_editor.cmd ──► src.ui.app --patrol-editor ──► RenderEditor
                       保存：data/maps/<map>/patrol_routes/<名称>.json
                       启动：src/ui/bridge_client.start_patrol() → POST /combat/start（启动前先把游戏切到前台）
```

### 2.2 M7 主窗口（`src.ui.app` 不带 `--patrol-editor`）

- `M7Window(backend, paths, ...)`。`backend` 为 `None` 时用 `DemoBackend`（纯模拟），`--replay` 时用 `ReplayBackend`（只读回放）。**目前没有任何入口会创建真实后端。**
- 界面组件：
  - `SnapshotPoller`：后台线程每 500ms 调一次 `backend.snapshot()` 和 `drain_events(100)`。
  - `SessionController`：3 秒倒计时 → `start_combat(strategy, request_id, route)` → 超时取消。
  - 七个页面：总览、感知画面、地图路线、配置、诊断、M6 测谎、工具记录。
- 模拟专用的控件：左侧「演示场景」下拉框（`set_scenario`）、M6 页的「模拟测谎」按钮（`simulate_m6`）、诊断页的 M6 模拟按钮。按钮文字是「开始模拟」「急停模拟」「允许模拟控制」，窗口标题和角标是「独立预览 · 模拟数据 · 未连接游戏」。
- 「03 地图路线 → 高清离线路线」页的「用此路线启动巡逻」走 `bridge_client`（第 2.1 节的桥接）；主窗口底部「开始」按钮在高清页时被禁用，显示「高清巡逻 · 未接入」。

### 2.3 `CoreBackend`（`src/ui/core_adapter.py`，已写好但没人用）

| 方法 | 状态 |
|---|---|
| `snapshot()` | 可用。读取 `status()`、`combat_status()`、`perception_status()` 和同一帧的 `perception.latest`，深复制并校验，带 1 秒超时，同一时刻只有一个读取线程 |
| `drain_events()` | 可用。通过 `add_sink` 收事件，有界队列，满了丢最旧的并计数 |
| `set_allowed` / `stop_combat` / `emergency_stop` | 可用，但需要 `commands_enabled=True` |
| `cancel_auto_resume` | 核心没有公开这个方法，所以报「未接入」 |
| `start_combat` | **故意没接**：核心旧的 `start_combat` 没有请求编号，不能撤销 |
| `list_patrol_routes` / `save_patrol_route` | **没接** |
| `close()` | 只解除订阅，不关闭核心（核心归宿主所有） |

`readiness()` 返回 `ui_ready=False`，并列出 4 条阻塞项。本次任务就是把它们解决掉。

### 2.4 隔离约束（测试在守）

- `tests/ui/test_isolation.py::test_import_does_not_load_production`：`import src.ui.app` 不能加载任何 `src.*` 模块。**真实宿主必须做成另一个入口或延迟导入**，不要在 `src/ui/app.py` 顶层导入 `src`。
- `test_entry_rejects_live`：`src.ui.app --live` 必须报参数错误。可以保留，新入口用别的名字（见第 4 节）；如果要改这个测试，先和用户确认。
- `src/ui/render/routes.py` 等编辑器模块已经按需导入 `src.combat.patrol.route` / `src.topology`（只读规划）。这是允许的例外，不要扩大到导入 `src.core`。

## 3. 选定的架构：M7 主窗口作为宿主进程

```
scripts/launchers/run_mapletool.cmd（新） ──► 管理员 ──► python -m src.ui.host
    src/ui/host.py（新）
      ├─ cfg = src.common.config.load_config()
      ├─ setup_logging(runtime_dir(cfg))
      ├─ core = ConsoleCore(cfg); core.start()
      ├─ bridge = BridgeServer(core, ...)；bridge.start()   ← 保留：Claude 调试和 scripts/bridge.py 仍要用
      ├─ backend = CoreBackend(core, commands_enabled=True)
      ├─ window = M7Window(backend, paths, live=True, data_root=data/maps)
      └─ 退出：window.close() → backend.close() → bridge.stop() → core.shutdown()
```

为什么选这个，而不是让 M7 通过桥接远程控制 `scripts/launchers/run_console.cmd`：
- 只需要启动一个程序，符合 V1 的目标。
- `CoreBackend` 本来就是按「宿主把已经创建好的核心对象传进来」设计的，画面帧直接用内存里的同一帧，不用走 HTTP 传 PNG。
- 桥接继续在同一个进程里运行，所以 `scripts/bridge.py` 和 Claude 的实机调试方式都不变。

**回退路径：** `scripts/launchers/run_console.cmd` 和 `src/ui/main_window.py` **保留不删**，第 8 节的实机回归通过之前，它们仍是主要入口。两个入口不能同时运行：都会打开同一个游戏窗口的捕获和按键输入，桥接端口也一样。见第 5.6 节的单实例检查。

## 4. 开发步骤

按顺序做，每一步都要有测试，并且保证 `pytest tests tests/ui` 全部通过之后才进入下一步。

### 步骤 1：核心加可撤销启动（`src/core.py`、`src/combat/loop.py`）

M7 的启动流程是：3 秒倒计时 → 准备路线（可能要几百毫秒） → 开跑，期间用户随时可以取消。现在核心的 `start_combat` 是同步调用，没有编号，取消不了。

在 `ConsoleCore` 上新增：

```python
def start_combat_request(self, request_id: int, *, strategy=None, route=None) -> dict
def cancel_start(self, request_id: int) -> None
def cancel_auto_resume(self) -> dict    # {"cancelled": bool, "pending_was": bool}
```

要求：
- `request_id` 单调递增，由调用方生成，即 `SessionController._generation`。核心记住 `_cancelled_through`（已取消到的最大编号）。
- `start_combat_request` 在**进入路线准备前**和**准备完成、开始派发动作前**，都要检查 `request_id <= _cancelled_through`。如果已取消，就不发任何按键，直接返回 `{"running": False, "stop_reason": "start_cancelled"}`。`CombatLoop.start_session` 已有 `_start_generation` 机制（`loop.py` 里「路线准备期间会话已停止或重新启动」那段），复用它，不要另做一套。
- 停止、急停、失焦都要让还没完成的启动作废。现有的 `stop_session` 会把 `_start_generation` 加一，确认这条路径能覆盖到。
- `cancel_auto_resume()` 用的就是现有的 `_cancel_lie_detector_resume()`，加上返回值。测谎待恢复时用户手动启动，M7 会先调这个（`SessionController.request_start` 已经这样写了）。
- 测谎恢复需要的状态：`status()["anticheat"]` 里加 `resume`：`{"pending": bool, "in_s": float|None, "strategy": str|None, "route": str|None}`，取 `_resume_pending` 和 `_resume_at - now`。M7 的倒计时横幅和 `interface_mapping.validate_anticheat` 已经按这个字段格式写好。
- 旧的 `start_combat(approved, strategy, route)` 保留，桥接还在用。

测试：在 `tests/combat/patrol/test_patrol_route_loop.py` 或新文件里，用 `TestCore` 覆盖这四种情况：
1. 取消发生在准备前，不派发动作。
2. 取消发生在准备完成后，不派发动作，按键为空。
3. 迟到的旧编号不会覆盖新会话。
4. 停止、急停让启动作废。

### 步骤 2：`CoreBackend` 补全（`src/ui/core_adapter.py`）

- `start_combat(strategy, request_id, route=None)`：调用 `core.start_combat_request`。`route` 是路线名（字符串），`None` 表示全图巡逻。核心抛出的 `RouteError`、`RuntimeError`、`ExecutorBusy` 原样转成异常消息，`SessionController` 会显示出来。**启动前先把游戏窗口切到前台**：在同一进程里可以复用 `src/ui/bridge_client.focus_game` 的做法（`SetForegroundWindow` 加等待 `status().window.foreground`），把它抽成不依赖 HTTP 的函数。点按钮时前台一定是 M7 窗口，不切的话核心的前台检查必定拒绝（F219，L3 首次启动就是这样失败的）。
- `cancel_start(request_id)`：调用 `core.cancel_start`。
- `cancel_auto_resume()`：调用 `core.cancel_auto_resume`。
- `list_patrol_routes()`：返回 `core.patrol_routes()["routes"]`。条目里已有 `valid`、`executable`、`loop_seconds`、`legs`、`edge_guard`、`warnings`、`error`。
- `save_patrol_route(route)`：**不实现**。保存只走高清编辑器 `RenderEditor` → `PatrolStore(paths, data_root)` 这一条路径，它已经写入正式目录，并用 `check_name` 校验。主窗口只负责列出、选择、启动。`capabilities()["patrol_routes"] = "available"`。
- `capabilities()` / `readiness()`：上面这些接好后，`start_combat`、`cancel_start`、`cancel_auto_resume`、`resume_status` 改为 `available`，`ui_ready=True`，`blockers` 清空。
- 更新 `tests/ui/test_core_adapter.py`（现有用例断言「启动不可用」，要改成断言「转发到新接口」），加上「已取消的编号不转发」「前台切换失败时仍然发请求，由核心给出拒绝原因」。

### 步骤 3：宿主入口（新 `src/ui/host.py`、`scripts/launchers/run_mapletool.cmd`）

- `src/ui/host.py`：按第 3 节的顺序创建对象，`main()` 里管理员检查复用 `src.ui.launcher.admin/elevate`。**只在这个文件里导入 `src.*`**，`src/ui/app.py` 不变，隔离测试继续成立。
- 单实例检查：启动时如果 `.runtime/bridge.json` 存在，而且其中的 url 能连通（`GET /status` 带 token，返回 200），就提示「控制台已在运行（scripts/launchers/run_console.cmd 或另一个 M7），请先关闭」并退出。不要抢占捕获和输入。
- `scripts/launchers/run_mapletool.cmd`：照抄 `scripts/launchers/run_console.cmd` 的提权写法，改成运行 `python -m src.ui.host`。
- 关闭顺序：先 `controller.close()`（取消待启动并急停），再 `backend.close()`、`bridge.stop()`、`core.shutdown()`。`M7Window.closeEvent` 里已经调用了 `backend.close()`，**不要让窗口去关闭核心**，核心由 `host.main` 在 `finally` 里关闭。

### 步骤 4：主窗口区分真实模式和模拟模式（`src/ui/window.py` 等）

给 `M7Window` 加一个 `live: bool` 参数（默认 `False`，现有测试不受影响）。`live=True` 时：

| 位置 | 模拟模式现状 | 真实模式要求 |
|---|---|---|
| 窗口标题 / 角标 | 「独立预览 · 模拟数据 · 未连接游戏」 | 「MapleTool · 已连接游戏」+ 地图 ID；未允许控制时显示「已连接 · 未允许控制」 |
| 左侧「演示场景」下拉框 | 显示 | **隐藏**，不调 `set_scenario` |
| M6 页「模拟测谎」、诊断页 M6 模拟按钮 | 显示 | **隐藏**，不调 `simulate_m6` |
| 「允许模拟控制」 | — | 「允许控制」 |
| 「开始模拟 (3s)」/「急停模拟」 | — | 「开始巡逻 (3s)」/「急停」 |
| `action_label` 各种「模拟…」文案 | — | 去掉「模拟」；`SessionController` 的 `message` 文案按 `live` 切换（加参数，或由窗口传入文案表） |
| 底部「开始」在高清路线页 | 禁用，「高清巡逻 · 未接入」 | **启用**，用当前选中的正式路线启动（见步骤 5） |
| 侧栏说明「操作仅影响模拟会话」 | — | 「操作会真实控制游戏角色」 |

`grep -n "模拟" src/ui/*.py` 能找到全部需要改的文案；`DemoBackend` 自己的事件文案不用改。

注意 `SessionController` 的就绪检查：`allowed`、`window`、`foreground`、`navigation_ready`。真实模式下，点按钮时 `foreground` 一定是 False（前台是 M7 自己），所以：
- 倒计时开始前和倒计时结束时的检查，**不检查 `foreground`**，改为在 `CoreBackend.start_combat` 里切前台（步骤 2）。
- 真实模式的「开始」按钮启用条件同样去掉 `foreground`（`window.py::_controls`），但保留 `allowed`、`window`、`navigation_ready`，并且没有正在执行的动作（`action_running` 为 False）。
- 倒计时期间用户切走窗口没关系，结束时会再切一次前台；切不过来就由核心拒绝，界面显示原因。

### 步骤 5：路线选择与启动统一（地图路线页）

- 「03 地图路线」页的路线列表在真实模式下来自 `backend.list_patrol_routes()`。目前 `RenderLibrary.catalog()` 读的是 M7 预览目录或编辑器 `data_root`，真实模式下要和控制台读同一个目录：`data/maps/<当前 map_id>/patrol_routes/`，`map_id` 取 `snapshot.system["map_id"]`。列表每项显示：名称、模式、平台、每圈秒数、可执行与否（以及失败原因）、`edge_guard` 里有内缩的端点。
- 全图巡逻作为一个固定选项「全图巡逻（自动规划）」，对应 `route=None`，`strategy` 用策略下拉框（默认 `sweep`）。
- 主窗口底部「开始」= `controller.request_start(strategy, route_name)`，**走 3 秒倒计时和可取消启动**。`render_panel` 的「用此路线启动巡逻」在真实模式下也改成调用这个，**不再走 `bridge_client`**（真实模式下 M7 自己就是控制台）。模拟模式保持原样。
- 高清编辑器从主窗口打开（`open_render_editor`）时传入 `data_root=data/maps`，保存后刷新列表。会话运行中禁止编辑，`_can_edit_render` 已有这个逻辑，保留。
- 路线不可执行（`executable=False`）时禁用开始，显示 `error`。

### 步骤 6：状态、画面、事件显示核对

`CoreBackend.snapshot()` 已经把真实数据整理成 `UiSnapshot`。逐页核对下面这些字段在真实数据下能正常显示，缺字段时显示「未知」或「未接入」，不能显示模拟值：

- **总览**：允许控制、窗口、前台、导航就绪、捕获 FPS、HP（未知时保持 null，显示「未知」）、`combat.state`（新增 `paused`，表示测谎确认中，要能显示）、`stop_reason`、`stats`（击杀、施法、每分钟击杀）、`sweep.laps`（2026-10-14 起用户路线按「每个路线点都到过」计圈）、`sweep.patrol_route.off_route_count`、`returning`。
- **感知画面**：同一帧的原图和标注叠加（`FrameView` 已保证）；感知过期时显示历史画面并标明。
- **M6 测谎**：`anticheat.state`、`sessions`、`resume`（步骤 1 新增）、倒计时横幅、「取消本次恢复」按钮（调 `cancel_auto_resume`）。事件 `lie_detector_resume` 带 `transient: true` 时显示「瞬时误触发，原巡逻继续」（`src/ui/main_window.py::_fmt_event` 已有同样写法）。
- **诊断**：事件流、`dropped_events`、`max_tick_ms`、事件文件路径 `combat.event_log`。
- **配置页（用户修订）**：真实模式可编辑合并后的配置并保存覆盖项到 `config/local.yaml`，保留未编辑字段；只在启动时读取，保存不改变当前会话。显示未保存/已保存待重启状态，提示「保存后重启生效」。正式配置存储不能沿用写入预览目录的 `PreviewConfigStore`；新增字段与验收见 `M7_UI_APPROVED.md`。

### 步骤 7：录制、截图、离线回放包

- 截图、录制用的是 `snapshot.frame`，真实模式可以直接用，输出目录仍为 `.runtime/m7/`。文件名和提示里的「模拟」去掉。
- 「导出离线回放包」在真实模式下保留，用于复现问题。注意导出内容包含真实画面。

## 5. 风险与必须守住的行为

1. **按键安全**：任何异常路径（启动失败、采样超时、窗口关闭、核心抛异常）最后都要保证按键全部松开。`ConsoleCore.emergency_stop` 和 `CombatLoop.stop_session` 已经会调用 `release_all`，不要绕开它们直接发按键。
2. **GUI 线程不能阻塞**：所有核心调用都在 `SnapshotPoller` 或 `SessionController` 的后台线程里执行。`stop_combat` 和 `emergency_stop` 目前在 GUI 线程同步调用（`controller.stop()`），核心里这两个调用很快（只设标志、松键），可以保留；如果实测有卡顿，改成后台线程，但界面要立即显示「正在停止」。
3. **事件回调线程**：`add_sink` 的回调在核心线程（战斗线程、AntiCheatLoop 线程）里执行。`CoreBackend._receive` 只入队，不碰 Qt，保持这样。
4. **测谎期间**：测谎状态为 COUNTDOWN 或 ACTIVE 时，M7 不能发起启动（核心本身也会因为测谎暂停或停止会话）。`SessionController` 已经检查 `anticheat.resume.pending`，再加上 `anticheat.active` 时禁用开始。
5. **单实例**：第 4 节步骤 3。
6. **前台**：第 4 节步骤 2 和 4。不要为了通过就绪检查去掉核心里的前台检查，核心的检查是失焦保护的一部分。
7. **路线一致性**：编辑器、路线列表、核心执行都用 `src.combat.patrol.route` 的同一个规划器，并传同一个出生点上下文（`edge_guard`）。不要在 M7 里另算端点或圈时。

## 6. 测试要求

- 自动测试：`pytest tests tests/ui` 全部通过（当前 1222 个）。
- `test_import_does_not_load_production` 继续通过：`src.ui.app` 不导入 `src`，`src.ui.host` 可以导入。
- 新增用例至少覆盖：
  - 步骤 1 的可撤销启动（四种情况）。
  - `CoreBackend` 转发与取消。
  - `M7Window(live=True)` 隐藏模拟控件、文案正确、开始按钮启用条件（不检查前台）。
  - 真实模式路线列表来自 `list_patrol_routes`。
  - 单实例检查。
- 可以用 `tests/combat/test_combat_integration.TestCore` 和 `tests/ui` 里的假核心组装出 `CoreBackend`，做不连游戏的端到端测试：窗口 → 控制器 → 适配器 → 假核心。

## 7. 文档

- 接入阶段原计划要求在清单中标注完成情况和提交号；该清单现已[归档](../2026-10-pre-06/docs/M7_INTEGRATION.md)，供历史追溯，后续当前使用说明维护在 [M7_LIVE](../../guides/M7_LIVE.md)。
- 更新 `docs/specs/M7_CORE_ADAPTER.md`：启动、取消、路线、恢复状态的新映射。
- 新增 `docs/guides/M7_LIVE.md`：用户启动说明，即 `scripts/launchers/run_mapletool.cmd`、和 `scripts/launchers/run_console.cmd` 的关系、单实例提示、回退方法。
- `docs/reports/FINDINGS.md` 按现有格式记录实机发现。

## 8. 实机验收（需要用户配合，代码完成后进行）

前置：关掉 `scripts/launchers/run_console.cmd`。游戏以管理员运行，角色在 103010000。双击 `scripts/launchers/run_mapletool.cmd`，勾选允许控制。

| 编号 | 操作 | 通过标准 |
|---|---|---|
| V1 | 主窗口选「P50固定平台」，点开始 | 倒计时 3 秒，游戏自动切到前台，开始巡逻；圈数正常增加；停止后没有按住的键 |
| V2 | 选「工地平台巡逻」（多平台），跑 3 圈以上 | 和 L3 一致；`laps` 和实际圈数相符 |
| V3 | 倒计时中点「停止 / 取消」 | 不发任何按键，状态回到空闲 |
| V4 | 运行中急停、运行中切走游戏窗口（失焦） | 立即停止，按键全部松开；失焦停止原因是 `external_stop_or_focus_lost` |
| V5 | 运行中手动让角色掉下平台 | 显示离开路线、回到路线，和 L6 一致 |
| V6 | 遇到测谎（或等瞬时误触发） | 瞬时误触发：日志显示「原巡逻继续」，会话不中断；真实测谎：结束后按原路线自动恢复，M6 页显示倒计时，可以取消 |
| V7 | 选全图巡逻，跑 2 分钟 | 正常运行 |
| V8 | 运行中关闭主窗口 | 先急停再退出，进程退出后没有按住的键，`.runtime/bridge.json` 不再能连通 |
| V9 | `scripts/launchers/run_console.cmd` 已在运行时启动 `scripts/launchers/run_mapletool.cmd` | 提示已有控制台在运行，然后退出 |
| V10 | 从主窗口打开高清编辑器，新建路线并保存，回主窗口启动 | 新路线出现在列表里，并能直接启动 |

验收通过后，再和用户商量：`scripts/launchers/run_console.cmd` 是否改为调用新入口，旧窗口是否保留为备用。**这一步不要自己做。**

## 9. 和用户改 UI 的配合

用户可能会自己改主界面布局，所以：
- 接入逻辑（后端、控制器、模式标志、路线来源）放在非界面模块里：`src/ui/host.py`、`src/ui/core_adapter.py`、`src/ui/controller.py`，再加一个新的小模块 `src/ui/live_mode.py`，集中放真实/模拟两套文案、哪些控件要隐藏、开始按钮的启用条件。`window.py` 只负责调用它们。
- 不要大规模重排 `window.py` 的布局代码，只改控件的显示/隐藏、文案和信号连接，方便和用户的 UI 改动合并。
- 如果用户先改完 UI，就以用户的布局为准，把第 4 节步骤 4 的表格逐项对应到新控件上。

## 10. 开发约定（本仓库）

- 只在 `main` 上开发，在 `C:\Users\49703\Documents\Claude\MapleTool` 这个目录里运行（拓扑签名对源文件换行符敏感，换目录可能导致签名不一致，见 F218）。
- 提交信息用英文，正文说明原因；按仓库已有的提交格式加署名行。**push 前先问用户。**
- 改了 `src/` 之后，要请用户重启控制台或宿主才会生效。
- 实机步骤由用户操作，Agent 通过 `scripts/bridge.py` 读取 `status`、`combat-status`、`perception` 和事件文件 `.runtime/combat/*-events.jsonl` 来判断结果；不能只凭离线测试就宣称实机通过。
