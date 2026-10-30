> 最新规则及最高优先级导航约束见 [PATROL_BOUNDARIES.md](PATROL_BOUNDARIES.md)，与下文旧规则冲突时以最新规则为准。

# M5 增补：指定平台巡逻（单平台 / 多平台环线）开发文档

日期：2026-10-12。需求方：用户。执行方：其他 Agent。本文是需求、算法与接入点的唯一依据。

## 0. 需求原文与解读

> 玩家可以在 Render 高清图片中选择一个固定平台，然后在固定平台进行巡逻，后续再加入选择多平台巡逻。固定平台后就只需要在平台内进行左右巡逻；多平台需要自动规划从 A 到 B、再从 B 到 C、以及 C 回到 A 的路线。
>
> 后续玩家可以具体选择是全图巡逻还是固定平台巡逻还是多平台巡逻：固定平台需要选择一个固定平台，如果出现掉落到其他平台，就打开自动寻路回到原平台。多平台巡逻需要选择 2 个或者 2 个以上的平台，如果跌落到其他平台，也能自动巡逻回到选择的平台。

**三种巡逻模式（玩家启动前选择其一）：**

| 模式 | `patrol_mode` | 平台选择 | 行为 | 掉落到其他平台时 |
|---|---|---|---|---|
| 全图巡逻 | `full` | 不选 | 现有 sweep 自动规划，**完全不变** | 现有逻辑 |
| 固定平台 | `single` | 必须恰好 1 个 | 在该平台两端之间左右往返，边走边打 | 自动寻路回到该平台，继续左右巡逻 |
| 多平台 | `multi` | 2 个或以上，有顺序 | 每个平台内横扫，按 A→B→C→A 循环 | 自动寻路回到所选平台中最近的一个，从那里继续环线 |

| 阶段 | 内容 | 交付 |
|---|---|---|
| P1 固定平台 | `single` 模式 + 掉落回归 | 必须 |
| P2 多平台 | `multi` 模式 + 掉落回归 | 必须（P1 验收后做） |
| UI | 独立的测试 UI：选模式、看图、点选、预览路线、保存、可选一键启动 | 必须；不改现有控制台 `src/ui/main_window.py` 和 M7 分支 |

**不做：** 追打路线外的怪物；自动选择平台；修改 M3 导航 / M4 感知；替换现有 sweep 自动规划（自动规划保留为默认）。

## 1. 开发约束

1. 分支：从 `m5-combat`（41e8902）新开 `m5-fixed-patrol`。不要基于 `m6`，不要合并或推送；完成后交给用户验收。
2. 不修改 `src/motion/`、`src/topology/`、`src/perception/`、`src/anticheat/`。只读调用它们的接口。
3. 不改变现有 `sweep` 策略的默认行为：不带路线参数启动时，行为必须与现在逐字节一致（现有测试全部通过）。
4. 新增行为都要有配置开关或显式参数；新增阈值写入 `config/default.yaml` 并配中文注释。
5. 测试：pytest，先写失败用例再实现；离线测试不能依赖游戏或桥接。
6. 游戏操作只能通过管理员控制台 + 桥接执行；源码变更后需用户重启控制台才生效。
7. 文档：实施记录写入 `docs/reports/M5_FIXED_PATROL_REPORT.md`，新发现追加到 `docs/reports/FINDINGS.md`（沿用 F 编号）。

## 2. 关键事实（开发前已核实）

### 2.1 高清地图与世界坐标

- `scripts/import_map.py` 导入地图时会生成 `data/maps/<map_id>/scene.png`（原生 1:1 无标注场景图），并把边界写入 `map.json`：`"scene": {"file": "scene.png", "world_bounds": [left, top, right, bottom]}`。
- Render 工具（`tools/render.py`）的输出目录里有 `render-report.json`，字段 `world_bounds`、`native_size`、`scale`（必须为 1）、`output`（高清图）、`clean_scene.output`（无标注图）。
- 示例 103010000：`world_bounds=[-2920,-85,1750,2038]`，`native_size=[4670,2123]`。
- **换算（scale=1）：** `world_x = pixel_x + left`，`world_y = pixel_y + top`；反之 `pixel = world - (left, top)`。若 UI 缩放显示，先除以显示倍率再换算。
- 现状：103010000 有 `scene.png`；106000130、104040000 没有，需要运行 `python scripts/import_map.py <id>`（不加 `--no-render`）补生成，或在 UI 中直接加载 Render 工具的 `render-report.json`。UI 两种来源都要支持。

