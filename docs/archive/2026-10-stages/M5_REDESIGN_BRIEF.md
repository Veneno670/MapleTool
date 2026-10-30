# M5 动态调度重构：给执行 Agent 的开发说明

> 状态：历史阶段计划 / 实施与验证记录（2026-10-22 归档）。正文中的分支、授权、参数、待办与验收结论只对应当时基线，不代表当前任务或当前实机结果。当前依据见[文档索引](../../README.md)。
> 原位置：`docs/M5_REDESIGN_BRIEF.md`。历史正文保留，文件链接按新位置更新。

> 本文是任务书，规定开发方式。算法的具体内容见 `docs/archive/2026-10-stages/M5_ALGO_REDESIGN.md`（下称"设计文档"）。
> 验收和合并由本仓库的维护会话负责。执行 Agent 只开发、测试、提交到 `m5-combat`，**不推送，也不合并**。

## 1. 背景和目标

M5 主流程已经跑通，但第十一轮实测只有 5.20 击杀/分钟，B8 要求 ≥15。问题出在调度层：

- 50% 的时间在巡逻移动，26% 在空等；
- 80% 的可见怪物被同平台过滤丢掉；
- 导航耗时被低估了 1.77 倍。

本轮把"静态出生区环形巡逻"替换为"动态工作点调度 + 清怪债务约束 + 跨层双清 + 逐跳可中断导航 + 耗时在线校准"。完整诊断见设计文档 §1、§2。

最终目标：

- B8 达到 ≥15 只/分钟，或者用 Phase 0 的数据证明这张图的怪物供给上限低于 15。
- 新 B6：每个出生点的最大清空间隔 ≤ `max_uncleared_s`+30 秒。
- 原有的 B1–B5、B7、B9–B11 不回退。

## 2. 开工前必读（按顺序）

| 文件 | 重点 |
|---|---|
| `docs/archive/2026-10-stages/M5_ALGO_REDESIGN.md` | **全文**。§3 是架构，§6 是任务表，§8 是已确定的决策 |
| `docs/archive/2026-10-stages/M5_REPORT.md` | 第十一轮、第十轮记录，以及"计划适配与限制" |
| `docs/archive/2026-10-stages/M5_PLAN.md` | §2 工作方式，§4 验收标准，§5 约束 |
| `src/combat/loop.py`、`patrol.py`、`fsm.py`、`targeting.py`、`approach.py` | 现有调度、过滤和仲裁逻辑。设计文档 §2 标注了具体行号 |
| `.runtime/combat/20261011-144450-live/redesign-analysis/*.py` | 诊断脚本。设计文档里的数字都由它们产生，复用时以此为准 |

**规格优先级：** 设计文档高于 `M5_PLAN.md` §3.5（静态路线、5 秒清完、平台过滤）。其余部分仍以 `M5_PLAN.md` 为准，包括 6 状态 FSM、5Hz、870ms 冷却、安全保护和验收口径。设计文档 §8 的三项决策用户已经确认，不要重新讨论。

## 3. 工作规则（硬性）

1. **工作位置：**
   - 只在 `C:\Users\49703\Documents\Claude\MapleTool` 的 `m5-combat` 分支上工作。
   - 不要切换分支，不要建 worktree，不要 `git stash`、`git reset`、`git checkout -- <文件>`。以前有过切分支导致提交落到 main 的事故。
   - 不要推送，也不要合并 main。
2. **不改已验收模块：** `src/motion/`、`src/topology/`、`src/perception/` 一律不改。每次提交前确认：
   ```
   git diff d3c2f05 --stat -- src/motion src/topology src/perception
   ```
   输出必须为空。`config/default.yaml` 中 `physics.*`、`motion.*`、`topology.*` 下的已有键也不改。
3. **先写测试：** 每项行为先写失败测试，确认它真的失败，再实现。提交信息或报告里写明"RED→GREEN"的用例名。
4. **完整测试：** 每次提交前运行
   ```
   .venv/Scripts/python.exe -m pytest -q
   ```
   基线是 **402 passed**（13c9e6d），只能增加，不能减少或跳过。现有 `full_spawn`/`platform` 模式的测试必须保持通过，不能为了新模式去改旧断言。
