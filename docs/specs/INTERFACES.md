# MapleTool 全项目接口说明（供 M7 最终界面接入）

> **2026-10-14 真实接入补充：** 用户已授权主界面真实开发。`scripts/launchers/run_mapletool.cmd → src.ui.host → WorkspaceWindow` 使用进程内 ConsoleCore。新增公开 `start_combat_request(request_id, *, strategy=None, route=None)`、`cancel_start(request_id)`、`cancel_auto_resume()`；停止/急停与请求准备共享会话代次，取消旧编号不覆盖新会话。`status.anticheat.resume` 提供 pending/in_s/strategy/route；status 还提供 character/character_ready 和独立 timings。事件增加 Unix 墙钟 `wall_time`，测谎事件带原始单调 `monotonic` 与 transient。核心仍只消费启动配置。旧的 `start_combat(approved=...)` 和桥接入口保留。接口可用不代表实机验收完成，详见 [M7_LIVE.md](../archive/2026-10-milestones/M7_LIVE.md)（历史接入说明）与 [使用手册](../guides/USER_GUIDE.md)。下文早期缺口描述作为基线历史保留。

日期：2026-10-12。依据代码：`m6` 分支 `e4d55fe`（含 M0–M5 全部已实现功能 + M6 测谎）；`m5-combat` 分支上的巡逻模式开发文档 `docs/specs/M5_FIXED_PATROL_SPEC.md`（6aec561）。
读者：负责 M7 控制台的 Agent。目的：在最终 UI 中为每个功能预留按钮与页面，并知道每个按钮对应哪个接口、哪些接口尚未实现。

**本文描述接口，具体修改范围以当前任务授权和专项规范为准。** [M7_SPEC](../archive/2026-10-m7-preview/M7_SPEC.md) §0 中的模拟后端、不连接真实游戏要求继续用于独立预览；真实宿主已按页首补充接入核心，不能把早期隔离任务的范围用于否定当前真实入口。下文状态表、缺口及分支信息保留 2026-10-12 的基线含义；当前使用入口见 [使用手册](../guides/USER_GUIDE.md)（历史接入记录见 [M7_LIVE](../archive/2026-10-milestones/M7_LIVE.md)），规范关系见[文档索引](../README.md)。

## 0. 状态标记

| 标记 | 含义 | UI 要求 |
|---|---|---|
| ✅ 已实现 | 代码已在 `m6` 分支，可通过下文接口调用 | 按钮可用（真实接入后） |
| 🟡 开发中 | 有开发文档，其他 Agent 正在实现，接口按文档预留 | 按钮先放好，模拟后端可演示，真实后端未就绪时禁用并提示"开发中" |
| ⬜ 未开始 | 只有需求，没有接口 | 预留位置，显示"未接入"，不得模拟成功 |

## 1. 功能总表

| 功能 | 状态 | 接口位置 | UI 预留 |
|---|---|---|---|
| 游戏窗口、捕获、DPI、管理员权限状态 | ✅ | §3.1 `status()` | 总览页状态区 |
| 允许控制开关 | ✅ | §3.2 | 总览页开关（醒目） |
| 急停 | ✅ | §3.2 | 全局常驻红色按钮 |
| 失焦自动松键 | ✅ 自动 | §3.2 | 只显示状态 |
| 实时画面 / 同帧识别标注 | ✅ | §4 | 画面页 |
| 小地图定位（世界坐标、平台、绳） | ✅ | §4.3 `pose()` | 总览 + 地图页人物位置 |
| 怪物识别、跟踪、技能范围 | ✅ | §4.2 `perception_status()` | 画面页叠加层、统计 |
| 截图 | ✅ | §4.4 | 画面页按钮 |
| 导航到平台 / 平台内走位 | ✅ | §5.1 | 地图页"导航到此平台"（调试） |
| 动作序列 / 录制实验 | ✅ | §5.2 | 诊断页（高级，默认折叠） |
| 自动战斗 启动 / 停止 / 状态 | ✅ | §6 | 总览页主按钮 + 战斗页 |
| 战斗策略：sweep（唯一；2026-10-29 退役 dynamic/three_anchor/静态巡逻） | ✅ | §6.1 | 无需选择 |
| 巡逻模式：全图 | ✅（= sweep） | §7 | 巡逻模式单选 |
| 巡逻模式：固定平台 / 多平台 + 掉落回归 | 🟡 | §7 | 巡逻模式单选 + 地图点选平台 |
| M6 测谎：检测、暂停战斗 | ✅ | §8 | 总览警告条 + M6 页 |
| M6 测谎：鼠标自动通关 | ✅（实机未验证） | §8 | M6 页状态 + "中断本轮"说明 |
| M6 测谎：结束后自动恢复战斗 | ✅（实机未验证） | §8 | M6 页 + 总览提示"X 秒后恢复" |
| M6 断线重连 | ⬜ | §9 | M6 页预留区块，显示"未接入" |
| 地图选择 | ✅（需重启） | §10.1 | 设置页 |
| 地图导入 / 高清渲染 | ✅ 离线工具 | §10.2 | 工具页入口（启动外部工具） |
| 配置编辑 | ✅（启动时读取） | §11 | 设置页 |
| 事件日志 | ✅ | §12 | 日志页 |
| 运行记录、审计脚本 | ✅ 离线脚本 | §13 | 诊断页链接 |
| 全局急停热键 | ⬜ | — | 设置页预留，显示"未接入" |
| 自动识别当前地图 | ⬜ | — | 不预留按钮，只在设置页注明"手动指定" |