### 2.2 平台拓扑（只读）

- 加载：`src.topology.cache.load_or_build(map_dir, Physics.from_cfg(cfg["physics"]), BuildParams.from_cfg(cfg["topology"]))`，返回 `TopologyGraph`（与控制台 `src/core.py` 中的调用一致）。
- `graph.platforms: dict[int, Platform]`；`Platform.x_min / x_max / surface_y_at(x)`（坡面返回该 x 的表面 y，超出返回 None）、`segments`（foothold 线段，可直接画线）。
- `graph.ropes`（`x, y1, y2`）、`graph.edges`（`walk_off / down_jump / jump / climb_up / climb_down`，有方向）。
- 路径：`src.topology.planner.find_path(graph, start_pid, start_x, goal_pid, walk_speed, goal_x=..., penalty=...)`，返回 `Plan(steps, total_time, rope_count)` 或 None。**图是有向的**：能从 A 到 B 不代表能从 B 回 A（例如只能往下跳的平台）。
- 平台编号由拓扑构建决定，拓扑签名（`topology.json` 的 `signature`）变化后编号可能改变。

### 2.3 现有执行器可以直接复用

`src/combat/sweep/route.py::SweepRoute` 是通用的"按路线点循环"执行器：

- 构造：`SweepRoute(points, graph, cfg, transition_s, static_spawns, tower=(), total_static_spawns=None)`，`points` 为 `SweepPoint(platform_id, x)` 列表。
- `next_action(pose)`：到点即推进到下一点；同平台用连续行走（`flow_walk`，可边走边施法）；跨平台自动调用 `find_path` 导航，并已处理连续下台阶、预走、失败改道惩罚。
- 只有 1 个点时原地守点（`holding`）；2 个点时在两点间来回。最后一点之后回到第一点，即闭环。
- `start(pose)`：从当前位置选成本最低的点接入。

战斗循环 `src/combat/loop.py` 的 `strategy == 'sweep'` 分支负责边走边打、停步施法、风险点、卡住补跳、感知保护等。**因此本功能 = 用用户选择生成 `SweepRoute` 的路线点，替换自动规划；执行部分不重写。**

sweep 路线的创建位置：`CombatLoop._prepare_sweep()`（loop.py 约 1039 行）调用 `sweep_cache.load_or_build_route(...)`。

## 3. 数据格式：巡逻路线文件

保存位置：`data/maps/<map_id>/patrol_routes/<name>.json`（随仓库版本管理；该目录属于地图数据，仓库为私有）。

```json
{
  "version": 1,
  "map_id": "103010000",
  "name": "P50固定平台",
  "patrol_mode": "single",
  "topology_signature": "<topology.json 的 signature>",
  "platforms": [
    {
      "platform_id": 50,
      "pick": [-600.0, 1500.0],
      "x_range": null
    }
  ],
  "created_at": "2026-10-12T20:00:00+08:00"
}
```

| 字段 | 说明 |
|---|---|
| `patrol_mode` | `single`：`platforms` 必须恰好 1 项；`multi`：至少 2 项，按顺序 A→B→…→A 闭环。`full` 不需要路线文件（启动时不带 `route` 即为全图） |
| `platforms` | 用户点选顺序 |
| `pick` | 用户点击位置的世界坐标。拓扑签名不一致时用它重新定位平台（见 4.1），不能只信 `platform_id` |
| `x_range` | 可选 `[lo, hi]` 世界 x，限制只巡逻平台的一段；null 表示整个平台 |

加载时校验：`map_id` 与当前地图一致；`patrol_mode` 与平台数量相符；同一平台不能重复；签名不一致时按 `pick` 重新解析并在状态中报告 `remapped: true`；解析失败则拒绝启动并给出原因。

（示例中 103010000 的 P50 为最底层地面，x 约 -2870 ~ 1700，y≈1515；P39、P27 为其上方平台。已在当前拓扑核实。）

## 4. 算法