5. **不新增依赖。** numpy、yaml 等已有库可以用。
6. **只提交自己负责的文件：** 用 `git add <具体路径>`，禁止 `git add -A` 或 `git add .`。可能有其他 Agent 同时在这个工作目录里工作。
7. **大数据** 放 `.runtime/`；测试 fixture 每个 <300KB。
8. **注释和配置说明用中文**，风格与 `src/combat/` 现有代码一致：注释简短，写清阈值的来源。
9. **实测结论要诚实：**
   - 合成测试、离线仿真不能当实机证据。
   - 不缩短门限、不改统计口径去凑达标。
   - 失败数据保留，并如实报告。

## 4. 实施顺序和分工

```
S0 脚手架 ──► T0 埋点/审计 ─┐
          ├─► T1 视野/记忆 ─┼─► T4 调度器 ─┐
          ├─► T2 工作点/拴绳 ┤              ├─► T6 集成 ──► T8(可选) ──► 独立审查 ──► 实机 Phase 0 ──► Phase 1
          └─► T3 耗时模型 ──┴─► T5 逐跳 Travel ┘
```

| 任务 | 负责文件（独占） | 依赖 |
|---|---|---|
| **S0 脚手架** | `config/default.yaml` | 无，必须最先做 |
| T0 埋点与审计 | `scripts/combat_audit.py`、`scripts/combat_monitor.py`，以及 `loop.py` 中**仅限埋点**的修改 | S0 |
| T1 视野与记忆 | `src/combat/view.py`、`src/combat/memory.py`、`tests/test_combat_view.py`、`tests/test_combat_memory.py` | S0 |
| T2 工作点与拴绳 | `src/combat/sites.py`、`tests/test_combat_sites.py`，以及 `loop.py` 中 `combat_view` 过滤函数的抽取 | S0 |
| T3 耗时模型 | `src/combat/costs.py`、`tests/test_combat_costs.py` | S0 |
| T4 调度器 | `src/combat/scheduler.py`、`tests/test_combat_scheduler.py` | T1、T3 |
| T5 逐跳 Travel | `src/combat/travel.py`、`tests/test_combat_travel.py` | T3 |
| T6 集成 | `src/combat/loop.py`、`src/combat/patrol.py`、`tests/test_combat_dynamic.py`；最后把 `patrol.mode` 改为 `dynamic` | T0–T5 |
| T7 离线仿真（建议） | `scripts/combat_sim.py` | T4 |
| T8 覆盖最大站位（可选） | `src/combat/approach.py` | T2、T6 |

**S0 脚手架的内容：**

- 把设计文档 §4 的全部配置键加入 `config/default.yaml`，并配上中文注释。
- `patrol.mode` **先设为 `full_spawn`**，保证行为不变；T6 完成集成后才改为 `dynamic`。
- 现有的 `patrol.full_spawn_route` 保留，`mode` 优先：`mode=full_spawn` 等价于原来的 `full_spawn_route=true`，`mode=platform` 等价于 `false`。
- 402 个测试仍然通过，然后提交。

**关于 `loop.py` 的修改冲突：** T0、T2 只做小范围抽取或插桩，提交后由 T6 统一改写调度分支。如果是串行执行，就按 S0→T0→T1→T2→T3→T4→T5→T6 的顺序依次做。

## 5. 模块接口约定

并行开发必须遵守以下签名。需要调整时，在本文 §5 追加修订并说明原因，不要私下改动。所有时间都是 `time.perf_counter()` 的秒数，由调用方注入，模块内部不读时钟。所有坐标都是世界坐标（px）。

