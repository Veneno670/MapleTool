# M5 收尾与扫荡算法通用化：开发文档（交给执行 Agent）

日期：2026-10-12。基线：`m5-combat` @ d7f8737（已推送）。
本文规定 M5 剩余工作与"扫荡策略通用化"六项的算法、接口、测试与验收。背景数据见 `docs/M5_SWEEP_PROPOSAL.md` §7–§8、`docs/M5_REPORT.md` 末尾 E1–E5 记录。

---

## 0. 现状一句话

`--strategy sweep`（蛇形扫荡 + 边走边打）在 103010000 上完整 600 秒运行稳定：E5 为 10.1 只/分钟，其中主环 11.9 只/分钟、塔楼补环 5.4 只/分钟；开局怪物满员时可达 15–19 只/分钟。B8（≥15 只/分钟）仍未达标。

离线对另外 7 张地图生成路线，暴露三类问题：骨干选择固定、跨地图成本不准、拓扑出现单向或孤立分组。本轮目标分两部分：

- (a) 本图把补环改成按需触发，冲击 B8；
- (b) 让路线生成和执行可以用在任意刷怪地图。

---

## 1. 工作规则（硬性，沿用 `M5_REDESIGN_BRIEF.md` §3）

1. 只在 `C:\Users\49703\Documents\Claude\MapleTool` 的 `m5-combat` 分支开发。不要切换分支，不要建 worktree，不要 reset、stash；未经用户明确要求不要推送。
2. `src/motion/`、`src/topology/`、`src/perception/` 不改；`config` 中的 `physics.*`、`motion.*`、`topology.*` 不改。每次提交前确认 `git diff d3c2f05 --stat -- src/motion src/topology src/perception` 为空。
3. 每项行为先写失败测试，再实现。完整测试 `.venv/Scripts/python.exe -m pytest -q -p no:logging` 当前基线 **669 passed**，只增不减。
4. 只用 `git add <具体文件>` 提交自己负责的文件。注释和配置说明用中文，风格与 `src/combat/sweep.py` 一致。
5. 新策略和新行为必须能由配置关闭，并且 `strategy=sweep` 保留现有行为作为对照。默认的 `dynamic`/`three_anchor` 行为不变。
6. 实机必须由用户重启管理员控制台加载新代码。启动前做只读预检（`bridge.py status/perception/combat-status`）。采集用 `.runtime/combat/sweep_live_trial.py`（每个新阶段在 `--phase` 选项中加入名称）。
7. 实测结论：击杀以"估算死亡且距本角色上次施法 ≤2.5 秒"计；离线和合成结果不能当实机证据；不缩短门限，不改统计口径。

---

## 2. 关键代码地图（现状）

| 文件 | 作用 |
|---|---|
| `src/combat/sweep.py` | 路线生成：`_ends`、`_platform_points`、`_static_spawns`、`_cost`（按动作类型加执行开销）、`_insert_spurs`、`_tower_order`、`build_sweep_route`；执行状态 `SweepRoute`（`main`/`tower`/`phase`/`laps`/`tower_runs`/`skip`/`next_action`/`status`） |
| `src/combat/loop.py` | `_sweep_tick`（边走边打、斜坡停打、派发）、`_sweep_cast`、`_sweep_result`（M3 walk 成功即到点；塔楼失败跳点）、`_sweep_unstick`（受阻补跳）、`_sweep_arrived`、`_sweep_skip_tower`；`start_session(strategy='sweep')` |
| `src/combat/costs.py` | `CostModel`：按动作类型和单边做 EWMA 在线校准，持久化到 `.runtime/combat/nav_costs.json`（目前只被 dynamic 使用） |
| `src/combat/memory.py` | `MobMemory`：视野内观测、按出生点统计 `debt_age`，以及 `expected()` 刷新模型（目前只被 dynamic 使用） |
| `config/default.yaml` | `sweep:` 段（prewalk、max_stop、nav_timeout、spur、tower、unstick、edge_overhead） |
| `.runtime/map-eval/eval_sweep_maps.py` | 离线读取游戏 Bundle 生成路线并评估（不进仓库，可复用为验收工具） |

---

## 3. 通用化六项（G1–G6）

### G1 骨干与补环的通用生成（必须）

**问题**：骨干固定取"出生点最多的两台"，并假设它们可以互相到达。101010100 和 102010000 因单向/孤立直接报错；100040000（22 个小平台）主环只覆盖 9/39。