所有纯算法放在新模块 `src/combat/patrol/route.py`，**不得依赖 Qt 或桥接**，以便 UI、战斗循环和未来的 M7 控制台共用。

### 4.1 点选 → 平台（命中检测）

输入：世界坐标 `(wx, wy)`。输出：`platform_id` 或 None。

```
candidates = []
for p in graph.platforms.values():
    if p.x_min <= wx <= p.x_max:
        sy = p.surface_y_at(wx)
        if sy is not None:
            d = sy - wy            # 世界 y 向下为正；d>0 表示表面在点击位置下方
            if -pick_above_px <= d <= pick_below_px:
                candidates.append((abs(d) if d >= 0 else abs(d) * 2, p.id))   # 优先点在平台上方（人站的位置）
return min(candidates)[1] if candidates else None
```

- 配置：`patrol_route.pick_above_px: 20`、`pick_below_px: 80`。
- UI 鼠标悬停时实时调用，高亮命中的平台。
- 拓扑重建后的重新定位用同一函数，输入 `pick`。

### 4.2 单平台路线点（P1）

```
lo = p.x_min + cfg.motion.edge_margin        # 现有防跌落边距，当前为 20
hi = p.x_max - cfg.motion.edge_margin
if x_range: lo, hi = max(lo, x_range[0]), min(hi, x_range[1])
if lo > hi: 报错 "平台太窄"
L = 离 lo 最近的 rope_safe_positions([lo], p, graph, cfg)    # 复用 src/combat/approach.py，避开绳顶
R = 离 hi 最近的 rope_safe_positions([hi], p, graph, cfg)
if R - L <= cfg.sweep.point_span_px:          # 现有阈值，当前 160
    points = [SweepPoint(pid, (L+R)/2)]       # 太短：原地守点
else:
    points = [SweepPoint(pid, L), SweepPoint(pid, R)]
```

注意：现有自动规划的 `_ends()` 只扫到出生点跨度，而本需求是"在平台内左右巡逻"，默认用**整个平台**（减边距），`x_range` 用于用户想缩短时。

### 4.3 多平台环线（P2）

每个平台生成 4.2 的两端点（或一个守点）。平台内部横扫成本与方向无关，所以只需决定**每个平台从哪一端进入**，使平台之间的移动总时间最短。

**移动成本：**

```
cost(a: SweepPoint, b: SweepPoint):
    plan = find_path(graph, a.platform_id, a.x, b.platform_id, walk_speed, goal_x=b.x)
    return inf if plan is None else plan.total_time
```

若 `sweep.online_costs` 打开且已有 `CostModel`，可改用 `src/combat/sweep/route.py::_cost_function(graph, cfg, cost)` 的预测值，与自动规划口径一致。实现时缓存成本（同一对端点只算一次）。

**方向选择（动态规划，n 为平台数）：**

```
seq[i][o]：第 i 个平台按方向 o 的点序；o=0 为 [L, R]，o=1 为 [R, L]；守点平台两个方向相同
for first_o in (0, 1):
    best[0][first_o] = 0；其余为 inf
    for i in 1..n-1:
        for o in (0, 1):
            best[i][o] = min over po: best[i-1][po] + cost(seq[i-1][po][-1], seq[i][o][0])
    total[first_o] = min over o: best[n-1][o] + cost(seq[n-1][o][-1], seq[0][first_o][0])   # 回到 A
取 total 最小的组合并回溯，points = seq[0][o0] + seq[1][o1] + ... + seq[n-1][on-1]
```

复杂度 O(4n)。n=1 时退化为 4.2。

**可达性检查（必须在启动前完成，UI 中实时显示）：**

- 对最终的每一段 A→B、B→C、…、最后→A，`cost` 必须有限。
- 任何一段为 inf：拒绝该路线，报告是哪一段，例如 `"P39 → P50 无路径（可能只能下跳不能上去）"`。UI 中把这一段标红。
- 段内经过的中转平台不算错误（导航会自动经过）；UI 中用虚线画出 `plan.steps` 的经过平台。

**可选：自动优化访问顺序（UI 中的"优化顺序"按钮，默认不启用，保持用户点选顺序）：**

