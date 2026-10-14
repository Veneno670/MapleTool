# M8 单平台定点模式（anchor）开发文档

> 状态：**已实现，离线测试通过，待实机验收（§5.3）**。§6 的问题已于 2026-10-15 由用户确认。
> 依赖：M5 指定平台巡逻（`docs/M5_FIXED_PATROL_SPEC.md`）、防击落内缩（`docs/M5_EDGE_MARGIN_PLAN.md`）、M7 路线编辑器。

## 1. 需求整理

用户原话：优先在平台中点附近站定，出怪优先杀怪；没有怪后如果人物偏离中点，再往中点附近移动，不必严格回到正中；每隔 10 倍预计巡逻时间，把该平台完整巡逻一次；保留跌落后回到所选平台的功能。

拆成以下几条：

| 编号 | 需求 | 说明 |
|---|---|---|
| R1 | 新增第四种巡逻模式「单平台定点」 | 和全图巡逻、固定平台（single）、多平台闭环（multi）并列；路线文件 `patrol_mode: "anchor"`，只能选 1 个平台 |
| R2 | 默认站在中点附近 | 定点 = 平台可走区间（扣掉防跌落边距和防击落内缩、避开绳顶）的中点；人物在「定点 ± 容差」以内就算到位，不再微调 |
| R3 | 有怪先打怪 | 站定时只要有怪进入技能范围就施法，打怪优先于回中点和定时巡逻 |
| R4 | 没怪且偏离中点才回去 | 技能范围内连续 `idle_s` 没有可打的怪，并且人物超出容差，才走回定点；回去的路上照样边走边打 |
| R5 | 定时巡逻 N 圈 | 每隔「巡逻间隔」把整个平台完整巡逻 N 圈（默认 1 圈，UI 可选 1–20），复用固定平台模式的端点和行走施法；做完回到定点 |
| R6 | 跌落后回到平台 | 复用 M5 的掉落回归（`_patrol_watch`）和防击落计数；回到平台后接着做掉落前的事（站定或继续这次巡逻） |
| R7 | 能看到状态 | M7 显示当前状态（站定 / 回定点 / 小步追怪 / 定时巡逻）、距下次巡逻的倒计时、已巡逻次数 |
| R8 | 巡逻间隔两种填法 | 「倍数 × 预计往返」（默认 10 倍）或「固定秒数」，UI 可切换、可手填 |
| R9 | 同平台小步追（开关） | 默认关闭（不追）；UI 勾选后打开，见 §2.3 |
| R10 | 容差按平台长度自适应 | 不填容差时按可走跨度自动计算，见 §3.2 |

例子（实测编辑器数值）：地图 107000400 选 P34，预计往返 4.7 秒 → 每 46.8 秒巡逻 1 圈，其余时间守在中点附近。

> P34 平台 x 642～1158（宽 516px）。扣防跌落边距后可走 662～1138；两端附近有出生点，防击落各内缩 80px，巡逻端点为 742 / 1058。中点 900 正好在绳顶（x=907）旁，按避绳规则让到 x=867。容差按平台长度自动取约 60px。

## 2. 行为设计

### 2.1 状态机

```
            ┌──────────── 到达定点(容差内) ────────────┐
            ▼                                           │
 启动 ─▶ [HOLD 站定] ──无怪≥idle_s 且偏离>容差──▶ [RECENTER 回定点]
            │  │  ▲                                     │  ▲
            │  │  └── 走到位 ── [CHASE 小步追]（开关）  │  │
            │  └── 同平台有打不到的怪 ──┘               │  │
            │                                           │  │
            └── 计时到期 且 (无怪 或 已推迟≥max_defer_s) ─▶ [SWEEP 定时巡逻] ── N 圈完成 ─┘

 任意状态 ──掉到路线外平台(off_route_confirm_s)──▶ M5 掉落回归 ──回到所选平台──▶ 掉落前的状态
```

- **HOLD**：不移动。技能范围内有怪就原地施法（沿用 sweep 的 `stationary` 施法）。
- **RECENTER**：走回定点，行走中可以施法（沿用 `walking` 施法和「停步施法」逻辑）。进入容差就转回 HOLD，不追求正中。
- **CHASE**：只在开关打开时出现，见 §2.3。
- **SWEEP**：按 `single_platform_points` 算出的两个端点巡逻；每圈左右两端各到一次，N 圈 = 2N 次端点到达，然后进入 RECENTER 走回定点。巡逻途中打怪规则和固定平台模式完全一样。
- **跌落回归**：完全复用 M5。HOLD 时掉落 → 回到平台后走回定点；SWEEP 时掉落 → 回到平台后继续这次巡逻还没到的端点（已到的端点仍计数）。

### 2.2 计时规则

