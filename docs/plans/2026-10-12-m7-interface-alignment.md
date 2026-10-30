# M7 接口对齐与离线开发计划

> 历史计划（2026-10-20 标注）：保留 2026-10-12 的任务、分支与隔离范围，复选框不代表当前待办。后续真实接入与现行依据见[文档索引](../README.md)；归档前的交付文档位置已在下文更新为历史链接。

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 M7 独立控制台中覆盖全项目接口所需的界面与离线交互，优先完成测谎后自动恢复展示，不连接真实游戏。

**Architecture:** 延续 PySide6 + Backend + 2Hz 有界采样。增加纯数据映射和能力声明；DemoBackend 演练行为，ReplayBackend 只展示历史。恢复调度归后端，UI 只显示与提交明确命令，不形成第二个自动启动调度器。

**Tech Stack:** Python、PySide6、pytest；复用现有 NumPy/OpenCV/YAML，不增加依赖。

**Spec:** `git show 5af8917:docs/INTERFACES.md`、`git show 5af8917:docs/M6_INTERFACE.md`，以及本分支 `docs/archive/2026-10-m7-preview/M7_SPEC.md`。已确认读取时 `m6=5af8917`。巡逻格式参考 `m5-combat:docs/specs/M5_FIXED_PATROL_SPEC.md`，最终接口尚未冻结。

## Global Constraints

- 工作区：`C:/Users/49703/.codex/worktrees/m7-console/MapleTool`；分支 `codex/m7-console`。
- 仅修改 `m7/`、`tests_m7/`、M7 文档及独立启动入口；输出仅 `.runtime/m7/`。
- 不合并 m6 的生产代码，不修改 src/、正式 config/、生产地图数据、run_console.cmd，不启动桥接、捕获、输入或游戏工具。UI 启动按用户最新要求请求管理员权限；测试与校验不提权。
- “本文只描述接口，不授权 M7 修改主程序。”（INTERFACES.md）
- 已实现 / 开发中 / 未开始是生产接口的状态；离线功能始终另标“模拟”或“历史回放”，不冒充真实接入。
- 自动恢复已是用户确认需求。不得保留“不自动恢复”的产品规则；不得把 F7 中断鼠标描述为取消恢复或全局急停。
- 当前 79 项测试是旧离线版本基线；以下全部为待开发项，不因本文修正规格而宣称已实现。

## Review Focus

- 缺失 resume 字段或旧包：显示未知，不编造 2 秒倒计时（任务 1、2）。
- 取消后迟到状态、重复事件及新一轮测谎：不复活旧恢复，也不把本次取消变成永久关闭（任务 2、3）。
- action_running=true、采样过期或回放跳转：不允许启动，不延续旧倒计时（任务 1、3）。
- 地图签名变化、单向边和闭环末段：不把画出的线当作可达性证明（任务 4）。
- M6 标注缺少同帧依据、墙钟与单调时间混用：不叠到错误画面，不错误去重事件（任务 1、5）。

## 开发顺序与阶段交付

1 → 2 → 3：契约、恢复模拟、M6 界面，先交付自动恢复完整离线闭环。
4 → 5 → 6：巡逻编辑、系统与画面、配置和诊断，补齐接口总表。
7：全流程离线验收。真实 Backend、线上实测另开阶段。

## Task 1：接口映射与能力声明

**Files:** 新建 `m7/interface_mapping.py`、`tests_m7/test_interface_mapping.py`；修改 `m7/contracts.py`、`m7/demo.py`、`m7/replay.py`、`m7/offline.py`。

**Interfaces:**
- `normalize_snapshot(status: dict, combat: dict, perception: dict, topology: dict, *, timestamp: float, frame: FrameView | None = None) -> UiSnapshot`，纯字典输入，不导入 ConsoleCore。
- `Backend.capabilities() -> dict[str, str]`，值为 `simulated/available/development/unavailable/read_only`；键包含 `resume_status/cancel_auto_resume/patrol_routes/navigation/actions/experiment/reconnect/runtime_anticheat_settings`。available 保留给以后真实适配。
- `Backend.start_combat(strategy: str, request_id: int, route: str | None = None) -> dict`；`cancel_auto_resume() -> dict`；`list_patrol_routes() -> list[dict]`；`save_patrol_route(route: dict) -> dict`。未就绪方法明确抛出 `NotImplementedError("未接入")`，只读后端拒绝写命令。
- 恢复显示仅消费 `system.anticheat.resume={pending,strategy,in_s}`；缺失字段保留未知。重试、取消结果等 M7 本地显示信息单独存储，不宣称是现有 M6 公共字段。

