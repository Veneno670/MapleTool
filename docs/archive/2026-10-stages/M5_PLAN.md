# M5 实施计划：战斗整合与自动巡逻

> 状态：历史阶段计划 / 实施与验证记录（2026-10-22 归档）。正文中的分支、授权、参数、待办与验收结论只对应当时基线，不代表当前任务或当前实机结果。当前依据见[文档索引](../../README.md)。
> 原位置：`docs/M5_PLAN.md`。历史正文保留，文件链接按新位置更新。

> 给执行 Agent 的任务书。验收与合并由 Claude（本仓库维护会话）负责。
> **规格优先级：本文件 > `docs/design/04_战斗状态机与目标选择.md` / `05_巡逻调度与平台覆盖.md` > `docs/design/DECISIONS.md`（D12/D13 实际是 UI/捕获规格，与战斗无关）。**
> 
> **明确覆盖旧版设计的规格**：
> - 战斗 FSM：6 状态（本文 §3.1），覆盖设计 04 的旧版状态定义
> - 巡逻 FSM：3 状态（本文 §3.5），覆盖设计 05 的全局状态模式
> - 控制频率：5Hz（本文 §3.6），覆盖设计 05 的 30-50Hz
> - 静态路线：预生成密度排序（本文 §3.5），覆盖设计 05 的动态调度
> - 清完判定：5 秒无新鲜怪（本文 §3.5），覆盖设计 05 的其他判定逻辑
> - M6 功能：只做防测谎和断线重连（本文 §6），不做吃药/捡道具/加点

## 0. 范围

**M5 做：** 在 M4 感知能力基础上，实现自动战斗循环和平台巡逻。
**M5 不做：** 捡道具、吃药、加点、应答防挂、断线重连（留给 M6）。

完成后数据流应为：

```
M4 Perception ──► M5 Combat：选目标 → 逼近 → 施法 → 等冷却 → 选下一个
                  └► M5 Patrol：当前平台清完 → 下一个巡逻点 → 继续战斗
```

## 1. 开工前必读

| 文件 | 重点 |
|---|---|
| `docs/design/04_战斗状态机与目标选择.md` | §2 CombatFSM 状态转移、§3 目标选择策略、§4 逼近算法 |
| `docs/design/05_巡逻调度与平台覆盖.md` | §2 PlatformPatrolFSM、§3 覆盖策略、§4 清完判定 |
| `docs/design/DECISIONS.md` | **D12** 巡逻路线静态预生成、**D13** 清完判定用"N 秒无新鲜怪" |
| `docs/archive/2026-10-stages/M4_REPORT.md` | 已完成的感知接口、MOT 跟踪 ID、攻击新鲜度、判定框精度 |
| `docs/reports/FINDINGS.md` | **F48** 雷电术施法间隔 870ms、**F55** 死亡后约 0.5s 仍判 fresh |
| `config/default.yaml` | `skills.thunderbolt`：边界、mobCount=6、cast_interval_ms=870 |

代码约定：中文注释、和周边代码同密度；所有门限进 `config/default.yaml`（带注释）；新模块放 `src/combat/`；状态机必须能用合成序列回放测试。

## 2. 工作方式

- 在新分支 `m5-combat` 上开发，**不要推送 main**，不要改动 `src/perception/`、`src/motion/`、`src/topology/`（M3/M4 已通过验收）。
- 每个实测发现按现有格式追加到 `docs/reports/FINDINGS.md`，从 **F63** 起编号，写「发现 / 处理」。
- 需要实机的步骤：游戏以管理员运行，用户启动 `run_console.cmd` 并勾选「允许控制」，游戏窗口保持前台。通过 `scripts/bridge.py` 访问（`status / pose / perception / actions`）。**改了 src 下的代码后，必须请用户重启控制台**才会生效。
- 大数据（录制的帧、战斗日志）放 `.runtime/`（已被 git 忽略）；只把少量裁剪后的测试图放进 `tests/fixtures/`（每张 < 300KB，总计 < 5MB）。
- 不新增依赖；如必须新增，写进 `requirements.txt` 并在报告中说明原因。