- 计时起点：会话开始时，以及每次 SWEEP 结束时。
- 到期后先等手头的怪打完：技能范围内没有可打的怪就开始 SWEEP；如果一直有怪，最多推迟 `max_defer_s`（默认 5 秒）后强制开始（巡逻时本来就边走边打）。
- 到期时如果正在走路（回定点 / 小步追），先取消这次行走再开始巡逻；正在跨平台导航（例如跌落回归）就等导航结束。
- 测谎（M6）等暂停期间计时冻结，恢复后顺延；跌落回归期间计时照常走。
- 间隔 = 固定秒数（选了「固定秒数」时）否则 `倍数 × 预计往返`；最低不小于 `min_interval_s`（默认 10 秒）。
- 平台太短（两端点距离不超过 `sweep.point_span_px`，站在中点已能覆盖）时不做定时巡逻，状态里显示「不定时巡逻」。

### 2.3 打怪范围与小步追（用户确认：默认不追，开关可在 UI 打开）

站在中点时，技能只能覆盖中间一段（雷电术半宽 169px），平台两端的怪打不到。

- **关闭（默认）**：两端的怪等定时巡逻时再清。
- **打开**：同一个平台上有怪在技能范围外时，走到「怪物 x ∓（技能半宽 − `chase_margin_px`）」的位置（限定在可走区间内）；走到后按 R4 规则回定点。可走区间外的怪不追。

## 3. 路线文件与配置

### 3.1 路线文件（`data/maps/<地图>/patrol_routes/<名称>.json`）

```json
{
  "version": 1,
  "map_id": "107000400",
  "name": "P34定点",
  "patrol_mode": "anchor",
  "platforms": [{"platform_id": 34, "pick": [900.0, -130.0], "x_range": null}],
  "anchor": {
    "interval_factor": 10,
    "interval_s": 45,
    "sweep_laps": 1,
    "tolerance_px": 60,
    "chase_on_platform": false
  }
}
```

| 字段 | 含义 | 不填时 |
|---|---|---|
| `x` | 定点 x（必须在可走区间内） | 取可走区间中点 |
| `interval_factor` | 倍数 | 配置默认 10 |
| `interval_s` | 固定秒数；填了就不用倍数 | 用倍数 |
| `sweep_laps` | 每次巡逻圈数，1–20 | 1 |
| `tolerance_px` | 站位容差 | 按平台长度自动（§3.2） |
| `chase_on_platform` | 同平台小步追 | false |

- 编辑器保存时只写出非空字段。
- 老版本程序读到 `anchor` 模式会报「巡逻模式必须是 single 或 multi」，这是预期行为；`version` 不变。
- single / multi 路线文件格式不变（不会多出 `anchor` 字段）。

### 3.2 默认配置（`config/default.yaml` → `patrol_route.anchor`）

```yaml
patrol_route:
  anchor:
    tolerance_ratio: 0.125    # 未指定容差时按可走跨度×此比例自适应
    keep_hit_px: 30           # 容差上限=技能半宽-此值
    idle_s: 1.0
    interval_factor: 10
    min_interval_s: 10.0
    max_defer_s: 5.0
    sweep_laps: 1
    chase_on_platform: false
    chase_margin_px: 20
```

**容差自适应（R10）**：`容差 = clamp(可走跨度 × tolerance_ratio, 2 × motion.walk_tolerance, 技能半宽 − keep_hit_px)`。

| 平台 | 可走跨度 | 自动容差 |
|---|---|---|
| 短平台 | 100 px | 20 px（下限） |
| P34 | 476 px | 约 60 px |
| 很长的平台 | 3000 px | 139 px（雷电术上限） |

手动填写时要求 `walk_tolerance < 容差 ≤ 技能半宽 − keep_hit_px`，保证人物站在容差边上时技能仍覆盖中点。换技能后上限随技能判定框自动变化。

## 4. 实现

核心思路：**不新写移动和施法逻辑**，只加一个小状态机，负责切换 sweep 当前用的「路线点」：

- HOLD / RECENTER → `sweep.main = [定点]`（复用已有的单点守点分支）
- SWEEP → `sweep.main = [左端点, 右端点]`，按端点到达次数判定 N 圈完成

### 4.1 改动清单

| 文件 | 改动 |
|---|---|
| `src/combat/patrol_route.py` | `MODES` 加 `anchor`；`check_anchor` 结构校验；`walk_bounds` 抽出可走区间计算；`auto_tolerance`、`anchor_plan`/`AnchorPlan` 计算站位、容差和间隔；`resolve_route`、`list_routes` 输出 `anchor` |
| `src/combat/anchor_patrol.py`（新） | 纯逻辑状态机 `AnchorPatrol`，不依赖按键和画面 |
| `src/combat/loop.py` | 路线准备时生成定点；`_anchor_tick` 每 tick 推进状态机并切换路线点；`anchor_chase` 动作；暂停顺延计时；防击落加收同步到巡逻端点；状态输出 `patrol_route.anchor` |
| `config/default.yaml` | `patrol_route.anchor` 配置 |
| `m7/anchor_settings.py`（新） | 编辑器「定点参数」面板：间隔方式（倍数 / 固定秒数）、倍数、秒数、圈数、容差（0 = 自动）、小步追开关 |
| `m7/render_editor.py`、`m7/workspace_routes.py` | 第三个模式按钮「单平台定点」；参数面板；画布画定点和容差带；保存/载入 `anchor` |
| `m7/render_routes.py` | `generate(..., mode="anchor", anchor=...)` 调用生产代码 `anchor_plan` 预览 |
| `m7/patrol_store.py` | 校验 `anchor` 字段（不导入生产模块，保持 M7 隔离） |
| `m7/render_panel.py`、`m7/render_library.py` | 路线列表 / 摘要显示定点信息 |
| `m7/map_panel.py`、`m7/live_workspace.py` | 运行时显示「定点：状态 · N 秒后巡逻 · 已巡逻 N 次」 |
| `src/bridge/server.py` | 不用改（`route` 原样透传） |