- n ≤ 8：固定 A 为起点，枚举其余平台的全排列，每个排列都跑上面的方向 DP，取总时间最短。
- n > 8：最近邻贪心得到初始顺序，再用 2-opt 改进。
- 优化结果只作为建议显示，用户确认后才覆盖保存的顺序。

**输出：** `PatrolRoutePlan`（dataclass）：
`points`、`legs`（每段的起终点、预计秒数、经过的平台、使用的动作）、`loop_seconds`（平台内横扫时间 + 移动时间）、`errors`、`warnings`（例如：使用绳梯、经过已记录风险点、平台被判为守点）。

### 4.4 接入战斗循环

最小改动方案：**策略仍是 `sweep`，只替换路线来源**，避免触碰 loop.py 中约 60 处 sweep 分支。

1. `CombatLoop.start_session(approved, strategy=None, route=None)`：`route` 为路线名或路线 JSON 对象；只允许与 `strategy='sweep'` 一起使用，否则报错。
2. `_prepare_sweep(route=None)`：`route` 为 None 时保持原逻辑不变；否则加载路线文件 → 4.1 校验/重新定位 → 4.2/4.3 生成点 → 构造
   `SweepRoute(points, graph, cfg, transition_s=移动总秒数, static_spawns=_static_spawns(...), tower=())`，
   并设置 `route.plan = None`、`route.tower_spawn_ids = set()`、`route.costs = costs`、`route.patrol_route = {name, platforms, remapped}`。
3. 自定义路线时必须关闭三项自动规划机制，否则会被替换或报错：
   - 后台路线重建（loop.py 中 `_sweep_rebuild` / `_sweep_rebuilt`，由 `sweep.rebuild_threshold` 触发）——自定义路线不得被自动规划结果覆盖；
   - 自适应补环（`tower_trigger: adaptive` 时 `_enable_sweep_adaptive`）——路线没有塔楼；
   - 风险点对计划的调整（`HazardStore.adjust_plan`）——只对自动计划生效；运行期风险点提示（跳台阶补跳等）保留。
   实现方式：会话上记录 `self._custom_route`，在这三处判断。每一处都要有测试证明自定义路线时不会触发。
4. 状态：`/combat/status` 的 `sweep` 字段增加 `patrol_route`（名称、平台列表、是否重新定位、预计每圈秒数）；`laps` 沿用现有圈数。
5. 掉落回归见 4.6。

### 4.5 桥接与命令行

- `POST /combat/start`：请求体增加可选 `route`（字符串名称或对象）。仍要求 `approved=true` 和允许控制。不带 `route` 即全图巡逻（`full`），与现在完全相同。
- `scripts/bridge.py combat-start --approved --strategy sweep --route <名称或json路径>`。
- 新增只读 `GET /patrol/routes`：列出当前地图的路线名称、模式、平台、校验结果。UI 可以用它确认控制台能读到路线。

### 4.6 掉落回归（固定平台与多平台共用）

**判定"离开路线"（2026-10-16 修订）：** 每个决策周期独立读取新鲜、可信的 M3 小地图定位，在 M4 人物识别有效性门控之前检测。姓名/称号遮挡不会阻止掉落回归；黄点歧义、低置信、沿用旧对齐或过期定位不用于确认掉落。

```
route_pids = 路线中所有平台 id
off_route = pose.platform 不为 None（已落地）
            and pose.platform not in route_pids
            and not 位于路线平台的同一地面（sweep_motion.same_surface，处理重叠 foothold）
```

- 空中（`platform` 为 None）、挂绳时不判定，等落地；平台吸附本身不足以确认，须同时通过原始纵向坐标稳定的落地门控。
- 正在执行"前往下一个路线平台"的导航时，途经的中转平台**不算**离开路线（导航动作的目标平台在路线内，且当前平台在本次 `plan.platforms` 中）。
- 连续 `patrol_route.off_route_confirm_s: 0.5` 秒都满足才确认，避免落地抖动。

**回归动作：**

| 模式 | 回归目标 | 说明 |
|---|---|---|
| `single` | 该平台的 L、R 两点中预计耗时较短的一个 | 回到平台后继续左右往返 |
| `multi` | 所有路线点中预计耗时最短的一个 | 调用现有 `SweepRoute.start(pose)`：它按 `find_path` 时间选最近点并把 `index` 指向该点；之后按原顺序继续环线 |