```python
# sites.py —— 出生点 ID = map.json 中 life 按原顺序过滤 type=='m' 后的序号（0..44）
@dataclass(frozen=True)
class SpawnPoint:
    id: int; platform_id: int; x: float; cy: float
    zone: tuple[float, float]          # life 的 rx0..rx1（怪物游走范围）
@dataclass(frozen=True)
class WorkSite:
    id: int; platform_id: int; anchor_x: float
    window: tuple[float, float]        # 拴绳窗口，已与平台安全区相交
    hittable: frozenset[int]           # 窗口内某个站位的技能框能打到的出生点 ID（可跨层）
def load_spawns(map_doc, graph, cfg) -> list[SpawnPoint]: ...
def build_sites(spawns, graph, cfg, cache_path=None) -> list[WorkSite]: ...
def leash_filter(mobs, site, graph, cfg) -> list[dict]: ...   # 设计文档 §3.4 的放行规则

# view.py
@dataclass(frozen=True)
class ViewRect:
    x0: float; x1: float; y0: float; y1: float
def view_rect(perception, cfg) -> ViewRect | None: ...        # player.found 为假时返回 None
def visible_fraction(lo, hi, surface_y, rect, cfg) -> float: ...

# memory.py
class MobMemory:
    def __init__(self, spawns, sites, graph, cfg, start: float): ...
    def observe(self, perception, rect: ViewRect | None, now: float) -> None: ...
    def on_kill(self, track_id: int, world: tuple[float, float], now: float) -> None: ...
    def expected(self, site_id: int, t: float) -> float: ...
    def debt_age(self, spawn_id: int, now: float) -> float: ...
    def site_clear(self, site_id: int, now: float) -> bool: ...  # 设计文档 §3.5

# costs.py
class CostModel:
    def __init__(self, graph, cfg, path=None, signature: str = ''): ...
    def predict_leg(self, pid: int, x: float, goal_pid: int, goal_x: float) -> float | None: ...
    def predict_hop(self, action: str | None, walk_px: float, edge_id: int | None = None) -> float: ...
    def record_hop(self, action: str | None, edge_id: int | None, predicted: float,
                   actual: float, ok: bool) -> None: ...
    def save(self) -> None: ...                                  # 原子写入，键为拓扑签名

# scheduler.py
@dataclass(frozen=True)
class Decision:
    site_id: int | None; reason: str   # utility / debt / camp / failure / all_sites_unreachable
class SiteScheduler:
    def __init__(self, sites, cfg): ...
    def select_next(self, memory, costs, pose: dict, current_site: int | None, now: float) -> Decision: ...
    def on_nav_failure(self, site_id: int, now: float) -> None: ...
    def on_arrived(self, site_id: int, now: float) -> None: ...

# travel.py —— 只生成 CombatAction，不直接调用 M3；由 loop 的动作线程执行
class Travel:
    def __init__(self, graph, costs, cfg): ...
    def start(self, site, pose: dict, now: float) -> None: ...
    def next_action(self, pose: dict, now: float): ...           # -> CombatAction | None
    def can_interrupt(self, pose: dict, active_keys: set) -> bool: ...
    def on_hop_result(self, result: dict, now: float) -> None: ...
    def suspend(self, now: float) -> None: ...                   # 顺路施法打断，不计失败
    def resume(self, pose: dict, now: float) -> None: ...
    @property
    def done(self) -> bool: ...
```

可以复用现有的 `live_mobs`、`mob_platform`、`coverage_at`、`can_attack`、`rope_safe_positions`、`find_path`、`landing_x`、`CombatAction`、`CombatEvent`，不要重复实现。

### §5 接口修订（实施记录，2026-10-11）