## 2. 两种接入方式

1. **进程内：`ConsoleCore`（`src/core.py`）**。现有控制台 `src/ui/main_window.py` 用的就是它。M7 将来的真实 Backend 适配器应包装这一层。
2. **本机 HTTP 桥接（`src/bridge/server.py`）**。只监听 127.0.0.1，地址和令牌写在 `.runtime/bridge.json`：`{"url": "http://127.0.0.1:47815", "token": "..."}`；每个请求带请求头 `X-Token`。命令行包装：`scripts/bridge.py`。

桥接错误码：401 令牌错误；403 未允许控制或缺少 `approved=true`；409 已有动作在执行；400 参数错误；500 内部错误；503 暂无画面。响应体都是 `{"error": "中文原因"}`，UI 直接显示即可。

### 2.1 与 M7 `Backend` 契约（`src/ui/contracts.py`）的对应

| Backend 方法 | 真实实现应调用 | 说明 / 缺口 |
|---|---|---|
| `snapshot()` | `core.status()`、`core.combat_status()`、`core.perception_status()`、拓扑（§10.1）、`core.perception.latest`（画面+标注） | `system` ← `status()`；`combat` ← `combat_status()`；`perception` ← `perception_status()` |
| `set_allowed(v)` | `core.set_allowed(v)` | 关闭时会触发急停 |
| `start_combat(strategy, request_id)` | `core.start_combat(approved=True, strategy=...)` | **缺口：** 核心没有 `request_id` / 取消启动机制；sweep 启动前会先规划路线（可能数秒），期间无法撤销。见 §14 |
| `cancel_start(request_id)` | 无 | 缺口，见 §14 |
| `stop_combat()` | `core.stop_combat()` | |
| `emergency_stop(reason)` | `core.emergency_stop(reason)` | |
| `drain_events(limit)` | `core.add_sink(cb)` 收到的事件放入有界队列 | 事件在后台线程产生，见 §12 |
| `close()` | `core.shutdown()` | 由宿主负责 |

**需要扩展契约的新功能**（M7 预留 UI 时请同步在契约中预留方法，模拟后端可先返回"未接入"）：
`start_combat(..., route=...)`（巡逻模式，§7）、`list_patrol_routes()`、`save_patrol_route()`、`anticheat_status()`（可从 `snapshot().system["anticheat"]` 读取，无需新方法）、`cancel_auto_resume()`（§8，待做）、`reconnect_*`（§9，未开始）。

## 3. 系统与安全

### 3.1 `core.status()` / `GET /status`

```json
{
  "admin": true,
  "allowed": false,
  "window": {"hwnd": 12345, "title": "冒险岛怀旧服", "class": "UnityWndClass",
             "client": [x, y, 1366, 768], "frame": [...], "window": [...],
             "dpi": 96, "minimized": false, "foreground": true, "client_size_ok": true},
  "capture": {"backend": "wgc", "fps": 29.8, "last_error": ""},
  "input": {"active": ["left"], "facing": "left", "keys": {"left": "LEFT", "jump": "ALT", "attack": "A", ...}},
  "storage_mb": 812.4,
  "vision_fps": 29.6,
  "pose": { ...同 §4.3... },
  "perception": {"fps": 11.9, "error": ""},
  "anticheat": { ...见 §8... }
}
```

