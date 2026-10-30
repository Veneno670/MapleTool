# M7 独立控制台 Implementation Plan

> 历史归档（2026-10-20）：本文记录旧阶段实现，不作为当前代码规范或验收结论。当前说明见[现行依据](../../../../README.md)。原位置：`docs/M7_PLAN.md`。

> 本计划的独立实施已完成。逐项执行与修正见 M7_IMPLEMENTATION.md；界面按用户选择的 Product Design 方案1实现。

**Goal:** 交付可单独启动和验收的 M7 控制台，覆盖已确认设计中的界面流程，暂不接入运行中的 M5/M6。

**Architecture:** 在根目录新增 `m7/`，界面只依赖本包定义的 Backend 数据和操作契约。当前只实现 DemoBackend，以模拟快照、离线画面和模拟事件展示完整交互；真实后端适配与原入口切换不在本轮执行。

**Tech Stack:** Python >=3.12；复用现有 PySide6、OpenCV、NumPy、PyYAML、pytest，不安装或升级依赖。

**Spec:** [M7_SPEC.md](../../2026-10-m7-preview/M7_SPEC.md)，尤其是 §0 最新隔离要求。

## Global Constraints

- M7 新代码全部放在根目录 `m7/`，独立测试放在 `tests_m7/`。
- 不修改 `run_console.cmd`、`src/app.py`、`src/ui/` 或任何现有主程序源码，也不修改共享依赖、pytest 配置和正式配置。
- 演示配置、截图、录制、日志只写 `.runtime/m7/`；测试只写 pytest 临时目录；不读写 `.runtime/bridge.json`，不清理其他运行目录。
- 当前阶段只定义可替换的数据/操作接口并实现 DemoBackend；真实 ConsoleCore/桥接适配器和 M6 接线均延期。
- 不切换共享分支，不 reset/stash，不启动或重启真实管理员宿主，不操控游戏来验证界面。
- 实施由本会话按顺序完成；不派发 M5/M6 工作，不要求其他 Agent 停工。
- 每步先写行为测试并确认失败，再实现、通过专项检查；仅记录本任务文件，不使用 `git add .` 或提交其他 Agent 已暂存的内容。
- 不启动长时间性能压测；全量 M5/M6 回归不属于独立预览的验收。

## Review Focus

1. 点停止/急停或关闭窗口时仍在倒计时或准备：任何迟到启动都必须无效（步骤3、8）。
2. 配置保存期间外部改文件、磁盘写失败：原文件和未知字段必须保留（步骤6）。
3. 数据缺失、过期、跨帧：不展示伪造零值、旧定位或错位识别框（步骤2、4、5）。
4. 后台采样慢或事件突发：UI不阻塞，任务和队列有界，关闭能回收（步骤2、7、8）。
5. 预览误连生产或路径越界：拒绝 live 参数，不导入生产核心，写入只在 M7 目录（步骤1、6、7、8）。

## 顺序与阶段成果

| 顺序 | 交付 | 用户可检查的结果 | 前置 |
|---|---|---|---|
| 1 | 独立入口、窗口框架与隔离测试 | 双击新入口看到明确的模拟预览，旧入口不变 | 无 |
| 2 | 后端契约、模拟场景和异步快照 | 无窗口、空闲、运行、失焦、感知过期等状态可切换 | 1 |
| 3 | 开始/停止/急停操作流程 | 3秒倒计时、取消、失败提示和退出回收可演示 | 2 |
| 4 | 感知画面与叠加 | 原图/标注切换，空帧和过期画面有明确提示 | 2、3 |
| 5 | 地图与路线 | 主补环、人物位置、下一目标及跳点可见 | 2、4 |
| 6 | 独立配置编辑 | 只保存M7演示配置，显示待重启生效和冲突提示 | 2、3 |
| 7 | 统计、事件、截图与录制 | 可导出演示证据，M6模拟事件可展示 | 4、5、6 |
| 8 | 综合验收和文档 | 独立版、截图、测试报告、未来接入清单 | 1–7 |

**当前停止线：完成步骤8后仍保持独立。没有步骤9自动接入。**

## 步骤1：独立程序与目录边界

**Files:** 新建 `run_m7_preview.cmd`、`m7/__init__.py`、`m7/app.py`、`m7/paths.py`、`m7/window.py`、`tests_m7/conftest.py`、`tests_m7/test_isolation.py`。