- `Travel` 增加 `stop(now)`（停止后不可resume）、`elapsed_move_s(now)` 和只读hop/预算/失败字段用于主循环及遥测。suspend/resume只用于可恢复的顺路施法，急停不能借此恢复。
- `ViewRect` 在四必需字段后追加可选 `occlusions: tuple = ()`，承载同帧世界坐标 UI/身体遮挡；原四参构造兼容。完整空区观测须扣掉盲区。
- `WorkSite` 在原五字段之后追加可选 `hittable_platforms: frozenset[int] = frozenset()`。原因：`leash_filter(mobs, site, graph, cfg)` 没有出生点表，拓扑 graph 也没有 life 数据，单凭 `hittable` 的出生 ID 无法判断邻层平台归属。构建/缓存阶段显式填写该集合，实时过滤仍须用实际 `world_bbox` 确认窗口内某站位可打；保持原五参数构造兼容，不使用隐式全局登记、不修改 graph。
- R1出生身份修订：`SpawnPoint`末尾追加`mob_id: str | None = None`，从life.id保存原七位字符串，旧五参构造兼容、未知类型不缩小候选；site缓存版本升6。`MobMemory.spawn_candidates(platform_id, x, mob_id=None) -> frozenset[int]`为只读候选接口；`on_kill(track_id, world, now, mob_id=None)`末尾追加可选死亡种类，原三参调用兼容，用于拒绝与最近活体/出生种类冲突的死亡。时间仍由调用方注入，身份/歧义事件通过既有events队列由loop记录；没有改loop/scheduler、M3/M4或保护配置。具体连续段/失效/死亡关联规则见M5_SPAWN_DEBT_REVISION.md实施记录。

### 三锚点接口修订（2026-10-11 用户确认）

新模块`src/combat/triangle.py`提供`build_triangle_route(spawns, sites, graph, cfg, costs) -> TriangleRoute`、`build_service_sites(spawns, base_sites, graph, cfg) -> list[WorkSite]`及`ThreeAnchorScheduler(sites, cfg, route)`；仍使用原`select_next(memory,costs,pose,current_site,now)`、`on_arrived(site_id,now)`、`on_nav_failure(site_id,now)`。时间由调用方注入，编号沿用life mob顺序，坐标仍为世界坐标，模块不控制游戏。

`TriangleRoute`为不可变记录：anchor_ids（三个site ID）、covered（静态出生ID集合）、predicted_move_s、legs（RouteLeg）、required_count、spawn_count。RouteLeg保存source/target site ID、covered、predicted_s和edge_count。服务候选可以多于三个，但只有anchor_ids形成固定主环；新增候选仅临时补巡，不增加第四循环锚点。

`ConsoleCore.start_combat(approved=False,strategy=None)`及`CombatLoop.start_session(approved=False,strategy=None)`末尾追加可选参数；桥接仅在正文带strategy时传入，CLI追加`--strategy dynamic|three_anchor`。None保留原模式，three_anchor要求原dynamic执行器，运行中不切策略；批准、允许控制、前台和锁仍遵守旧接口。status追加strategy/three_anchor、真实45点债务仍原字段。selection_serial使同site ID新访问重新获得真实到达回调，不复用上次到达时间。

完整规则/偏离见M5_THREE_ANCHOR_PROPOSAL§7；75%静态覆盖不是B6实机验收，原Phase 0及全部出生清债规则不变。

## 6. 各任务的离线验收

以设计文档 §6 任务表为准。另外补充以下四条：

- **T1：** 用第十一轮 `snapshots.jsonl` 回放，输出每个出生点的"确认清空"次数和平均确认耗时，写入 `.runtime/combat/redesign-t1-replay.json`。如果某个出生点从未被确认清空，要在报告里给出原因：是视野达不到，还是参数过严。
- **T2：** leash=400 时 site 数量在 14±1 以内，覆盖全部 45 个出生点；结果与 `redesign-analysis/cover.py` 一致，差异要写明原因。
- **T3：** 对第十一轮 42 段未超时的导航腿，使用先验参数时平均绝对误差 ≤2.0 秒，中位比值落在 0.85–1.2。
- **T6：** 用合成回放覆盖以下场景：
  - 第十一轮 P50 追逐偏离锚点 1500px 的场景，新逻辑偏离 ≤480px；
  - 出现欠债时强制去清债，清债途中顺路施法后继续原路线；
  - 跨层击杀能清掉邻层出生点的债务；
  - 全部 site 失败冷却时原地留守，不停止；
  - 沿路有怪进入范围且冷却就绪时，B4 响应在 ≤1 个决策周期加线程回收时间内派发施法。

## 7. 实机测试流程

- 改了 `src/` 之后，**必须请用户重启管理员控制台**，否则新代码不会生效。Agent 自己不能启动游戏或控制台。
- 游戏地图 103010000，用户勾选"允许控制"，游戏保持前台。先只读检查：
  ```
  .venv/Scripts/python.exe scripts/bridge.py perception
  .venv/Scripts/python.exe scripts/bridge.py combat-status
  ```