- `window` 为 null 表示没找到游戏窗口。`client_size_ok=false` 表示客户区不是 1366×768（项目只支持该尺寸）。
- `admin=false` 时游戏收不到按键，UI 必须红色提示。

### 3.2 允许控制、急停、失焦

| 操作 | 进程内 | 桥接 | 行为 |
|---|---|---|---|
| 打开允许控制 | `core.set_allowed(True)` | 无（只能在控制台本机操作，故意不开放） | 每次启动默认关闭 |
| 关闭允许控制 | `core.set_allowed(False)` | 无 | 同时执行急停 |
| 急停 | `core.emergency_stop(reason)` | `POST /stop` | 停止战斗（state=`emergency`）、取消动作、松开所有键、取消测谎后的自动恢复、中断测谎鼠标跟随；发出 `stop` 事件 |
| 失焦 | 自动（`FocusGuard`，50ms 轮询） | — | 游戏不在前台时立即松开所有键；战斗会以 `external_stop_or_focus_lost` 停止 |

所有发键操作都需要"允许控制 + 游戏前台"。M7 UI 应在这两个条件不满足时禁用"启动"按钮并说明原因。

## 4. 画面与感知

### 4.1 画面

- 进程内：`core.capture.get_frame()` → `FramePacket(image: BGR uint8 (768,1366,3), timestamp: 单调时钟, frame_id, backend)`。
- 同帧标注：`snap = core.perception.latest`；`snap.overlay()` 返回画好识别框的图，`snap.observation.packet` 是同一帧原图。M7 `FrameView` 要求 `overlay_frame_id == frame_id`，用这两者即可满足。
- 桥接：`GET /frame`（PNG）；`?overlay=1` 同帧标注；`?metadata=1` 在响应头 `X-Observation` 返回同帧 Pose/按键/朝向；`?roi=x,y,w,h` 裁剪。

### 4.2 `core.perception_status()` / `GET /perception`

```json
{
  "frame_id": 1234, "timestamp": 5678.9, "age_s": 0.05, "stale": false,
  "pose": {...},
  "player": {"found": true, "nametag_center": [x,y], "feet": [x,y], "body_box": [x,y,w,h],
             "score": 0.91, "votes": 7, "facing": "left", "reason": "", "ts": ...},
  "mobs": [{"track_id": 12, "mob_id": "0130100", "bbox": [x,y,w,h], "score": 0.93, "action": "move",
            "ts": ..., "last_seen": ..., "velocity": [vx, vy], "velocity_coordinates": "world", "velocity_unit": "px/s",
            "world": [x,y], "world_bbox": [...], "fresh": true, "in_range": true}],
  "attack": {"box_world": [...], "box_screen": [...], "in_range": [12, 15], "nearest_outside": 18},   // box 为 null 表示无有效定位或已过期
  "processing_ms": 81.3, "error": "",
  "fps": 11.9, "tracking_fps": 23.8
}
```

- `stale=true` 时不要画技能框和怪物（数据已过期）。
- 只有 `fresh=true` 的怪才是可攻击目标。

### 4.3 `core.pose()` / `GET /pose`

```json
{"ok": true, "reason": "", "raw": [x, y], "x": -600.3, "feet_y": 1515.0,
 "platform": 50, "rope": null,
 "minimap": {"inner_box": [...], "offset": [...], "score": 0.97, "held": false, "dot": [...], "area": 12, "other_yellow": 0}}
```

- 世界坐标，y 向下为正。`platform` 与 `rope` 都为 null 表示在空中。
- 小地图量化误差约 16px，显示时不要承诺像素级精度。

### 4.4 截图

`POST /screenshot {"roi": [x,y,w,h] 可选}` → `{"path": ".runtime/shots/<时间>.png"}`；进程内 `core.screenshot(roi)`。

## 5. 导航与动作（调试/高级功能）

都需要允许控制；与自动战斗共用一把控制锁，战斗运行中调用会得到 409。