**Interfaces:**
- `PreviewPaths(root: Path)`：暴露 `config_dir`、`shots_dir`、`recordings_dir`、`logs_dir`；`checked(path: Path) -> Path` 拒绝解析后越过 root 的路径。
- `main(argv: list[str] | None = None) -> int`：仅接受 `--demo`；测试通过PreviewPaths对象指定临时根目录；无 live、bridge 或自动发现主宿主选项。
- `M7Window(backend, paths: PreviewPaths)`：五页壳体（总览、画面、地图路线、配置、诊断），所有页面保留模拟标识。

- [x] 写 `test_isolation.py`：启动解析拒绝 `--live`；导入入口不加载 `src.core`、`src.app`、Win32输入或捕获模块；`../`、绝对外部路径及目录链接逃逸被拒绝。
- [x] 运行 `.venv\Scripts\python.exe -m pytest tests_m7/test_isolation.py -q`，确认因新接口尚未实现失败。
- [x] 实现入口和路径辅助；启动脚本使用当前目录的 `.venv\Scripts\python.exe -m m7.app --demo`，不执行 RunAs、不调用旧脚本。缺少依赖时报可操作错误，不自动安装。
- [x] 在独立 conftest 创建 session QApplication、设置 `QT_QPA_PLATFORM=offscreen`；本测试目录不引入 `tests/conftest.py`。
- [x] 专项通过，记录修改清单；人工预览时仅打开新入口，不触碰正在运行的 M5。

## 步骤2：可替换的数据契约与模拟后端

**Files:** 新建 `m7/contracts.py`、`m7/demo.py`、`m7/polling.py`、`tests_m7/test_backend.py`；修改 `m7/window.py`。

**Interfaces:**
- `FrameView(frame_id: int, timestamp: float, image: ndarray, overlay: ndarray | None)`：原图与标注必须同帧，发布后不修改像素。
- `UiSnapshot(timestamp: float, system: dict, combat: dict, perception: dict, topology: dict, frame: FrameView | None)`：复制容器后发布；缺失项保留缺失，不默认填0。
- `UiEvent(timestamp: float, kind: str, payload: dict)`。
- `Backend` Protocol：`snapshot() -> UiSnapshot`、`set_allowed(value: bool) -> None`、`start_combat(strategy: str, request_id: int) -> dict`、`cancel_start(request_id: int) -> None`、`stop_combat() -> dict`、`emergency_stop(reason: str) -> None`、`drain_events(limit: int) -> list[UiEvent]`、`close() -> None`。
- `DemoBackend(scenario: str = 'idle')` 实现契约，支持 `set_scenario(name: str) -> None`；cancel_start使尚未完成的同代启动无效。
- `SnapshotPoller(backend)`：2Hz，至多1个在途请求；使用信号发布结果，关闭后丢弃迟到结果。

- [x] 写测试：场景为 `no_window/idle/running/focus_lost/stale/error`；快照消费不能修改后端状态；启动不发送输入；慢采样不叠加任务；未知统计保持None/缺失。
- [x] 运行 `.venv\Scripts\python.exe -m pytest tests_m7/test_backend.py -q`，确认失败。
- [x] 实现模拟状态和采样线程；system包含admin/allowed/window/foreground/navigation_ready等UI准入字段，均明确为模拟。
- [x] combat演示数据采用现有字段名称：running/action_running/state/stop_reason/stats/strategy/sweep/events；topology为纯数据的平台线段和绳梯列表，不导入生产建图器。
- [x] 专项通过并检查界面场景切换；测试清理全部自建线程。

## 步骤3：操作流程与生命周期

**Files:** 新建 `m7/controller.py`、`tests_m7/test_controls.py`；修改 `m7/window.py`、`m7/app.py`。

**Interfaces:** `SessionController(backend, clock)` 提供 `request_start(strategy: str)`、`cancel_pending()`、`stop()`、`emergency_stop()`、`close()`；状态为 idle/countdown/preparing/running/stopping/closed，倒计时使用单调时钟。

- [x] 写测试：未允许控制不启动；倒计时3秒前无调用；到期模拟失焦则取消；双击只派发一次；倒计时及准备中stop/close均取消；取消后的慢启动返回不能变为running；急停取消允许控制。
- [x] 运行 `.venv\Scripts\python.exe -m pytest tests_m7/test_controls.py -q`，确认失败。
- [x] 实现控制器和常驻操作条；使用Qt计时，不用sleep阻塞UI；每次启动有请求代次，通过Backend取消契约阻止迟到副作用，不能仅忽略显示结果。
- [x] 界面文案明确“模拟开始/停止”；运行中及动作未回收时禁用策略切换，停止后保留停止原因；未来真实接入的切回游戏提示在说明中保留。
- [x] 专项通过，覆盖关闭时后台仍准备的场景；假时钟推进测试避免实际等待3秒。