- [ ] 写映射失败测试：window=null、admin=false、嵌套 foreground/client_size_ok、action_running、hp=null、缺失 anticheat/resume、未知 state、错误类型；断言缺失 in_s 不变成 0 或 2。
- [ ] 运行 `.venv\Scripts\python.exe -m pytest tests_m7/test_interface_mapping.py -q`，确认新增测试失败。
- [ ] 实现映射与能力声明；原始状态保留，UI 派生字段统一生成，所有 Backend 同步签名。导航就绪不能只凭窗口存在推定。
- [ ] 加入版本化脱敏合成接口样本，标明来源 5af8917 与 simulated=true；老版本离线包仍能回放，新字段做类型校验。
- [ ] 运行专项及现有 contracts/offline 测试；提交 `feat(m7): align offline interface contracts`。

## Task 2：M6 自动恢复离线状态机

**Files:** 新建 `m7/resume_simulator.py`、`tests_m7/test_resume_simulator.py`；修改 `m7/demo.py`、`m7/offline_check.py`。

**Interfaces:** `ResumeSimulator(clock)`；`arm(strategy: str | None) -> None`、`on_idle() -> None`、`cancel(reason: str) -> None`、`tick(ready: bool) -> str`、`status() -> dict`。tick 返回 `none/resume/timeout`，由 DemoBackend 执行内存中的模拟恢复；时钟可注入。仅恢复被测谎打断的运行会话。

- [ ] 写测试：运行→COUNTDOWN→ACTIVE→COOLDOWN→IDLE，IDLE 后 2 秒按原策略恢复；空闲时测谎不创建待恢复；支持直接 ACTIVE、预告后直接 IDLE、重复事件。
- [ ] 写测试：未就绪每秒重试、达到 30 秒时限失败一次；开发时只读核对 5af8917 的恢复调度，固定时限起点，与 M6 一致，不擅自解释成第二套语义。
- [ ] 写测试：本次取消、停止、急停、关闭允许控制、手动启动取消待恢复；F7 只中断鼠标模拟；下一轮独立；取消不会关闭长期 auto_resume 设置。
- [ ] 运行 `.venv\Scripts\python.exe -m pytest tests_m7/test_resume_simulator.py -q`，确认失败。
- [ ] 实现可控时钟状态机和 DemoBackend 联动；输出 lie_detector、lie_detector_resume 事件以及公开格式模拟状态；不调用系统输入。
- [ ] 运行专项测试；提交 `feat(m7): simulate anticheat auto resume lifecycle`。

## Task 3：M6 页面、总览提示和本次取消

**Files:** 新建 `m7/anticheat_panel.py`、`tests_m7/test_anticheat_panel.py`；修改 `m7/window.py`、`m7/overview.py`、`m7/controller.py`、`m7/diagnostics.py`。

**Interfaces:** `AnticheatPanel.set_snapshot(snapshot: UiSnapshot, capabilities: dict) -> None`、`cancel_resume_requested` 信号；窗口路由至 Backend.cancel_auto_resume()，以返回与后续快照确认结果。

- [ ] 写控件测试：四种状态、轮数、鼠标 active/interrupted/moves/F7、检测错误；待恢复文案精确为“测谎结束，X 秒后恢复战斗”，显示原策略。
- [ ] 写测试：缺字段显示“恢复状态未接入”；in_s=0 但仍 pending 显示“等待恢复条件”，不能提前显示成功；失败事件显示原因；combat.running 才证实已恢复。
- [ ] 写测试：“本次不要自动恢复”在模拟能力下可用、待接口下禁用并说明、回放下只读；点击期间防重复，失败不能显示已取消。
- [ ] 写测试：M7 UI 倒计时归零不调用 start_combat；action_running=true 显示“正在停止…”；过期样本停止外推；回放 seek 后旧提示清空。
- [ ] 运行 `.venv\Scripts\python.exe -m pytest tests_m7/test_anticheat_panel.py -q`，确认失败。
- [ ] 按现有 Product Design 方案 1 增加 M6 页及总览提示；快照剩余秒数可在有效采样期内平滑显示，过期显示未知。断线重连保留不可操作的“未接入”区块。
- [ ] 运行专项及 controller/window 相关回归；截图检查长文案、滚动、急停可见性；提交 `feat(m7): show auto resume status and cancellation`。

## Task 4：巡逻模式与路线编辑离线流程