### 5.1 导航

- `POST /navigate {"platform": 39, "x": -700}`（x 可选）→ 导航结果（成功与否、每步耗时）。
- `POST /walk_to {"x": -650}` → 在当前平台走到 x。
- UI 建议：地图页右键平台 →"导航到此平台"，放在"调试"菜单内，默认隐藏。

### 5.2 动作序列与实验

- `POST /actions {"steps": [...]}`，步骤只能是 `{"down": 键}`、`{"up": 键}`、`{"tap": 键, "ms": 50}`、`{"wait": ms}`；键只能是逻辑键 `left/right/up/down/jump/attack`；有总时长和步数上限；结束时必松开所有键。
- `POST /experiment {"steps", "pre_ms", "post_ms", "fps", "roi", "label"}`：执行动作并同时录帧到 `.runtime/experiments/`。
- UI 建议：只放在诊断页"高级"折叠区，普通用户不需要。

## 6. 自动战斗

### 6.1 启动 / 停止

| 操作 | 进程内 | 桥接 / 命令行 |
|---|---|---|
| 启动 | `core.start_combat(approved=True, strategy=None)` | `POST /combat/start {"approved": true, "strategy": "sweep"}`；`python scripts/bridge.py combat-start --approved --strategy sweep` |
| 停止 | `core.stop_combat()` | `POST /combat/stop` |
| 状态 | `core.combat_status()` | `GET /combat/status` |

- `strategy`：只支持 `sweep`（不传等于 `sweep`）。四种巡逻都由它执行：不带 `route` 为全地图巡逻；`route` 的 `patrol_mode` 为 `single`/`multi`/`anchor` 分别是单平台、指定多平台、定点巡逻。`dynamic`、`three_anchor` 与静态巡逻已于 2026-10-29 退役（见 `docs/archive/2026-10-legacy-strategies/`）。
- 启动条件：允许控制、游戏前台、地图/导航加载成功、没有其他动作在执行；否则抛出中文原因（桥接 403/409/400）。
- 已在运行时再次启动：返回当前状态，不会重启。
- sweep 首次在新地图启动会规划路线（可能数秒，结果缓存在 `.runtime/combat/sweep_plans/`）。
- 手动启动或停止都会取消 M6 待执行的自动恢复。

### 6.2 `combat_status()` 主要字段

| 字段 | 说明 |
|---|---|
| `running` | 是否在运行 |
| `state` | `running` / `stopped` / `emergency` |
| `stop_reason` | 见 §6.4 |
| `strategy`、`mode` | 固定为 `sweep` |
| `combat_state`、`patrol_state` | 内部状态机状态，适合调试显示 |
| `current_target` | 当前目标怪（track_id 等）或 null |
| `current_platform` | 当前巡逻点所在平台 |
| `action_running` | 动作线程是否仍在执行；**为 true 时不能重新启动**，UI 应显示"正在停止…" |
| `stats` | 施法次数、估算击杀（`total_kills`，按死亡轨迹估算，**不等于确认击杀**）、`avg_kills_per_minute`、`platforms_visited` 等 |
| `route`、`route_index`、`visited`、`skipped`… | 路线点及访问进度 |
| `sweep` | 仅 sweep 策略：`points`（主环点）、`tower`（补环点）、`phase`（main/tower）、`index`、`tower_index`、`laps`、`arrivals`、`tower_runs`、`skipped`、`walking_casts`/`stationary_casts`/`stop_casts`、`holding`、覆盖率与规划指标等 |
| `events` | 最近 20 条战斗事件（施法、到达、失败…），完整日志在 `event_log` 路径 |
| `last_tick_ms`、`max_tick_ms` 等 | 决策耗时，诊断页显示 |

### 6.3 HP

血量由游戏宠物自动恢复。战斗循环不读取 HP，不返回 `hp`、`hp_warning`、`hp_state`，总览不显示血量或低血量提示，也不因低血量停止。旧日志中的低血量停止原因保留历史翻译。

### 6.4 停止原因 `stop_reason`