## 步骤4：同帧预览与识别展示

**Files:** 新建 `m7/preview.py`、`tests_m7/test_preview.py`；修改 `m7/demo.py`、`m7/window.py`。

**Interfaces:** `PreviewPanel.set_frame(frame: FrameView | None, stale: bool) -> None`、`set_overlay(enabled: bool) -> None`；模拟后端生成带人物、怪物及攻击框的同帧演示画面。

- [x] 写测试：原图不被叠加修改；frame_id不匹配时拒绝组合；无帧/过期提示可见；1366×768图按比例显示；隐藏页面不重复转换图像。
- [x] 运行 `.venv\Scripts\python.exe -m pytest tests_m7/test_preview.py -q`，确认失败。
- [x] 实现原图/标注切换、画面时间戳和过期提示，预览刷新上限10Hz；图像来自模拟后端或明确选择的离线素材，不启动屏幕捕获。
- [x] 专项通过，保存总览和感知页offscreen截图至 `.runtime/m7/qa/`，人工检查中文与缩放。

## 步骤5：地图和路线页

**Files:** 新建 `m7/map_panel.py`、`m7/route_view.py`、`tests_m7/test_map.py`；修改 `m7/window.py`、`m7/demo.py`。

**Interfaces:** `route_view(combat: dict) -> dict` 统一各策略的展示结构；`MapPanel.set_snapshot(snapshot: UiSnapshot) -> None` 只接收纯数据。

- [x] 写测试：负世界坐标、斜坡和绳梯正确映射；空拓扑不崩溃；失效定位取消当前位置标记；sweep主补环下标不混用；越界/缺失下标显示未知；没有路线不能发起战斗。
- [x] 运行 `.venv\Scripts\python.exe -m pytest tests_m7/test_map.py -q`，确认失败。
- [x] 实现适应窗口/缩放及平台、绳梯、人物、主补路线、下一点、跳点图例；使用 sweep.points/tower/phase/index/tower_index/laps/tower_runs 等字段。
- [x] dynamic/three_anchor只显示各自数据提供的信息；缺少访问明细时不根据总到点数编造“已完成路线”。连线说明为访问顺序。
- [x] 专项通过；保存空地图、主环和补环截图，并验证缩放后标记仍落在对应平台。

## 步骤6：独立配置编辑与保存

**Files:** 新建 `m7/config_store.py`、`m7/settings_panel.py`、`m7/demo_config.yaml`、`tests_m7/test_config.py`；修改 `m7/window.py`。

**Interfaces:** `ConfigSnapshot(values: dict, revision: str)`；`PreviewConfigStore(paths)` 提供 `load() -> ConfigSnapshot`、`save(changes: dict, expected_revision: str) -> ConfigSnapshot`；异常为 `ConfigValidationError`、`ConfigConflictError`。

- [x] 写测试：只允许bot.map_id/combat.skill/input.keys和限定sweep频率字段；非法枚举/非有限数值/不存在技能键被拒绝；保留未知M6字段；外部修改冲突；写入失败保留原文；正式config/local.yaml不被访问。
- [x] 运行 `.venv\Scripts\python.exe -m pytest tests_m7/test_config.py -q`，确认失败。
- [x] 用包内demo_config初始化 `.runtime/m7/config/local.yaml`；地图/技能来自演示资源目录，明确标识为演示，不复制或保存M5当前配置。
- [x] 提供 `sweep.tower_trigger` 枚举laps/adaptive，`tower_every_laps`整数0–100；其余算法门限只读。键名校验在M7本地白名单完成，不导入输入驱动；技能资源引用必须存在于演示清单。
- [x] 实现摘要冲突检查、同目录临时写入和原子替换、原文备份；写入前复核摘要；失败清理自己创建的临时文件。
- [x] 保存后显示“已保存，重启M7预览后生效”；展示启动时配置与磁盘配置差异，不热改Backend。
- [x] 专项通过，检查路径边界与并发限制提示；不声称无协作锁时具备绝对跨进程事务隔离。

## 步骤7：诊断、M6模拟事件与只读录制

**Files:** 新建 `m7/diagnostics.py`、`m7/recording.py`、`tests_m7/test_diagnostics.py`、`tests_m7/test_recording.py`；修改 `m7/window.py`、`m7/demo.py`。

**Interfaces:** `EventBuffer(capacity: int = 2000)` 提供 `append(event: UiEvent)`、`drain(limit: int) -> list[UiEvent]`、`dropped_count`；`PreviewRecorder(paths)` 提供 `start(duration_s: float = 10, fps: int = 5)`、`offer(frame: FrameView)`、`stop()`、`close()`。