```
on off_route confirmed:
    取消当前动作（与现有攻击抢占相同的取消方式）
    sweep.start(pose)                       # 重新选择接入点（single 时只在两点中选）
    记录事件 {kind: 'patrol_off_route', from_platform, to_point, estimate_s}
    建立独立总预算，使用 M3 navigate 回到路线平台；回归期间不派发攻击
on 回到路线平台:
    记录事件 {kind: 'patrol_rejoined', seconds, platform}
```

- 回归途中暂停攻击，回归完成且人物识别有效后恢复原巡逻。回归期间不会因姓名/称号丢失 5 秒而中止导航。
- 总预算使用 `max(patrol_route.return_timeout_min_s, sweep.nav_timeout_min_s, sweep.nav_timeout_k × 预计回归耗时 + sweep.nav_timeout_margin_s)`，其中回归下限默认 60 秒，包含导航、重试和定点回位，不因重试或中间落地重置；暂停时冻结。动作失败达到 `sweep.max_nav_failures`（当前 3）、预算耗尽、定位失效或确认无路径时停止，原因 `patrol_return_failed`，事件另给出 `navigation_failed` / `timeout` / `pose_lost` / `no_path`。不能因为回不去就改为在当前平台巡逻。卡住脱困后续实现。
- 回归后若人物仍不可识别，只等待一个新的 `combat.perception_timeout_s` 窗口；可信小地图不会无限延长等待。事件 `perception_unavailable`、`perception_timeout` 和 `patrol_return_failed` 包含人物失败原因、感知位置、小地图位置与新鲜度、当前按键及动作。
- 无路径的情况在规划阶段可以预判：对每个路线平台，计算"从地图上所有平台能否到达至少一个路线点"，在 UI 中把"掉下去就回不来"的平台标出来作为警告（例如只能下跳、没有绳梯回到上层的区域）。
- 状态字段：`sweep.patrol_route` 增加 `off_route_count`、`last_off_route`（平台、时间）、`returning`（布尔）、`return_remaining_s`（剩余总预算）。定点模式回到站位才结束回归，具体状态规则见 `M8_ANCHOR_PATROL_SPEC.md`。

**为什么不能直接依赖现有行为：** `SweepRoute.next_action` 本来就会从任意平台导航到"当前目标点"，所以掉落后最终也能回来；但多平台时当前目标点可能在环线的另一端，会绕远路。4.6 的作用是：确认掉落、改为最近的接入点、留下记录、并在回不来时明确停止。

## 5. 独立测试 UI

新建 `tools/patrol_editor/`（PySide6，项目已有依赖），入口 `tools/patrol_editor.py`，启动脚本 `tools/启动巡逻路线编辑.cmd`。**不需要管理员权限，不发送任何游戏输入**（启动战斗只通过桥接，且需用户点击确认）。

### 5.1 界面

```
┌───────────────────────────────────────────────┬──────────────────────┐
│  地图画布（scene.png，可缩放、拖动）            │ 地图：[103010000 ▼]   │
│  - 平台：foothold 线段（细线）                  │ 底图：[scene / render]│
│  - 悬停平台：高亮 + 显示 P编号、x范围、长度      │ 模式：○全图 ●固定平台 │
│  - 已选平台：粗线 + 序号①②③                    │       ○多平台         │
│  - 路线点：圆点；平台内横扫：实线箭头           │                      │
│  - 平台之间的移动：虚线，标注预计秒数           │ 已选平台（可拖动排序）│
│  - 无路径的段：红色                             │  ① P50  [x 范围…] [×]│
│  - 掉下去回不来的平台：橙色斜线                 │  ② P39               │
│  - 绳梯：白色竖线                               │  ③ P27               │
│  - 可选：叠加人物当前位置（桥接 /pose）          │ [优化顺序] [清空]     │
│                                               │ 每圈约 42.3 秒        │
│                                               │ 错误/警告列表         │
│                                               │ 路线名：[P50单平台 ]  │
│                                               │ [保存] [加载]         │
│                                               │ [用此路线启动战斗]    │
└───────────────────────────────────────────────┴──────────────────────┘
```