### 2.1 运行环境（继承 M4）

- **在本仓库目录 `C:\Users\49703\Documents\Claude\MapleTool` 里工作**（切到 `m5-combat` 分支即可）。
- Python：`.venv/Scripts/python.exe`；开工前 221 个测试全部通过（M4 完成后基线）。
- 桥接可用；M4 基线 `vision_fps ≈ 21.4`、`perception` 约 10-12 Hz。
- M4 接口已验证：
  - `GET /perception`：自身 Pose、怪物列表（track_id、世界坐标、fresh、in_range）
  - `GET /frame?overlay=1`：调试用可视化
- 地图：103010000（废都南方工地），M3 已完成平台图构建和导航回归。

## 3. 实施步骤

### 步骤 1　战斗状态机框架（离线为主）

1. 新增 `src/combat/fsm.py`：按设计 04 §2 实现 `CombatFSM`。

**状态定义**：
```python
class CombatState(Enum):
    IDLE = "idle"                    # 无目标，等待巡逻调度
    SELECT_TARGET = "select_target"  # 选择下一个攻击目标
    APPROACH = "approach"            # 逼近目标（复用 M3 导航）
    ATTACK = "attack"                # 施法攻击
    COOLDOWN = "cooldown"            # 等待技能冷却
    FAILED = "failed"                # 逼近失败或目标丢失
```

**状态转移**（核心逻辑）：
```
IDLE → SELECT_TARGET：收到新的巡逻点或检测到新鲜怪
SELECT_TARGET → APPROACH：选出目标
SELECT_TARGET → IDLE：无可攻击目标
APPROACH → ATTACK：到达攻击范围内
APPROACH → FAILED：导航超时或目标消失
ATTACK → COOLDOWN：施法完成
COOLDOWN → SELECT_TARGET：冷却结束且怪物仍新鲜
COOLDOWN → SELECT_TARGET：冷却结束，重新选目标
FAILED → SELECT_TARGET：尝试选其他目标
```

2. 配置门限（`config/default.yaml` 的 `combat` 节）：
```yaml
combat:
  approach_timeout_s: 15.0          # 逼近超时（秒）
  attack_range_margin_px: 20        # 攻击范围余量（世界 px）
  cooldown_ms: 870                  # 技能冷却（毫秒，来自 F48）
  target_lost_s: 2.0                # 目标丢失判定（秒，track 消失）
  max_retries: 3                    # 同一目标最多重试次数
```

3. 输出 `CombatEvent`：每次状态转移、施法、失败都记录 event，用于回放测试和性能分析。

### 步骤 2　目标选择策略（离线）

实现 `src/combat/targeting.py`：按设计 04 §3 选择最优攻击目标。

**选择规则**（优先级从高到低）：
1. **必须 fresh=true**（距上次真实命中 ≤ 0.5s，来自 M4 MOT）
2. **优先范围内**（in_range=true，M4 已计算判定框）
3. **距离最近**（世界坐标欧氏距离）
4. **可导航**（M3 的 PlatformGraph 能找到路径）

**实现要点**：
- 调用 `/perception` 获取怪物列表
- 调用 M3 的 `topology.find_path(current_platform, target_platform)` 检查可达性
- 如果范围内无目标，选最近的范围外目标（需要逼近）
- 排除"刚攻击过但未死亡"的怪物（避免重复打同一只，用 `last_attacked` 时间戳）

**输出**：
```python
@dataclass
class CombatTarget:
    track_id: int              # MOT 跟踪 ID
    mob_id: str                # 怪物种类
    world_pos: tuple[float, float]  # 世界坐标
    in_range: bool             # 是否在攻击范围内
    distance: float            # 距离（世界 px）
    platform_id: int           # 所在平台 ID
    path_length: int           # 导航路径长度（跳数）
```

### 步骤 3　逼近算法（离线 + 实机标定）

实现 `src/combat/approach.py`：将角色移动到目标攻击范围内。