**Files:** 新建 `m7/patrol_store.py`、`m7/patrol_editor.py`、`tests_m7/test_patrol_editor.py`；修改 `m7/map_panel.py`、`m7/demo.py`、`m7/controller.py`。

**Interfaces:** `PatrolStore(paths).list(map_id: str) -> list[dict]`、`save(route: dict) -> dict`；消费任务 1 的路线接口。文件字段沿用 map_id/name/patrol_mode/platforms/topology_signature，保存在 `.runtime/m7/patrol_routes/`，不写 data/maps。

- [ ] 写测试：full 无 route；single 恰好 1 平台；multi 至少 2 个不同平台并闭环；顺序调整与移除、非法 x_range、路径穿越文件名均受校验。
- [ ] 写测试：地图缩放/平移后点选坐标准确；支持 scene/world_bounds 与 Render 报告 scale=1 两种只读素材，缺图退回拓扑；签名或地图变化使旧预览失效。
- [ ] 写测试：有向测试图 A→B 可达而 B→A 不可达必须阻止闭环模拟启动；未提供路径成本时显示“未验证/暂无耗时”，不伪造秒数。
- [ ] 运行 `.venv\Scripts\python.exe -m pytest tests_m7/test_patrol_editor.py -q`，确认失败。
- [ ] 实现模式选择、地图点选、已选列表排序、错误警告、保存与“用此路线启动”；仅 sweep 接受 route，运行中锁定编辑。模拟图可展示可达性，正式规划算法不在 M7 重写。
- [ ] 展示 patrol_route 的 returning/off_route_count/remapped 及偏离/重返事件；开发中能力明确标识。未来复用巡逻算法需先确认其冻结接口和无生产副作用，本轮不导入 src/。
- [ ] 运行专项与 map/offline 回归；提交 `feat(m7): add offline patrol route editing`。

## Task 5：系统、HP、画面与事件补齐

**Files:** 新建 `m7/event_mapping.py`、`tests_m7/test_interface_display.py`；修改 `m7/overview.py`、`m7/preview.py`、`m7/diagnostics.py`、`m7/interface_mapping.py`。

**Interfaces:** `normalize_event(event: dict, received_at: float) -> UiEvent`；保留原始 ts 墙钟字符串，不将其当 Unix/单调时间；战斗滚动事件单独维护会话级有界去重。

- [ ] 写测试：admin=false 红色提示、客户区尺寸不符、失焦、无窗口、HP unknown/低血量急停、所有 §6.4 停止原因及未知原因回退；hp 无最大值时不编造百分比。
- [ ] 写测试：sink 与 combat.events 两路事件，重复轮询不重复刷屏、不同会话同文案保留、容量 2000；估算击杀标签保持。
- [ ] 写测试：stale 感知隐藏技能框及怪物；M6 框和目标只有同帧证据时叠加，单独 status() 没有帧号时仅数值展示，不假设与最新帧同步。
- [ ] 运行 `.venv\Scripts\python.exe -m pytest tests_m7/test_interface_display.py -q`，确认失败。
- [ ] 实现状态展示、停止原因映射、两路日志、M6 同帧模拟标注；位置标注约 16px 定位误差，动作线程未退出持续提示。
- [ ] 运行专项与 preview/diagnostics 回归；提交 `feat(m7): complete interface status presentation`。

## Task 6：设置、工具与高级诊断入口

**Files:** 新建 `m7/tools_panel.py`、`tests_m7/test_tools_panel.py`；修改 `m7/settings_panel.py`、`m7/config_store.py`、`m7/window.py`、`m7/diagnostics.py`。

**Interfaces:** `tool_catalog() -> list[dict]` 提供文档中的工具用途、命令与状态；本轮不启动生产工具。高级命令仅显示离线参数预览与能力状态，不产生真实动作。

- [ ] 写测试：设置页包含地图、按键、技能、战斗、扫荡、角色、测谎、路线、存储分组；原白名单可编辑，其余值只读并标来源；未知值不填成默认事实。
- [ ] 写测试：auto_solve/auto_resume 运行时能力缺失时禁用切换；显示当前启动配置；F7 不标成急停热键；保存始终提示重启，绝不写生产配置。
- [ ] 写测试：导航调试、动作/实验高级区默认折叠；缺接口不能报告成功；地图导入/Render/拓扑/巡逻编辑工具仅展示入口说明和不可执行状态；重连不提供可点击按钮。
- [ ] 写测试：用户显式选取的离线日志可查看/导出至 M7，大小和路径受限；不自动打开事件载荷中的任意路径、不删除生产历史。
- [ ] 运行 `.venv\Scripts\python.exe -m pytest tests_m7/test_tools_panel.py -q`，确认失败。
- [ ] 实现分组与入口，增加会话列表、最近日志导出、存储来源提示，区分 M7 占用与未知生产占用。当前授权未扩大配置编辑白名单，新增分组先只读。
- [ ] 运行专项与 config/diagnostics 回归；提交 `feat(m7): expose offline settings and diagnostic tools`。