### 4.2 状态与事件

`status()['sweep']['patrol_route']['anchor']`：

```json
{"x": 900.0, "platform_id": 34, "bounds": [662.0, 1138.0], "tolerance_px": 59.5,
 "interval_s": 70.5, "interval_source": "factor", "interval_factor": 10.0, "loop_seconds": 7.05,
 "sweep_laps": 1, "chase_on_platform": false, "auto_x": true, "auto_tolerance": true,
 "state": "hold", "next_sweep_in_s": 31.2, "sweeps": 3, "recenter_count": 14, "chase_count": 0,
 "deferrals": 1, "hold_s": 120.5, "sweep_progress": null,
 "kills": {"hold": 40, "recenter": 3, "chase": 0, "sweep": 12}}
```

事件（写入战斗记录 jsonl）：`anchor_state`（状态切换及原因）、`anchor_sweep_start` / `anchor_sweep_done`（耗时、击杀数）、`anchor_sweep_deferred`、`anchor_chase`。

### 4.3 统计

- `sweep.laps` 在定点模式下只记定时巡逻完成的次数，不再按守点时长补计。
- 击杀按状态分开统计，方便对比定点和纯往返的效率。

## 5. 测试与验收

### 5.1 离线单元测试（已通过）

- `tests/test_anchor_patrol.py`（27 项）：路线读写与校验、中点与绳顶避让、自适应容差、固定秒数 / 倍数 / 下限、短平台不巡逻、状态机（容差内不微调、打怪时不回中点、推迟与强制开始、N 圈完成、取消行走、暂停冻结、小步追开关与边界），以及战斗循环接入（守点、定时巡逻往返后回定点、跌落回归后回定点、暂停顺延）。
- `tests_m7/test_anchor_patrol_ui.py`（6 项）：预览、真实地图 107000400 / P34、存储校验、编辑器参数面板保存与载入、工作区编辑器、运行状态文字。
- 原有 single / multi / 全图测试全部通过（回归）。

### 5.2 M7 离线检查

107000400 选 P34 → 选「单平台定点」→ 画布显示粉色定点和容差带 → 参数面板显示「每 X 秒巡逻 1 圈」→ 保存 → 重新载入后参数一致。

### 5.3 实机验收（107000400 / P34，20 分钟，待做）

| 项目 | 通过标准 |
|---|---|
| 站位 | HOLD 期间 ≥90% 的时间人物在定点 ± 容差内 |
| 定时巡逻 | 相邻两次巡逻开始的间隔 = 间隔 ±（max_defer_s + 2 秒） |
| 回中点 | 打完怪偏离后，idle_s + 走路时间内回到容差内；没有来回抖动（10 秒内回中点 ≤2 次） |
| 跌落回归 | 人为制造掉落 ≥3 次，全部回到 P34 并恢复到对应状态，不因此停止会话 |
| 小步追 | 打开开关后，平台两端的怪会被追打；关闭后不追 |
| 回归测试 | 同一张地图跑 single / multi / 全图各 5 分钟，行为和改动前一致 |
| 效率（参考） | 和同平台 single 往返比较每分钟击杀，记在报告里，不作为通过标准 |

## 6. 用户确认记录（2026-10-15）

| 问题 | 结论 |
|---|---|
| Q1 打不到两端的怪 | 默认不追；同平台小步追做成开关，UI 可打开 / 关闭 |
| Q2 容差 60px | P34 可以；后续按平台长度通用化 → 已实现自适应（§3.2） |
| Q3 巡逻圈数 | 默认 1 圈，可设 N 圈，UI 可选 |
| Q4 固定秒数 | 除倍数外也能填固定秒数，UI 可手填 |
| Q5 模式名称 | 「单平台定点」，内部标识 `anchor` |

## 7. 后续

1. 实机验收（§5.3），写 `docs/M8_ANCHOR_PATROL_REPORT.md`，按实测调 `idle_s`、`tolerance_ratio`、`max_defer_s`。
2. 视需要在编辑器里支持拖动定点（路线文件已支持 `anchor.x`，界面暂未提供拖动）。