**策略**（设计 04 §4）：
1. **同平台**：如果目标在同一平台，直接用 M3 的 `walk_to_x` 走到目标 ±80px 内（判定框左右边界 ±170px，留余量）
2. **跨平台**：用 M3 的 `navigate_to_platform` 走到目标所在平台，再走到合适 x 坐标
3. **停止条件**：
   - 目标进入攻击范围（`in_range=true`）
   - 导航超时（`approach_timeout_s`）
   - 目标消失（MOT track 丢失超过 `target_lost_s`）

**容错**：
- 如果目标移动到其他平台（MOT 更新坐标），重新规划路径
- 如果目标死亡（fresh=false），立即中止
- 如果连续 3 次逼近失败（超时或找不到路径），标记该目标为"不可达"，忽略 60 秒

**实机标定**：
- 在 P39 放置一只怪物，测试从不同平台逼近的成功率和耗时
- 记录"怪物移动导致追踪失败"的频率

### 步骤 4　施法与冷却（实机）

实现 `src/combat/cast.py`：按攻击键并等待冷却。

**施法流程**：
1. 检查当前是否有怪物在范围内（`/perception` 的 `in_range=true`）
2. 如果 `skills.thunderbolt.needs_facing=false`（配置已确认），直接按攻击键，否则先调整朝向
3. 调用 `InputDriver.tap_key('A', duration_ms=50)`
4. 进入 `COOLDOWN` 状态，等待 `cast_interval_ms=870ms`（F48）

**验证**：
- 录制一次完整施法：按键前后各 1 秒，检查 MP 是否 -40（技能消耗）
- 检查伤害数字是否出现在怪物头上
- 检查 MOT 是否将怪物标记为 `die1` 或 `hit1` 动作

**冷却管理**：
- 维护 `last_cast_time`，下次施法前检查是否已过 870ms
- 如果冷却未结束就检测到新目标，继续等待而不是立即逼近

### 步骤 5　巡逻调度（离线 + 实机）

实现 `src/combat/patrol.py`：按设计 05 实现 `PlatformPatrolFSM`。

**巡逻状态**：
```python
class PatrolState(Enum):
    COMBAT = "combat"        # 战斗中（CombatFSM 运行）
    MOVE_NEXT = "move_next"  # 移动到下一个巡逻点
    WAIT_SPAWN = "wait_spawn"  # 等待怪物刷新
```

**巡逻路线**（静态预生成，D12）：
1. 读取地图 `data/maps/103010000/map.json` 的 `life` 字段，统计每个平台的怪物出生点数量
2. 按怪物密度降序排列平台，生成巡逻序列：`[P39, P50, P22, P19, ...]`
3. 预计算平台间的导航路径（用 M3 的 Dijkstra），缓存到 `patrol_routes.json`

**清完判定**（D13）：
- 在当前平台停留 `idle_threshold_s=5.0` 秒无新鲜怪 → 认为清完
- 移动到下一个巡逻点
- 如果全图巡逻一圈（回到起点）仍无新鲜怪，进入 `WAIT_SPAWN` 状态，等待 `spawn_wait_s=10.0` 秒

**配置门限**（`config/default.yaml` 的 `patrol` 节）：
```yaml
patrol:
  idle_threshold_s: 5.0       # 无新鲜怪判定（秒）
  spawn_wait_s: 10.0          # 等待刷新（秒）
  route_cache: "patrol_routes.json"  # 路线缓存文件
```

### 步骤 6　集成与控制循环（实机）

1. `src/core.py` 新增 `CombatLoop` 线程（5Hz，可配置），与 `PerceptionLoop` 并行运行。

**主循环逻辑**：
```python
while running:
    # 1. 获取最新感知数据
    perception = core.perception.latest
    
    # 2. 更新巡逻状态机
    patrol_fsm.update(perception)
    
    # 3. 如果巡逻状态是 COMBAT，更新战斗状态机
    if patrol_fsm.state == PatrolState.COMBAT:
        combat_fsm.update(perception)
    
    # 4. 执行动作（逼近、施法、移动）
    action = combat_fsm.get_action()  # 或 patrol_fsm.get_action()
    if action:
        input_driver.execute(action)
    
    # 5. 等待下一个周期（200ms）
    sleep(0.2)
```

