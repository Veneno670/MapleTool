# 客户端数据审计：实测参数与客户端来源对照

2026-10-22。原则：客户端能直接给出的数据一律取客户端，实测只用于客户端不含的部分（延迟、视觉阈值、控制策略）。本文是逐项核对结果，物理部分的细节见 [CLIENT_PHYSICS](../specs/CLIENT_PHYSICS.md)。

## 审计范围

| 来源 | 内容 | 方法 |
|---|---|---|
| `StreamingAssets/aa/w/json_*.bundle`（17 个） | 16997 个 WZ 资源：Character 11806、Map 2000、Mob 1237、Npc 1024、Reactor 338、Item 183、String 170、Skill 101、Etc 45、Feature 10、UI 5 等 | `src.bundle_parser.maple_bundle inspect` 全量清单 + 按需解码 |
| `prefab_*.bundle` | UI 预制体（含 `UIMiniMap.prefab`） | UnityPy 读取 GameObject / RectTransform |
| `spriteset_*`、`atlas_*` | UI 精灵名称、尺寸、pivot | UnityPy 枚举 Sprite |
| `GameAssembly.dll` + `global-metadata.dat` | IL2CPP 代码（metadata v39） | 只做了字符串检索，见“仍需代码分析” |

客户端在 2026-10-22 07:34 更新过 `GameAssembly.dll`（sha256 `388ea8f3…`）和 metadata（`9aefe63a…`）；`~/re_work` 中 10-20 的 Cpp2IL 输出对应旧版本。

## 已改为客户端数据

| 参数 | 以前（实测） | 现在（客户端） |
|---|---|---|
| 走速、跳跃速度、重力、下落上限 | 135 / -555 / 2000 / 670（F4/F16/F17） | `Map/Physics.wzjson` |
| 地面加速 / 松键减速 | Kalman 1500 / 900 | `walkForce/mass` 1400、`walkDrag/mass` 800 |
| 空中阻力、松键衰减 | 无 / 立即归零（F34） | `floatDrag2`、`floatCoefficient` |
| 起跳前助跑位移 `pre_run_shift_px` | 0~4 px（F29/F32） | `walk_distance(pre_run_ms)` |
| 扫荡松键滑行初值 `sweep.flow_coast_px` | 30 px（F30） | 0 = 走速×(定位滞后+输入延迟) + `walkDrag` 滑行 ≈ 30.5 px |
| 技能范围 | 旧实测拟合 | WZ 技能数据（此前已统一） |
| 小地图几何 | — | `miniMap.centerX/centerY/width/height/mag`（导入时已取客户端） |
| 地图属性 | — | `info`（`fs`、`swim`、`fieldLimit` 等，导入时已取客户端） |
| 小地图黄点到脚底 `localization.dot_feet_offset` | 40（F13/F21） | 0 = `UIMiniMap.prefab` 图标 pivot (0.5, 0)：黄点高/2 × 每格世界 px，mag 4 时 48，随 mag 缩放 |
| 测谎通过弹窗「确认」点 | (800,441)，模板偏移 (258,130) | `UIAntiMacroNotice.prefab`：289×152 居中、`UIButtonConfirm` (242,−125) 39×18 → 弹窗中心 +(117,58)，1366×768 时 (800,442)；模板只用于判断弹窗出现 |
| 点按模式攻击间隔 | 技能 `effect` 帧总和 ×1.1 | 技能有 `action` 字段时取角色动作 `Character/00002000/<action>` 帧总和 ×1.1；无 `action`（如雷电术）或动作含负 delay 时仍用 `effect`。645 个技能中 140 个改用动作时长 |

## 客户端有数据、当前未使用（暂不替换）

| 项目 | 客户端来源 | 说明 |
|---|---|---|
| 怪物出生动画时长 | `Mob/<id>.wzjson` 的 `regen` 帧 delay，例 4130102 食人花 850 ms | 已导出到 `data/mobs/client-timing.json`（`python -m src.bundle_parser.mob_catalog --source <bundle 目录>`）；`perception.spawn_wait_client: true` 时按它延迟 `attack_ready`，默认关闭，`spawn_wait_ms` 手写值优先。多数怪物没有 `regen` 动作（无等待） |
| 怪物死亡、受击动画时长 | `die1`、`hit1` 帧 delay（4130102：650 / 600 ms） | 同一目录里已导出 `hit_ms`/`die_ms`，识别侧未用 |
| 怪物移动速度 | `Mob info.speed`（以及 `info.fs`） | 同一目录里已导出，追击/目标预测未用；`speed` 是相对值（-70~25），换算为 px/s 的公式未确认 |
| 坐骑速度 | `TamingMob/<id>.wzjson info.speed/jump/fs` | 当前不支持骑乘 |

## 客户端数据文件中没有，只能在代码里

`GameAssembly.dll` 是 IL2CPP 编译且类名、方法名全部混淆（如 `a76956a3…`）；`walkForce` 等字段名在 metadata 和 DLL 中均检索不到，需要反汇编器定位函数后读取常量。

| 参数 | 现值 | 依据 |
|---|---|---|
| 爬绳/梯速度 `physics.climb_speed` | 100 px/s | F24 实测 100.7 |
| 起跳水平速度规则 | `walk_speed` | F17 实测；地面加速度推不出 |
| 无 `action` 技能使用的角色动作、负 delay 动作帧的时长语义 | 退回技能 `effect` 时长 | 数据中未给出 |
| 抓绳范围 `physics.rope_reach`、空中抓绳横向容差 | 30 px / 测试世界 6 px | 实测 |
| 下跳最大落差 `topology.max_down_jump_drop` | 600 px | F25/F35 实测 |
| 地面加减速公式 | 按常量量纲组合 | 与 F16 吻合，未与代码逐句核对 |

这些需要用 Ghidra/IDA（或 REA）打开新版 `GameAssembly.dll` 才能取得。

## 只能实测（客户端不含）

| 类别 | 参数 |
|---|---|
| 延迟 | `motion.input_latency_ms`、`motion.release_lead_ms` |
| 视觉阈值 | 名牌/黄点模板分数、HSV 范围、面积、形状 IoU、OpenCL 开关等 |
| 控制策略 | 走位容差、点按时长、停稳判定、抓绳助跑距离与重试档位、落地确认时长 |
| 服务器行为 | 刷新周期 `respawn_tau_s`、出生点清怪期限（由服务器决定，客户端仅有 `mobRate`、`life.mobTime`） |

控制策略里有些阈值以前用物理实测解释（如“起步 ≈100ms”“滑行 ≈16px”），现在的物理值以客户端为准：满速约 0.09 s、松键滑行约 11 px，再加延迟期间走过的距离。