## Task 7：全链路验收与交付

**Files（历史计划）:** 当时涉及 `m7/offline_check.py`、`m7/offline_qa.py`、`tests_m7/test_offline.py`、`docs/M7_OFFLINE.md` 及现已归档的 [M7_REPORT](../archive/2026-10-pre-06/docs/M7_REPORT.md)、[M7_INTEGRATION](../archive/2026-10-pre-06/docs/M7_INTEGRATION.md)、[design-qa](../archive/2026-10-pre-06/design-qa.md)。

- [ ] 新增场景：运行→测谎→恢复倒计时→原策略继续；本次取消→保持停止→下一轮可恢复；未就绪→重试→超时；急停→无迟到恢复。
- [ ] 新增场景：固定/多平台路线保存→模拟启动→掉落返回展示；旧包和缺失接口样本；只读回放任意定位不产生控制调用。
- [ ] 运行 `.venv\Scripts\python.exe -m pytest tests_m7 -q` 和 `-m compileall -q m7`；所有用例通过，记录实际数量，不沿用 79 项数字。
- [ ] 运行 `-m m7.offline_check`；运行 `-m m7.offline_qa --scale 1`、`--scale 1.25`、`--scale 1.5`，逐张查看截图，更新 Product Design 验收记录。
- [ ] 检查仅 M7 文件变化、无生产导入/网络/输入；UAC 仅用于 UI 入口、线程退出无迟到动作；本轮不跑线上测试。
- [ ] 文档列出实现/模拟/缺口三类交付，提交并推送 M7 分支；用户本轮要求不改其他分支，因此本轮不推 main。远端若推进先检查差异，不强推，不将 m6 代码夹带合入。

## 真实接入前交接清单（本轮不实现）

1. M6 提供公共 resume.pending/strategy/in_s、cancel_auto_resume() 及取消确认语义；若需要恢复轮次编号和重试原因，应另约字段，M7 不访问 _resume_*。
2. M5 提供 request_id/取消令牌及动作退出语义；UI 本地超时不等于核心规划已取消。
3. 巡逻最终路线 CRUD、校验结果、拓扑签名、耗时与掉落返回状态冻结后再替换离线提供者。
4. 真实 M6 标注需要同帧绑定；status()/latest 独立采样不能证明同步。
5. 正式配置写入、工具启动、存储清理、ConsoleCore 生命周期及 run_console.cmd 切换均需后续接入阶段处理。

## 自审结果

INTERFACES §2–3 → 任务1/5；§4 → 任务5；§5 → 任务6；§6 → 任务1/5；§7 → 任务4；§8–9 → 任务2/3/6；§10–11 → 任务4/6；§12–13 → 任务5/6；§14 → 真实接入清单。当前不补 M5/M6 缺口，不把模拟成功当作实机验收。


## 本轮实施记录

任务 1–7 的离线 UI 主流程已实现；110 项测试、28 快照/80 事件回放包、三种缩放截图通过。详细结果以 M7_OFFLINE.md 接口对齐版为准。以下边界与原计划细项明确区分：
- 没有改生产算法、未启动生产工具；工具按钮保持占位禁用。未写生产配置，也未提供运行时测谎设置。
- 地图掉落/重返状态使用模拟后端测试入口与验收回放展示，不编写真实掉落返回规划。缺少真实可达性与耗时接口时显示未验证/暂无。
- F7 本轮仅有说明，不安装真实热键；无同帧绑定时 M6 坐标仅数值显示。
- UAC 授权分支通过注入测试验证；本轮没有实际弹 UAC 或启动游戏。截图验证为离屏，不代表真实多显示器测试。
- 独立审查发现路线人物位置不一致、手动启动与恢复竞争、无效 M6 字段导致视图异常；均先补失败测试后修复。另修复总览恢复提示误插到横向布局的问题。
- 用户最后要求不改其他分支，本轮仅提交/推送 codex/m7-console；原推 main 步骤已修订。