**算法**：新函数 `build_sweep_plan(spawns, graph, cfg, cost) -> SweepPlan`，取代 `build_sweep_route` 内部逻辑，接口保持兼容。

1. **单元（unit）**：每个出生平台 p 生成一个横扫单元 `U_p = _platform_points(p)`，即 1 个或 2 个点。单元收益 `w_p` 为 p 上安全地面能打到的出生点数（用 `_static_spawns` 的技能框判定，可跨层）。单元内部成本 `c_p` 为单元各点之间的步行成本。
2. **可达分组**：在拓扑有向图上求出生平台之间的强连通分组（Tarjan 或两次可达性；节点为全部平台、边为 `graph.edges`，只保留出生平台的分组归属）。每组的总收益为 `W_k = Σ w_p`。
   - 选 `W_k` 最大的组作为工作组。其余组写入 `plan.unreachable_groups`，包含平台、出生点数和"缺失方向"（a→b 可达但 b→a 不可达）。启动时记录 `sweep_unreachable_group` 事件；status 中也要能看到。
   - 不允许因为存在其他分组就报错停止，除非工作组为空（报 `no_reachable_spawn_group`）。
3. **主环构造（收益/成本插入法，即带奖励的 TSP 贪心）**：
   ```
   ring ← [U_s]，其中 s = argmax_p w_p / max(c_p, ε)（组内最"密"的单元）
   loop:
       对每个未入环单元 u、每个插入位置 i、u 的两种方向：
           Δcost = cost(ring[i]→u.first) + c_u + cost(u.last→ring[i+1]) − cost(ring[i]→ring[i+1])
           ratio_u = w_u / Δcost
       取 ratio 最大者 u*；令 R = Σw(ring) / T(ring)（当前环的出生点/秒）
       若 ratio_u* ≥ λ_main · R：插入，继续
       否则停止
   ```
   - 其中 `T(ring)` 用 G2 的成本函数计算闭环时间；`λ_main` 为配置 `sweep.main_insert_ratio`（默认 1.0，即只插入不拉低环平均效率的单元）。
   - 单平台组的环就是该平台的两端往返。组内只有一个单元且只有一个点时，环为单点，执行时原地守点。
4. **补环构造**：对未入主环的单元，从主环末点出发按 G2 成本做最近邻串联，终点回主环首点。然后循环剔除"单位收益额外成本"最高的单元，直到所有单元 `Δcost/w ≤ sweep.tower_max_s_per_spawn`。被剔除的写入 `plan.dropped`。保留现有 `_tower_order` 的剔除语义。
5. **2-opt 改进（可选，二期）**：对主环点序做 2-opt，目标为最小化 `T(ring)`，只在单元之间交换，不拆分单元。
6. **输出**：`SweepPlan(main, tower, w_main, w_total, T_main, T_tower, unreachable_groups, dropped, signature)`。由 `SweepRoute` 消费，`SweepRoute.status()` 增加 `unreachable_groups` 与 `dropped`。

**配置**：`sweep.main_insert_ratio: 1.0`。原有 `spur_max_s_per_spawn` 在新算法中不再使用，保留键以兼容旧对照（或通过 `sweep.backbone: legacy|ratio` 切换，默认 `ratio`）。

**测试**：
- 合成图：单向边 A→B，验证两组正确拆分、选总收益大的组；孤立平台进入 `unreachable_groups`。
- 合成"长平台 + 远处单点"：远点因拉低平均效率而不入主环，进入补环或被剔除。
- 真实 103010000：主环包含 P50、P39，`w_total ≥ 44`。
- 回放 7 张图（G6 的离线工具）：101010100、102010000 不再报错，并给出 unreachable_groups；100040000 主环静态覆盖 ≥ 当前的 9。

### G2 成本按地图在线校准（必须）

**问题**：`sweep.edge_overhead_s`（跳 3 秒、下跳 1 秒）来自本图、本角色的拟合，不适合其他地图或角色。`CostModel` 已经存在，但 sweep 没有使用。