- 用户已授权本任务的战斗验证。启动命令仍需显式带批准参数，命令见 `M5_REPORT.md` 的"实机操作及证据保存"。每轮开始前告诉用户本轮的目的和预计时长。
- **顺序：** 先做 Phase 0（设计文档 §7：供给上限和名额机制试验），根据结果标定 `respawn_tau_s` 和 `max_uncleared_s` 并提交，然后做 Phase 1（600 秒正式运行）。不要跳过 Phase 0 直接做 Phase 1。
- 每轮运行目录保存方式与第十一轮相同：状态、HUD、ROI JPEG 不超过 128MiB，加事件日志。运行结束后用 `scripts/combat_audit.py` 生成审计 JSON，再写结论。
- 急停用 `/stop`、控制台按钮，或取消"允许控制"。在监控里按 Ctrl+C 只会结束监控，不会停止战斗。

## 8. 记录和报告

- `docs/archive/2026-10-stages/M5_REPORT.md`：新增"第十二轮起：动态调度重构"一节，**不删改历史段落**。只更新文件开头的"当前结论"和验收表里有新证据的行。
- `docs/reports/FINDINGS.md`：从 **F120** 开始编号，按现有格式写"发现 / 处理"。
- `docs/archive/2026-10-stages/M5_IMPLEMENTATION.md`：在验证记录里追加每个任务的提交号、RED→GREEN 用例和完整测试结果。
- 设计和实际实现之间的任何偏离，都写进设计文档末尾新增的"实施偏离记录"，说明原因和证据。

## 9. 交付方式

每个任务完成后，向用户报告以下内容：

- 提交号；
- 新增测试数和完整测试结果，例如"402→4xx passed"；
- M3/M4 源码 diff 是否为空；
- 未完成或待实机验证的项目。

全部任务完成后：

- 由独立 Agent 做只读代码审查，范围是 S0 到 T6 的提交；
- 修复审查中的 Important 级问题；
- 然后请用户重启控制台，开始实机测试。

最终告诉用户"M5 动态调度重构离线完成，分支 `m5-combat`"，附上提交列表和待验收项，由维护会话负责验收和合并。

## 10. 常见陷阱

- 不要在 `MobMemory` 或 `SiteScheduler` 里调用 M3 或按键，它们必须是可以离线回放的纯状态和纯函数。
- "看到活怪但没打掉"**不算**清空；"到达锚点"也**不算**清空（设计文档 §3.3、§8）。
- 跨层双清只能**放行**邻层怪参与选目标。施法前的判断仍然只看同帧的 `in_range` 加落地门控，不能用记忆或模型去施法。
- 冷却中移动的规则：旧代码的 `combat_busy` 规定冷却中不启动移动，但设计文档 §3.6 要求顺路施法后在冷却期间立即恢复 Leg，两者冲突。**以设计文档为准**：在 `mode=dynamic` 下，Travel 可以在冷却中移动，施法仍须等冷却结束；旧模式的行为不变，并由测试锁定。
- `CostModel` 只在 M5 内校准，不改 `physics.cost_*`。
- 怪框尺寸 62×51 是第十一轮的中位数，只用于离线计算 `hittable`。实时判定一律用 M4 给出的 `world_bbox`。

### §5 用户批准的三点导航预算接口修订（2026-10-11）

Travel构造末尾增加可选keyword-only navigation_timeout_s=None。默认None沿用原单跳预测公式；loop仅在显式three_anchor试验注入既有combat.stuck_timeout_s（当前30秒）。中间navigate预算min(该上限,原Leg剩余移动时间)，最终walk仍原公式，初始Leg总预算及暂停/恢复计时不改。时间仍外部传入，不改M3/M4或其配置，不增加默认模式行为。用户批准理由与实机样本见M5_ALGO_REDESIGN实施偏离记录和M5_REPORT追加；必须先重载短测，不能用预算回放宣称导航成功率或清债通过。