2. 桥接新增控制接口（写进 `src/bridge/server.py` 顶部的接口说明）：
   - `POST /combat/start`：启动自动战斗（需用户批准，**非白名单操作**）
   - `POST /combat/stop`：停止战斗
   - `GET /combat/status`：当前状态（combat_state、patrol_state、current_target、战斗统计）

3. 新增 `scripts/combat_monitor.py`：按 1Hz 拉 `/combat/status` 打印摘要，并每 10 秒存一次战斗日志到 `.runtime/combat/`。

### 步骤 7　安全与容错

**安全措施**（必须实现）：
1. **HP 监控**：如果 HP < 30%，立即停止战斗，进入 `EMERGENCY` 状态（M5 只报警，M6 才吃药）
2. **卡死检测**：如果连续 30 秒无任何状态转移，报告"可能卡死"并停止
3. **导航失败兜底**：如果 `navigate_to_platform` 失败 3 次，跳过该巡逻点
4. **感知异常**：如果 `/perception` 连续 5 秒无响应，停止战斗

**容错机制**：
- 目标选择失败 → 等待 2 秒重试
- 逼近超时 → 换下一个目标
- 施法时目标消失 → 立即重新选目标
- 巡逻路线阻塞（所有平台都不可达）→ 报告并停止

### 步骤 8　性能与统计

**战斗统计**（实时更新，通过 `/combat/status` 暴露）：
```python
@dataclass
class CombatStats:
    session_start: float        # 开始时间（Unix 时间戳）
    total_casts: int            # 总施法次数
    total_kills: int            # 总击杀数（估算：检测到 die1 动作）
    total_approaches: int       # 总逼近次数
    failed_approaches: int      # 逼近失败次数
    platforms_visited: int      # 访问过的平台数
    avg_approach_time_s: float  # 平均逼近耗时
    avg_kills_per_minute: float # 每分钟击杀数
```

**性能要求**：
- 战斗循环 5Hz：每次迭代 ≤ 200ms
- 逼近耗时：同平台 < 5s，跨平台 < 15s（M3 基线）
- 施法响应：检测到范围内目标后 < 1s 内完成施法

### 步骤 9　测试与报告

- `tests/test_combat.py`：
  - 状态机转移逻辑（用合成事件序列）
  - 目标选择算法（给定怪物列表，验证选出正确目标）
  - 逼近策略（给定起点和目标平台，验证路径规划）
  - 冷却计时（验证 870ms 间隔）
  - 清完判定（无新鲜怪 5 秒 → 清完）

- 全部测试（含已有 221 个）必须通过：`.venv/Scripts/python.exe -m pytest -q`。

- 写 `docs/archive/2026-10-stages/M5_REPORT.md`：每一步做了什么、实测数据（逼近成功率、每分钟击杀数、卡死次数）、阈值取值依据、已知问题、偏离本计划的地方及原因。

## 4. 验收标准（由 Claude 逐项检查）