**算法**：
1. sweep 会话启动时创建 `CostModel(graph, cfg, runtime/costs.file, signature=map_id)`，与 dynamic 共用缓存文件，签名已包含拓扑。
2. 用 `cost(a, b) = CostModel.predict_leg(a.pid, a.x, b.pid, b.x)` 取代 `sweep._cost`。`predict_leg` 已按动作先验加单边修正，`costs.prior` 的值与 `edge_overhead_s` 一致（jump 3.1、down_jump/walk_off 1.0、climb_extra 2.0、leg 1.0）。`sweep.edge_overhead_s` 改为仅在没有 CostModel 的离线评估中使用。
3. **在线学习**：每次 sweep 的 navigate 回收时，用 `result['motion_steps']`（M3 返回的每步 `edge`、`action`、`elapsed`、`ok`）调用 `CostModel.record_hop(action, edge_id, predicted, actual=elapsed, ok)`。predicted 用 `predict_hop(action, walk_px, edge_id)`；walk_px 取该步起跳前的步行距离，算不出时用 0。walk 动作用 `record_hop(None, None, predicted, actual, ok)`。会话停止时 `costs.save()`。
4. **路线重建**：路线在启动时生成（G6 缓存）。当某条边的修正样本数达到 `costs.rebuild_min_samples`（默认 3），且整环预测变化超过 `sweep.rebuild_threshold`（默认 15%）时，在**下一圈开始时**重建主环和补环（不在圈中途改动）；记录 `sweep_route_rebuilt` 事件，内容含新旧 `T_main`。
5. **新图冷启动**：首次运行该图（缓存无签名）时，前 `sweep.calibration_laps`（默认 1）圈只走主环，不触发补环，用于积累样本。

**测试**：record_hop 调用参数正确（来自 motion_steps）；缓存签名隔离；重建只在圈边界发生；校准圈内不触发补环。

**验收**：对本图第十一轮的 42 段导航和 E2–E5 的 navigate 记录回放，`predict_leg` 的中位比值在 0.85–1.2 之间。

### G3 补环按积怪自适应触发（必须，决定本图 B8）

**问题**：固定每 N 圈触发补环两头为难。N=3 时积怪约 9 只，导致 M4 失效；N=1 时击杀率被拉低到约 11；E5 每次补环 85 秒只换来约 7 只。

**算法**：在 sweep 中启用轻量的 `MobMemory`，只用它的观测与 `debt_age`，不使用 dynamic 的工作点和调度。补环决策只在主环圈边界进行：
```
B  = 补环覆盖的出生点集合
A  = Σ_{p∈B} min(1, P_live(p, now))          # 补环区估计活怪数
     P_live(p,t) = 1 − exp(−debt_age(p,t)/τ)    # τ = spawn.respawn_tau_s
r_main = 最近 sweep.rate_window_laps 圈主环击杀率（只/秒）
gain   = A − r_main · T_tower                   # 去补环多打的怪 − 留在主环本可打的怪
crowd  = 视野内补环区最近一次观测活怪数
触发补环 iff  gain > 0
         or  crowd ≥ sweep.tower_crowd_trigger        （防拥挤，默认 5）
         or  max_{p∈B} debt_age(p) ≥ sweep.tower_max_age_s （名额兜底，默认 300）
```

- `τ` 通过实测拟合（见 §4 M5-R2）；未标定时使用配置默认值，并在 status 中标记 `tau_calibrated=false`。
- 名额机制的效果用实测验证：比较补环后两圈主环击杀率与补环前两圈。数据写入 `tower_effect` 事件，作为 E 系列报告的固定统计项。
- 当补环区有活怪而角色在主环看不到时，`debt_age` 不会被清零，这是正确行为，因为没有清掉。
- 保留 `tower_every_laps` 作为对照模式：`sweep.tower_trigger: adaptive|laps`，默认 `adaptive`。

**测试**：
- 合成场景 A 大、r_main 小时触发，A 小时不触发；
- crowd 阈值优先；
- age 兜底；
- 只在圈边界判定；
- 校准圈内不触发（G2）。

**验收**：本图 600 秒运行，整体 ≥15 只/分钟为 B8 目标；同时报告补环次数、每次补环击杀数、`tower_effect`。

### G4 职业与技能通用（换角色时必须）

**问题**：边走边打依赖雷电术，它 `needs_facing=false`，判定框左右对称。方向性技能只能打朝向前方的怪。