| 值 | 含义 | UI 文案建议 |
|---|---|---|
| `user_stop` | 手动停止 | 已停止 |
| `external_stop_or_focus_lost` | 急停、关闭允许控制或游戏失焦 | 游戏失焦或急停 |
| `perception_timeout` | 连续 5 秒没有有效画面/定位 | 画面或定位丢失 |
| `possible_stuck` | 30 秒无进展 | 可能卡住 |
| `sweep_navigation_failed`、`sweep_no_path` | 扫荡路线导航连续失败 / 无路径 | 路线走不通 |
| `rope_recovery_*` | 挂绳恢复失败 | 挂绳脱困失败 |
| `lie_detector_countdown`、`lie_detector_active` | M6 测谎暂停（可能自动恢复） | 测谎中，已暂停 |
| `combat_error: …` | 内部异常 | 显示原文并建议导出日志 |
| `core_shutdown` | 程序退出 | — |
| 🟡 `patrol_return_failed` | 固定/多平台模式掉落后回不去（开发中） | 掉落后无法返回所选平台 |

## 7. 巡逻模式（🟡 固定平台 / 多平台开发中）

依据：`m5-combat` 分支 `docs/specs/M5_FIXED_PATROL_SPEC.md`。以下为**预留接口**，以该文档和最终实现为准。

| 模式 | `patrol_mode` | 平台选择 | 掉落后 |
|---|---|---|---|
| 全图巡逻 | `full` | 不选（即现有 sweep，✅ 可用） | 现有逻辑 |
| 固定平台 | `single` | 恰好 1 个 | 自动寻路回到该平台 |
| 多平台 | `multi` | ≥2 个，按顺序 A→B→…→A 闭环（**只做闭环，不做往返**） | 回到最近的所选平台，继续环线 |

预留接口：

- 启动：`POST /combat/start {"approved": true, "strategy": "sweep", "route": "<路线名>"}`；不带 `route` 即全图巡逻。
- 路线列表：`GET /patrol/routes` → 当前地图路线名、模式、平台、校验结果。
- 路线文件：`data/maps/<map_id>/patrol_routes/<name>.json`，字段 `patrol_mode`、`platforms[{platform_id, pick:[wx,wy], x_range}]`、`topology_signature` 等。
- 纯算法模块：`src/combat/patrol/`（`platform_plan.py` 点选命中与单平台端点、`multi_plan.py` 方向规划与可达性检查、`route.py` 路线文件与解析），不依赖 Qt，M7 可直接调用来预览。
- 状态：`combat_status()["sweep"]["patrol_route"]` = 名称、平台、`remapped`、预计每圈秒数、`off_route_count`、`last_off_route`、`returning`。
- 事件（在 `combat_status()["events"]`）：`patrol_off_route`、`patrol_rejoined`。
- 开发文档还要求一个独立的路线编辑测试 UI（`tools/patrol_editor/`），M7 地图页可以参考它的交互：选模式 → 在高清地图上点平台 → 预览路线与每段耗时 → 保存 → 启动。

M7 地图页需要预留：巡逻模式单选（全图/固定平台/多平台）、可点选的地图画布、已选平台列表（多平台可拖动排序）、错误/警告区（某段不可达、掉下去回不来的平台）、"保存路线""用此路线启动"按钮。

## 8. M6 测谎（✅ 已实现，实机未验证）

详细说明：`docs/specs/M6_INTERFACE.md`（`m6` 分支）。要点：

- 状态：`core.status()["anticheat"]`：`state`（IDLE/COUNTDOWN/ACTIVE/COOLDOWN）、`active`、`sessions`、`dialog_bbox`、`arena_roi`、`target`（客户区像素，可直接叠加到画面）、`mouse{active, interrupted, moves, interrupt_key}`、`error`。
- 事件：`lie_detector`（`from`、`state`、`message`）；`lie_detector_resume`（`ok`、`strategy` 或 `error`）。
- 行为：出现预告弹窗即停止战斗（`stop_reason=lie_detector_countdown`）；小游戏中鼠标自动跟随图形（需允许控制+前台；F7 中断本轮）；结束 2 秒后按原策略自动恢复战斗，未就绪每秒重试，30 秒后放弃并发 `ok=false` 事件。
- **与 M7_SPEC §4.6 的差异：** M7_SPEC 写的是"不自动恢复战斗"，但用户已在 2026-10-12 明确要求测谎结束后自动恢复寻路打怪，M6 已按此实现。M7 应**显示**自动恢复状态（"测谎结束，X 秒后恢复战斗"），并预留"本次不要自动恢复"按钮（接口待做，见下）。
- 配置（启动时读取）：`anticheat.auto_solve`、`auto_resume`、`resume_delay_s`、`interrupt_key`、`stop_combat`、`idle_fps`、`active_fps`、`dialog_sentinel`。
- 待做接口（M7 先预留按钮，真实后端返回"未接入"）：运行时开关 `auto_solve` / `auto_resume`；`cancel_auto_resume()`；`status()["anticheat"]["resume"]`（是否待恢复、策略、剩余秒数）；每轮记录。详见 `docs/specs/M6_INTERFACE.md` §7。