| # | 项目 | 标准 | 验证方式 |
|---|---|---|---|
| B1 | 测试 | 全部 pytest 通过；新增战斗测试 ≥ 20 个，且全部基于合成序列或离线数据 | 运行 pytest |
| B2 | 目标选择 | 合成场景（10 只怪，含范围内/外、可达/不可达）：选出正确目标 ≥ 9/10 | 离线测试 |
| B3 | 逼近成功率 | 实机测试（P39 定点怪物，从 5 个不同平台逼近）：成功率 ≥ 90% | 实机运行 |
| B4 | 施法响应 | 检测到范围内目标后，到按下攻击键的延迟 ≤ 1s | 录像分析 |
| B5 | 冷却遵守 | 连续施法 20 次：每次间隔 ≥ 870ms，无"冷却未结束就施法"的错误 | 实机运行 + MP 日志 |
| B6 | 巡逻覆盖 | 完整巡逻一圈（所有怪物密集平台）：访问 ≥ 90% 的预定巡逻点 | 实机运行 |
| B7 | 清完判定 | 手动清空某平台后：5 秒内正确判定"清完"并移动到下一点 | 实机观察 |
| B8 | 击杀效率 | 连续自动战斗 10 分钟：每分钟击杀数 ≥ 15（估算，mobCount=6、冷却 870ms、逼近开销） | 实机运行 |
| B9 | 容错能力 | 模拟异常（手动杀死目标、导航阻塞、感知延迟）：无崩溃，状态机正确恢复 | 实机测试 |
| B10 | 接口 | `/combat/start`、`/combat/stop`、`/combat/status` 可用；`start` 需用户批准 | 调用 |
| B11 | 不回归 | M3 导航回归（seed 1009）：到达 ≥ 14/15、边首试 ≥ 90%；M4 感知不受影响 | 实机运行 |
| B12 | 文档 | FINDINGS 从 F63 起有记录；`docs/archive/2026-10-stages/M5_REPORT.md` 完整；配置项都有注释 | 阅读 |

## 5. 重要约束与注意事项

### 5.1 不改动已验收模块
- **M3 motion/topology**：只调用接口（`walk_to_x`、`navigate_to_platform`、`find_path`），不修改实现
- **M4 perception**：只读取 `/perception` 接口，不修改检测器、跟踪器、判定框

### 5.2 感知模块内禁止按键
- M4 的 `src/perception/` 不能出现任何 `InputDriver` 调用（D5，白名单只读接口）
- M5 的战斗逻辑在 `src/combat/` 内，可以按键

### 5.3 攻击新鲜度限制
- F55：怪物死亡后约 0.5s 仍可能被判 `fresh=true`（`die1` 不刷新 `last_seen`）
- M5 需额外判断：如果连续 2 次施法目标都是同一只怪且动作为 `die1`，跳过该目标

### 5.4 mobCount 上限
- 雷电术 `mobCount=6`：一次最多命中 6 只
- 如果画面里有 10 只怪都在范围内，实际只会打中 6 只
- 目标选择时优先打"密集区域"（一次施法能打中多只），而不是"单只最近"

## 6. 已知限制与 M6 接口

M5 完成后，以下功能**不在 M5 范围内**，留给 M6：

1. **防测谎小游戏**：检测"请输入验证码"或其他防挂测试，报警并暂停战斗
2. **断线重连**：检测掉线并重新登录

**用户明确不需要的功能**（不实现）：
- 自动吃药（HP/MP 管理）
- 捡道具（地面掉落物拾取）
- 加点分配（升级后自动加点）

M5 需要在 `docs/archive/2026-10-stages/M5_REPORT.md` 最后一节"M6 接口预留"中，列出：
- M5 暴露给 M6 的接口（战斗统计、暂停战斗、恢复战斗）
- M5 预期 M6 提供的接口（防挂检测通知、掉线检测通知）

## 7. 交付方式

完成后告诉用户「M5 已完成，分支 `m5-combat`」，并附上：提交列表、`docs/archive/2026-10-stages/M5_REPORT.md` 的结论、未达标项及原因。
Claude 验收通过后负责合并到 `main` 并推送到 GitHub（`Veneno670/MapleTool`，私有仓库）。

---

**开工检查清单**：
- [ ] 在 `m5-combat` 分支工作，基线为 M4 完成后的 `main`
- [ ] 221 个测试全部通过（M4 基线）
- [ ] 桥接可用，`/perception` 接口正常返回
- [ ] M3 导航回归通过（seed 1009，15/15 到达）
- [ ] 阅读设计文档 04、05 和 DECISIONS.md

**预计里程碑**：
- 第 1-2 天：状态机框架、目标选择、测试（离线）
- 第 3-4 天：逼近算法、施法验证（实机）
- 第 5-6 天：巡逻调度、路线生成（离线 + 实机）
- 第 7 天：集成、容错、10 分钟实战测试

**估算工作量**：约 40-50 小时（含实机调试和回归测试）。

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