**算法**：
1. 技能配置补充 `facing_box`：`needs_facing=true` 时，判定框只取朝向一侧 `[0, rb.x]`（朝右）或 `[lt.x, 0]`（朝左），与现有 `skills.<name>.range` 一致。
2. 行走施法条件改为：存在 in_range 的怪，且它位于当前**行进方向**一侧（左右由 `driver.active` 中按住的方向键判断）。怪在身后时不施法，继续前进；掉头后自然会打到。站定施法时（walk 结束、停下施法）先按现有 `CastController` 的 facing 逻辑转向。
3. 端点掉头补打：在扫荡段端点，如果背后 `rb.x` 范围内有怪，先转向施法一次（受冷却约束），再出发。
4. 静态覆盖 `_static_spawns` 与 G1 的单元收益，按"往返两个方向都会经过"计算：双向扫荡段可以打到两侧；单向通过的段（例如补环中的单程平台）只计行进方向一侧。
5. 技能名不要写死 `thunderbolt`：sweep 读取 `combat.skill`（新增键，默认 `thunderbolt`）。

**测试**：needs_facing=true 时身后怪不触发行走施法；端点掉头补打；needs_facing=false 时行为与现在一致（现有 21 项 sweep 测试保持通过）。

### G5 地图风险点记录与规避（建议）

**问题**：名牌遮挡点（E3 中 P16 x=-2018）、未建模的小台阶（E4 中 P39 上方）、拥挤导致的 M4 失效（E3 重测），换地图后同样会出现。

**算法**：
1. 风险事件：`player_occlusion_recovery`、`sweep_unstick_jump`、感知失效持续超过 1 秒（M4 `player.found=false` 但 M3 Pose 有效）、`perception_timeout`。记录到 `.runtime/combat/map_hazards/<map_id>.json`，每条包含平台、x、类型、时间和计数。同一平台 ±40px 的事件合并成一个簇。
2. 生成路线时（G1），若某个路线点距离风险簇 < `sweep.hazard_clear_px`（默认 60），把该点沿平台向簇的反方向平移到安全距离外，仍需满足 `rope_safe_positions` 和平台边距。平移后如果该点承担的出生点不再可打，就保留原点，并在 status 中标记 `hazard_unavoidable`。
3. 补跳簇（未建模台阶）：路线生成时为经过该簇的扫荡段预先插入"跳跃通过"标记。执行时到达簇前 30px，若方向键按住且定位停滞 0.3 秒即补跳，不再等待 1.5 秒。
4. 报告：`status.sweep.hazards`（前 10 个簇），以及离线工具输出"建议提交 M3 补拓扑"的清单，包括台阶的 footholds id（可从 map.json 用 fh 区间反查）。

**测试**：风险簇合并；路线点平移；不可避免时标记；无风险文件时与现在一致。

### G6 路线离线预生成与缓存（工程）

**问题**：路线生成最长约 3 秒（103000101），在会话锁内执行，会阻塞首个决策周期，E3–E5 中都出现了 2.2–2.4 秒的 `tick_overrun`。

**算法**：
1. `src/combat/sweep.py` 增加 `plan_signature(map_doc, graph, cfg, costs_digest, hazards_digest)`，签名包含地图、拓扑、sweep/skills/motion 配置、技能、成本表摘要和风险摘要。缓存写入 `.runtime/combat/sweep_plans/<map_id>-<sig[:12]>.json`，原子写入。
2. 新增 CLI `scripts/sweep_plan.py <map_id> [--rebuild] [--report]`：只读生成或刷新缓存，并输出覆盖、预测圈时、unreachable_groups、dropped、hazards。该脚本与 `.runtime/map-eval/eval_sweep_maps.py` 合并：支持 `--from-bundle`，直接读游戏 Bundle 评估没有导入的地图。
3. `start_session(strategy='sweep')` 先读缓存；未命中时**在锁外**生成，然后在锁内原子装载。生成期间 `start_session` 返回"preparing"并且不发键，或者同步生成但不持锁。确保首个 tick 不超过 200ms。
4. G2 的圈边界重建同样在后台线程生成，完成后在下一圈边界替换。

**测试**：缓存命中、签名变化即失效、锁外生成（用假时钟断言持锁时长）、损坏的缓存文件自动重建。

---

## 4. M5 剩余计划（验收项）