### 5.2 交互

1. 选择地图 → 加载 `map.json`、拓扑、底图（`scene.png` 或选择 `render-report.json`）。底图缺失时提示运行 `import_map.py`，仍可只画平台线段。
2. 选择模式：
   - **全图**：禁用平台选择，画布上显示现有 sweep 自动规划的路线（只读调用 `sweep_cache.load_or_build_route` 或读取已缓存计划）；"启动"时不带 `route`。
   - **固定平台**：左键点击平台即替换为该平台（始终只有 1 个）。
   - **多平台**：左键点击平台加入列表末尾；少于 2 个时禁用"保存"和"启动"，提示"多平台至少选择 2 个"。
   - 切换模式时保留已选平台；从多平台切到固定平台时只保留第一个，并提示。
3. 右键已选平台：移除。再次点击已选平台：不重复加入，提示已存在。
4. 拖动已选平台在画布上的两个端点手柄：设置 `x_range`（可选功能，P1 可以不做手柄，用列表里的数字输入）。
5. 每次变化立即调用 `src/combat/patrol/route.py` 重新规划并重画；错误时禁用"保存"和"启动"；4.6 的"掉下去回不来"警告不阻止保存，但要显示。
6. "用此路线启动战斗"：读取 `.runtime/bridge.json` 取得地址和令牌 → 弹窗确认（显示模式和平台）→ `POST /combat/start {approved:true, strategy:"sweep", route:<名称>}`（全图模式不带 `route`）。控制台未运行或未允许控制时显示桥接返回的原因。
7. 底部状态栏显示鼠标所在的世界坐标与像素坐标，便于核对换算。
8. 运行中（可选）：每秒读取 `/combat/status`，在画布上显示人物位置、当前目标点、是否在回归中、离开路线次数。

### 5.3 UI 自身的验证

- 打开 103010000，悬停已知平台（例如 P50、P39，M5 报告中多次出现），确认高亮的线段与底图上的地面吻合（截图保存到 `.runtime/patrol_editor/`）。
- 用 `--smoke` 参数打开后 500ms 自动关闭（与 `tools/render.py` 的做法一致），用于自动化测试。

## 6. 测试要求

离线（pytest，必须）：

1. 坐标换算：world_bounds 往返换算无误差；显示缩放后换算正确。
2. 命中检测：103010000 的真实拓扑中，若干已知平台中点上方 10px 命中该平台；两层平台之间的点命中下方平台；空白处返回 None。
3. 单平台点：两端点在 `[x_min+edge_margin, x_max-edge_margin]` 内；避开绳顶；短平台退化为守点；`x_range` 生效；过窄报错。
4. 方向 DP：随机 3–6 个可达平台，与暴力枚举 2^n 方向的结果一致。
5. 可达性：构造（或在真实拓扑中找到）单向可达的平台对，环线被拒绝且错误信息指出具体段。
6. 路线文件：保存/加载往返；签名不一致时按 `pick` 重新定位；`map_id` 不符、`single` 不是 1 个平台、`multi` 少于 2 个、平台重复，均被拒绝。
7. 接入：带 `route` 启动时，`SweepRoute.points` 等于规划结果；后台重建、自适应补环、风险计划调整都不触发；不带 `route` 时所有现有 sweep 测试不变。
8. 执行模拟：用假 Pose 序列驱动 `SweepRoute.next_action`，单平台路线只产生同平台 `walk` 动作并在 L/R 间交替；三平台路线依次产生 walk → navigate → walk…，最后 navigate 回 A，圈数加 1。
9. 掉落回归（4.6），用假 Pose 序列：
   - `single`：在 P50 巡逻中 Pose 变为其他平台并持续 0.5 秒 → 产生 `patrol_off_route` 事件，下一个动作是导航回 P50 的较近端点；回到 P50 后产生 `patrol_rejoined`，恢复 L/R 交替。
   - 落地抖动 <0.5 秒、空中、挂绳：不触发。
   - 前往下一个路线平台途中经过中转平台：不触发。
   - `multi`：掉到离 C 最近的位置时，回归目标是 C 的端点而不是原本的下一个目标；之后按 C→A→B 的顺序继续。
   - 回不去（无路径）连续达到 `max_nav_failures`：会话停止，原因 `patrol_return_failed`，按键为空。