## 9. M6 断线重连（⬜ 未开始）

没有任何接口。M7 预留：M6 页"断线重连"区块显示"未接入"；不提供可点击的重连按钮；不模拟成功。将来预计会有：连接状态（在线/掉线/重连中/失败）、重连次数、最近一次原因、手动"立即重连"、开关、重连后是否自动恢复战斗。

## 10. 地图与数据

### 10.1 当前地图与拓扑

- 当前地图由配置 `bot.map_id` 指定（例如 `"103010000"`），**只在启动时读取**；切换地图需修改配置并重启控制台。没有自动识别地图。
- 已导入地图：`data/maps/<map_id>/`：`map.json`（含 `scene.world_bounds`）、`minimap.png`、`topology.json`，可能有 `scene.png`（高清无标注场景图）。当前有 103010000（含 scene.png）、106000130、104040000（后两者暂无 scene.png）。
- 拓扑（地图页画平台/绳梯）：`core.motion.graph`（`TopologyGraph`：`platforms{id: Platform(x_min, x_max, segments, surface_y_at())}`、`ropes[x, y1, y2]`、`edges`）。地图加载失败时 `core.map_error` 为中文原因。
- 世界坐标 ↔ 高清图像素：`pixel = world - (world_bounds[0], world_bounds[1])`（scale=1）。

### 10.2 离线工具（UI 只需提供"打开工具"入口）

| 工具 | 用途 | 启动 |
|---|---|---|
| `scripts/import_map.py <map_id>` | 从游戏资源导入地图数据和 scene.png | 命令行，需游戏资源目录 |
| `tools/render.py`（`tools/启动地图Render.cmd`） | 地图高清渲染（Tk 界面），输出 `render-report.json` + PNG | 独立程序 |
| `scripts/build_topology.py` | 重建平台拓扑 | 命令行 |
| 🟡 `tools/patrol_editor.py` | 巡逻路线编辑（开发中） | 独立程序 |

## 11. 配置

- 文件：`config/default.yaml`（正式，带中文注释）+ `config/local.yaml`（本机覆盖，同结构，只写要改的键）。加载：`src/common/config.load_config()`。
- **所有配置只在启动时读取，没有热重载。** 设置页保存后必须提示"重启控制台后生效"。
- 设置页建议开放的分组（其余保持高级/只读）：

| 分组 | 键 | 说明 |
|---|---|---|
| 地图 | `bot.map_id` | 当前地图 |
| 按键 | `input.keys.*` | 逻辑键 → 物理键（jump=ALT, attack=A …） |
| 技能 | `combat.skill`、`skills.<name>.*` | 当前技能及范围、间隔 |
| 战斗 | `combat.*`（fps、超时、冷却…） | |
| 扫荡 | `sweep.*` | 大量实验参数，建议只开放 `tower_trigger`、`tower_every_laps` 等少数项 |
| 角色 | `physics.speed_percent`、`physics.jump_percent` | 换装备后修改 |
| 测谎 | `anticheat.*` | §8 |
| 🟡 巡逻路线 | `patrol_route.*` | §7 |
| 存储 | `runtime.storage_limit_gb` | |

## 12. 事件（`core.add_sink(callback)`）

回调在**后台线程**中调用（桥接线程、战斗线程、测谎线程都可能），UI 必须转到界面线程，并用有界队列防止事件洪水。每个事件都有 `ts`（`HH:MM:SS.mmm` 墙钟）和 `type`。

