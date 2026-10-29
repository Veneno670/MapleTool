# 客户端物理常量与运动模型

2026-10-22。运动常量全部取自客户端快照，旧的实测标定值已删除。本文记录离线实现，**未经实机回归验收**；后续以实机测试为准。

## 数据来源

快照文件由 `physics.client_snapshot` 指定，默认 `data/physics/client-20261022.json`。

| 字段 | 值 |
|---|---|
| Bundle | `json_573635e18aaf09bb1af0a8f165b71c75.bundle`（sha256 `7c70da9e…6829270c`） |
| 资源 | `Assets/WzAssets/Json/Map/Physics.wzjson`（object sha256 `650e6478…5445b`） |

客户端更新后重新导出快照、核对哈希，并修改 `client_snapshot`。

## 配置接入

`src/common/config.py::derive_physics` 每次加载配置都读快照，写入以下键；配置、本地配置或角色配置里手写这些键会被覆盖：

| 配置键 | 快照字段 | 值 |
|---|---|---|
| `base_walk_speed` | `walkSpeed` | 125 |
| `jump_speed` | `jumpSpeed` | 555 |
| `gravity` | `gravityAcc` | 2000 |
| `terminal_fall` | `fallSpeed` | 670 |
| `walk_force` | `walkForce` | 140000 |
| `walk_drag` | `walkDrag` | 80000 |
| `float_drag` | `floatDrag2` | 10000 |
| `float_coefficient` | `floatCoefficient` | 0.01 |

角色能力仍在配置中：`walk_speed = walkSpeed × speed_percent%`，`jump_vy0 = -jumpSpeed × jump_percent%`。

客户端快照不含、仍需配置的值：

| 键 | 值 | 说明 |
|---|---|---|
| `climb_speed` | 100 | 实测（F24），客户端爬绳公式未确认 |
| `rope_reach` | 30 | 抓绳几何判定，非物理常量 |
| `mass` | 100 | 代码内默认值，取自客户端运动 profile 的默认质量 |

已删除：`source`、`base_jump_vy0`、手写的 `gravity`/`terminal_fall`、`air_speed_factor`、`walk_off_speed_factor`、`motion.pre_run_shift_px`。

## 运动模型（`src/topology/builder.py::Physics`）

Y 轴向下，`map_fs` 取地图 `info.fs`，缺省为 1。

### 地面

- 加速度 `walk_accel = walkForce × fs / mass` = 1400 px/s²，0→125 px/s 约 89 ms（F16 实测「≈100ms 内满速」）。
- 减速度 `walk_decel = walkDrag × fs / mass` = 800 px/s²，125 px/s 松键滑行约 9.8 px。
- `ground_step`、`walk_distance(t)`、`stop_distance(v)` 给出逐步积分、从静止起步的位移和滑行距离。
- Kalman 滤波的 `push_accel`/`drag_accel`/`v_max` 配为 0 时使用以上值。

地面公式按常量的量纲组合，与实测一致，但未像空中分支那样从客户端代码逐句核对。

### 空中（普通分支）

代码注释记录的客户端位置为 VA `0x181BC3AB0`。记 `drag = floatDrag2 × fs`，`a = drag / mass`（100 px/s²）：

- 竖直：`vy > fallSpeed` 时以 `a` 减速到 `fallSpeed`；否则 `vy += gravityAcc·dt`，上限 `fallSpeed`。
- 按住方向：目标速度 `walkSpeed / walkForce × drag`（≈8.93 px/s），低于它才以 `2a` 加速；已有的助跑速度不被压低。
- 未按方向：以 `a × k` 向 0 衰减，`k = 1`（已达下落上限）或 `floatCoefficient`。空中松键基本保持惯性。
- 位移按前后速度平均值积分。

不适用：游泳、飞行、技能位移、碰撞、斜坡和滑面（`slip*`、摩擦字段已导出但未接入）。

### 跳跃抛物线

`Physics.jump_arc(x, y, direction, dt, drop)` 返回逐点轨迹。起跳 `vx = direction × walk_speed`、`vy = jump_vy0`，之后按空中分支积分。100% 跳跃力下：

| 量 | 值 |
|---|---|
| 最高点 | `jumpSpeed² / (2·gravityAcc)` = 77.0 px |
| 到最高点 | `jumpSpeed / gravityAcc` = 0.2775 s |
| 回到起跳高度 | 0.555 s，水平 125 px/s × 0.555 s ≈ 69 px |

构图 `_Builder.simulate` 用同一个空中分支，跳跃边和走出边的起始水平速度都取 `walk_speed`。

**起跳水平速度** 不在快照中。现在取 `walk_speed`，依据是 F17 实测（原地跳与助跑跳空中水平速度相同）。原地起跳只按方向 30 ms，按地面加速度只有约 42 px/s，所以客户端在起跳时可能直接设定水平速度。实机测原地斜跳的落点即可确认。

## 延迟

| 参数 | 值 | 含义 |
|---|---|---|
| `motion.release_lead_ms` | 100 | 定位滞后：截图到读数可用（F31/F35） |
| `motion.input_latency_ms` | 50 | 发键到游戏内生效（F3，含一帧采集，与上项可能部分重叠） |

使用方式：

- 空中松键、窄平台抓绳松方向：前瞻距离 = `walk_speed × (release_lead_ms + input_latency_ms)`。
- 窄窗口助跑起跳：触发点再提前 `walk_speed × input_latency_ms`，跳跃键生效时正好进入窗口。
- 起跳前助跑 `pre_run_ms`：方向键和跳跃键经过相同延迟，助跑位移 = `walk_distance(pre_run_ms)`（30 ms ≈ 0.6 px），替代手写的 `pre_run_shift_px`。
- 出绳探测从静止起步，输入延迟期间不动，只补偿定位滞后。

仿真测试（`tests/motion/test_motion.py::World`）的地面、空中运动用同一套客户端模型，并按 `input_latency_ms` 延迟按键生效。

## 实机测试要点

1. 平地满速走与松键：起步到满速约 0.09 s，滑行约 10 px（小地图量化 ±8，看多次平均）。
2. 原地斜跳与助跑跳：落点水平距离应约为 69 px（100% 跳跃力、同高度），以此确认起跳水平速度。
3. 空中松方向键：本模型预测水平速度几乎不变，与 F34/F35「立即归零」的记录相反，需要直接对照。
4. 两个延迟值：用按键时间戳与读数变化的时间差复测，必要时只改 `input_latency_ms`/`release_lead_ms`。
5. `info.fs`：已核对客户端全部 1750 张地图，只有 26 张带 `fs`（例如 211000000 系列为 0.2），本项目已导入的 8 张都没有，按客户端默认 1 处理，不是导入遗漏。`Physics.from_cfg(cfg, map_doc)` 把地图的 `fs` 同时传给构图、卡尔曼滤波、`MotionController`（换图时也更新），导入带 `fs` 的地图后自动生效；`tests/topology/test_client_physics.py::test_map_fs_reaches_every_physics_consumer` 覆盖。