10. 桥接：`route` 参数校验（缺少 approved、strategy 不是 sweep、路线不存在）分别返回明确错误。
11. 完整回归：`.venv/Scripts/python.exe -m pytest -q` 全部通过，数量 = 原有 + 新增。

实机（用户重启控制台后，由根会话通过桥接执行）：

| 编号 | 场景 | 通过标准 |
|---|---|---|
| L1 | 103010000 固定平台，运行 5 分钟 | 不主动离开该平台；每趟到达两端（`arrivals` 持续增加）；施法正常；停止后按键为空 |
| L2 | 固定平台、角色从别的平台出发 | 自动导航到路线平台后开始左右巡逻 |
| L3 | 三平台环线 A→B→C→A，运行至少 3 圈 | 每段导航成功，`laps ≥ 3`；记录每段实际耗时与预计耗时的比值 |
| L4 | 106000130 任一固定平台和一条多平台环线 | 同 L1、L3，证明不依赖地图 |
| L5 | 掉落回归：固定平台选上层平台，运行中自然被怪打落或由用户手动操作使角色掉到下层后再交回 | 记录 `patrol_off_route` → `patrol_rejoined`，回到原平台继续巡逻；记录回归耗时 |
| L6 | 掉落回归（多平台） | 回到最近的所选平台并从那里继续环线 |
| L7 | 全图模式 | 不带 `route` 启动，行为与改动前一致（对照最近一次 sweep 实测） |

L5/L6 需要让角色离开平台：优先等待自然掉落；需要人为制造时，先停止战斗，由用户手动移动角色，再用相同路线重新启动属于 L2，不能代替 L5。若测试中无法自然发生，如实记录"未观察到"，用离线测试 9 作为替代证据并注明。

每轮保存状态日志与截图到 `.runtime/combat/<时间>-patrol-*`，结果写入报告；失败如实记录，不以离线结果替代。

## 7. 交付清单

- `src/combat/patrol/route.py`（纯算法）及测试 `tests/combat/patrol/test_patrol_route.py`
- `src/combat/loop.py`、`src/bridge/server.py`、`scripts/bridge.py` 的最小接入改动及测试
- `config/default.yaml` 新增 `patrol_route:` 段（`pick_above_px: 20`、`pick_below_px: 80`、`routes_dir`、`optimize_max_exact: 8`、`off_route_confirm_s: 0.5`、`rejoin_nearest: true`——false 时掉落后回到原来的下一个目标点，作对照）
- `tools/patrol_editor/`、`tools/patrol_editor.py`、`tools/启动巡逻路线编辑.cmd`
- `docs/reports/M5_FIXED_PATROL_REPORT.md`（实施记录、离线证据、实机结果、未通过项）
- 至少一条示例路线 `data/maps/103010000/patrol_routes/`（用户在 UI 中选择后保存）

## 8. 已知风险与需要用户确认的点

1. **单平台的怪物不够：** 只在一个平台巡逻时，只有该平台及技能范围内上下层的怪会被打到，效率可能明显低于自动规划；这是用户选择的结果，不在本功能内补偿。
2. **路线外的怪：** 沿用 sweep 的行为——只在路线上边走边打，不离开路线追怪。
3. **单向平台：** 有些平台只能下去不能回来，这类组合无法形成环线，UI 会直接报错，需要用户换平台或换顺序。
4. **绳梯与跳跃段：** 多平台移动依赖 M3 导航，M3 实机首试成功率约 93%（见 M3/M5 报告）；失败时沿用 sweep 的改道与连续失败停止规则（`max_nav_failures`）。
5. **拓扑重建：** 平台编号可能变化，靠 `pick` 重新定位；若重新定位到不同的平台（例如平台被拆分），状态中会显示 `remapped`，用户需在 UI 中检查。
6. **掉落后回不来：** 有的区域掉下去后没有路回到所选平台（只能下跳、没有绳梯）。UI 会提前标出这类平台；运行中真的发生时会停止并报告，不会改成在当前平台巡逻。
7. **已确认（2026-10-12）：** 多平台只做 A→B→C→A 闭环，不做往返顺序（A→B→C→B→A）。