| type | 来源 | 字段 |
|---|---|---|
| `allow` | 允许控制开关 | `value` |
| `stop` | 急停 | `reason` |
| `cmd` | 桥接收到操作指令 | `cmd`、`body` 或 `path` |
| `result` | 桥接指令完成 | `cmd`、`result` |
| `lie_detector` | M6 状态切换 | `from`、`state`、`message` |
| `lie_detector_resume` | M6 自动恢复结果 | `ok`、`strategy` / `error` |
| ⬜ 重连相关 | M6 断线重连 | 未定义 |

战斗过程事件不走 sink，而在 `combat_status()["events"]`（最近 20 条）和 `event_log` 指向的 JSONL 文件中。

## 13. 运行记录与诊断脚本

| 位置 / 脚本 | 内容 |
|---|---|
| `.runtime/` | 所有运行数据（截图、实验、战斗日志），总量上限 `runtime.storage_limit_gb`，自动删除最旧 |
| `.runtime/combat/*-events.jsonl` | 每次战斗会话的完整事件 |
| `scripts/diagnostics/combat_monitor.py` | 实测时每秒采集战斗状态并保存 |
| `scripts/diagnostics/combat_audit.py` | 离线分析一次战斗记录（移动/空等/施法分布） |
| `scripts/experiments/collect_frames.py`、`perception_watch.py`、`pose_log.py` | 采集画面、监视识别、记录定位 |
| `scripts/diagnostics/nav_regression.py`、`nav_report.py` | 导航回归测试 |
| `.runtime/m6/` | 测谎回放脚本与结果 |

UI 诊断页建议：显示 `.runtime` 占用、最近会话列表（可打开 JSONL）、"导出最近日志"按钮。

## 14. 接入前的接口缺口（2026-10-12 历史基线）

本表保留接入设计时的差距，不作为当前待办清单。可取消启动等后续已实现接口见页首补充及 [M7_CORE_ADAPTER](../archive/2026-10-m7-design/M7_CORE_ADAPTER.md)。

| 缺口 | 影响 | 建议 |
|---|---|---|
| 无 `request_id` / 取消启动 | sweep 规划期间点停止无法撤销启动 | 在 `CombatLoop.start_session` 增加取消令牌（M7_INTEGRATION 第 3 项） |
| 无配置热重载 | 设置改动需重启 | UI 明示；必要项（如测谎开关）以运行时接口补 |
| 无地图切换接口 | 换地图需改配置并重启 | UI 明示 |
| 允许控制无桥接接口 | 外部进程不能打开允许控制 | 保持现状（安全设计），M7 进程内调用 `set_allowed` |
| 战斗事件不推送 | UI 需轮询 `combat_status()` | 2Hz 轮询即可；如需实时，另加 sink 事件 |
| `stats.total_kills` 为估算 | 可能包含其他玩家打死的怪 | UI 标注"估算" |
| M6 运行时开关、取消自动恢复、恢复倒计时 | §8 | 见 `docs/specs/M6_INTERFACE.md` §7 |
| 巡逻模式 | §7 | 等 `m5-fixed-patrol` 完成 |
| 断线重连 | §9 | 未开始 |

## 15. 文档入口与历史分支

当前入口：[项目 README](../../README.md)、[文档索引](../README.md)、[使用手册](../guides/USER_GUIDE.md)。下表分支名称仅用于追溯当时开发来源，不要求切换到旧分支。

| 内容 | 分支 | 文档 |
|---|---|---|
| M0–M5 已实现功能 | `m5-combat`（`m6` 包含其全部提交） | `docs/archive/2026-10-stages/M5_REPORT.md`、`docs/archive/2026-10-stages/M5_IMPLEMENTATION.md` |
| 巡逻模式开发文档 | `m5-combat` | `docs/specs/M5_FIXED_PATROL_SPEC.md` |
| M6 测谎 | `m6` | `docs/specs/M6_INTERFACE.md`、`src/anticheat/README.md` |
| M7 独立控制台（历史阶段） | `codex/m7-console` | [独立版设计](../archive/2026-10-m7-preview/M7_SPEC.md)、[历史接入清单](../archive/2026-10-pre-06/docs/M7_INTEGRATION.md)、[UI 契约](../../src/ui/contracts.py) |
| 本文 | `m6` | `docs/specs/INTERFACES.md` |