- [x] 写诊断测试：未知统计显示“暂无”；估算击杀标签不丢失；事件容量2000且保留丢弃计数；M6未接入不显示正常；模拟idle事件不触发自动恢复。
- [x] 写录制测试：默认10秒/5Hz、最大30秒；超范围参数拒绝；重复帧不保存；排队上限2帧；单次64MiB与M7录制目录512MiB上限；写入失败/无帧/关闭时有结束原因和清单；不访问任何生产动作接口。
- [x] 运行 `.venv\Scripts\python.exe -m pytest tests_m7/test_diagnostics.py tests_m7/test_recording.py -q`，确认失败。
- [x] 实现有界批量日志与统计展示；M6 countdown/active/idle/掉线事件均标“模拟事件”，缺失重连能力显示未接入，不添加真实登录按钮。
- [x] 实现模拟帧截图、后台JPEG录制与manifest；帧编号文件使用可核对时间戳，清单写明demo=true。路径仅在M7内，预算不足停止并提示，不清理M5目录或活动录制。
- [x] 专项通过；录制关闭后才清理本模块产生的旧录制，无法释放空间则报告，不删除未知文件。

## 步骤8：独立版综合验收与交付

**Files:** 新建 `tests_m7/test_app.py`、`tests_m7/test_contracts.py`、`docs/M7_USAGE.md`、`docs/M7_REPORT.md`、`docs/M7_INTEGRATION.md`；更新本计划勾选项。

- [x] 写整体验收测试：启动→允许控制→模拟倒计时→运行→停止→保存配置→重开；另一条覆盖采样慢/事件洪水/录制时关闭，窗口退出后无线程遗留和迟到启动。
- [x] 合同回放测试使用版本化的脱敏离线字段样本；缺失新字段可降级，字段类型变化明确报错，不为了通过测试修改生产接口。
- [x] 运行 `.venv\Scripts\python.exe -m pytest tests_m7 -q`，全部通过；运行 `.venv\Scripts\python.exe -m compileall -q m7`。
- [x] 生成1280×800及1600×1000两种窗口截图；覆盖五页、长中文、错误提示、空数据、模拟M6事件；检查滚动和急停可见性。
- [x] 检查M7包无生产core/bridge/capture/input导入、无网络连接和Win32调用；新入口不提权；所有输出可追溯到M7路径。
- [x] 对照本任务实际编辑清单确认现有主程序未被本任务修改；其他Agent的工作区变化如实记录，不能用整个工作区无变化作为判据。
- [x] 使用说明给出新入口、模拟场景、配置保存路径、截图录制位置与退出方法；报告区分离线通过、未接入、未实机验证。
- [x] 交付未来接入清单：ConsoleCore适配、启动取消语义、M6公开事件、正式配置保存根目录、录制存储协调、原入口切换与实机回归；全部标为延期，不执行。

## 未来接入的必要条件（本轮不执行）

只有用户另行要求接入时才处理：冻结M5/M6公开接口版本、实现真实Backend并验证取消启动的副作用、接入正式数据和配置、安排用户重启宿主、验证失焦/急停/退出、最后决定是否替换原入口。
单纯更换Backend对象并不足以证明真实控制安全；独立版的模拟准入、取消和性能结果不能当作实机证据。

## 交付状态记录

- [x] 用户确认 M7 详细设计。
- [x] 用户要求暂不接入主要程序；已同步到规格和计划。
- [x] 完成详细流程、文件边界、接口、检查点及接入停止线的自审。
- [x] 步骤1–8实施及独立验收。
- [ ] 真实后端集成：明确延期，非本轮交付要求。

## 后续离线流程（本轮完成）

依据用户“先完成离线代码、跳过 M5/M6 接口”的要求，补齐以下流程；真实集成仍按上述停止线延期。

- [x] 版本化离线包导入、校验和单快照导出，图像路径及容量限制。
- [x] 只读历史回放：播放、暂停、定位、倍速，历史配置与事件展示。
- [x] 地图及技能资源清单导入，独立配置目录与协作写锁。
- [x] 延迟、启动拒绝、采样超时及取消演练；M6 模拟状态阻止启动。
- [x] 一键离线验收和回放入口，生成 13 个快照、43 条事件的流程样本。
- [x] M7 全部 79 项测试及 100%、125%、150% 离屏界面检查。
- [x] 修复长事件列表布局循环和高 DPI 图标裁切，补齐使用说明与接入边界。

详见 [M7_OFFLINE.md](../../2026-10-m7-preview/M7_OFFLINE.md)。这些验证不代替真实宿主、输入驱动或 M5/M6 联调。