| 编号 | 内容 | 依赖 | 完成标准 |
|---|---|---|---|
| M5-R1 | 实现 G1、G2、G3、G6 | — | 离线测试全部通过；7 图离线评估通过 §3 中的条件 |
| M5-R2 | **刷新与名额标定（Phase 0 收尾）** | G3 | 本图做两段受控 300 秒：①只走主环，不走补环；②每圈走补环。记录补环区与主环区的可见活怪数和击杀率，拟合 `respawn_tau_s`，并给出名额机制是否成立的结论（主环击杀率在补环后是否显著回升）。结果写入 `.runtime/combat/phase0-supply.json` 和报告 |
| M5-R3 | **B8 正式验收** | R1、R2 | 无人频道，`strategy=sweep`，600 秒 ≥15 只/分钟（按 §1 第 7 条计数）。连续两轮，至少一轮达标，另一轮 ≥13；同时报告逐分钟击杀、主环/补环分段速率和施法 MP 匹配率 |
| M5-R4 | **B4 响应** | R3 数据 | 用 R3 录像统计"怪物进入 in_range 且冷却就绪"到按键的延迟：行走中 ≤1 决策周期 + 50ms，站定/停下 ≤1 秒。逐段复核超过 1 秒的片段并分类（落地确认、导航中、绳上） |
| M5-R5 | **B6 新口径** | G3 | 报告所有出生点（扣除 dropped/unreachable 并列明）的最大清空间隔。sweep 中清空的判定沿用 `MobMemory` 的死亡关联和完整观测规则 |
| M5-R6 | **B3/B7/B9 补测** | — | B3：P39 五个起点逼近（可用 sweep 的单点模式）；B7：清完到转移 ≤5 秒（sweep 端点不等待，记录实测值）；B9：人为遮挡或阻塞 1 次，确认恢复或安全停止 |
| M5-R7 | **B11 性能** | G6 | 600 秒内决策循环 max ≤200ms（启动生成不计入后必须满足）；记录 M4 在拥挤场景下的处理耗时（已知风险，M4 不改，只报告） |
| M5-R8 | **G4、G5** | R1 | 离线完成即可；G4 在用户更换角色或技能时实机验证，G5 在第二张地图实机时验证 |
| M5-R9 | **第二张地图试运行** | R1、G5 | 由用户选择地图（建议 104040000，离线评估结构简单）：先跑 2 分钟校准（G2），再跑 600 秒。报告与本图同一套指标；不要求达到 15，只验证可用性与安全性 |
| M5-R10 | 收尾 | 全部 | 更新 `M5_REPORT.md` 结论与验收表、`FINDINGS.md`（从 F172 起编号）、`M5_IMPLEMENTATION.md`；独立只读审查；用户确认后合并（合并由维护会话负责） |

**建议顺序与分工**：
- 第一批并行：G6（工程）、G2（成本）、G1（骨干）。G1 依赖 G2 的成本接口，可先用 `sweep._cost` 适配层开发，G2 完成后替换。
- 第二批：G3，然后实机 R2 → R3 → R4、R5、R6、R7。
- G4、G5 可以由另一个 Agent 并行离线完成。R9 在 R3 之后进行。

---

## 5. 新增配置（`config/default.yaml` 的 `sweep:` 段，附中文注释）

```yaml
  backbone: ratio              # ratio=收益/成本插入法（G1）；legacy=出生点最多两台+支线（对照）
  main_insert_ratio: 1.0       # 单元插入主环的最低"边际出生点/秒÷环平均"比值
  rebuild_threshold: 0.15      # 在线成本使整环预测变化超过此比例时，在圈边界重建
  calibration_laps: 1          # 新地图首次运行只走主环的圈数，用于积累成本样本
  tower_trigger: adaptive      # adaptive=按积怪收益触发（G3）；laps=沿用tower_every_laps
  rate_window_laps: 2          # 主环击杀率统计窗口（圈）
  tower_crowd_trigger: 5       # 补环区可见活怪达到此值立即触发，防止拥挤导致M4失效
  tower_max_age_s: 300.0       # 补环区出生点最长未清时间兜底
  hazard_clear_px: 60          # 路线点与风险簇的最小距离（G5）
costs:
  rebuild_min_samples: 3       # 单边样本数达到后才参与重建判断
combat:
  skill: thunderbolt           # sweep使用的技能配置名（G4）
```

---

## 6. 交付与报告

每完成一项向用户报告：提交号、新增测试数和完整测试结果、M3/M4 diff 是否为空、离线评估表（7 图）、待实机项。

实机报告固定包含以下统计：时长与停止原因、施法数/估算死亡/每分钟、逐分钟表、主环和补环分段速率、补环次数和每次收益、边走边打/停下/站定施法占比、MP 匹配率、感知 FPS 最低值、`tick_overrun`、风险事件（遮挡、补跳、跳点）。
