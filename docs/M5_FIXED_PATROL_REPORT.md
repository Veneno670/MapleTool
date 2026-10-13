# M5 增补：指定平台巡逻实施记录

依据：`docs/M5_FIXED_PATROL_SPEC.md`。分支：`m5-fixed-patrol`，基于 `m5-combat` 的 `e3fa88e`（与规格写的 `41e8902` 只差三个文档提交，代码相同）。不推送、不合并。

## 2026-10-13：P1 第一步——离线纯算法

新增 `src/combat/patrol_route.py`（不依赖 Qt/桥接，拓扑只读）：

| 功能 | 接口 | 规格 |
|---|---|---|
| 坐标换算 | `world_to_pixel` / `pixel_to_world(px, py, world_bounds, scale)`；`world = pixel/scale + (left, top)`，倍率或边界无效报错 | §2.1 |
| 点选命中 | `pick_platform(graph, wx, wy, cfg)`：x 在平台范围内、表面在点击位置下方 `pick_below_px`(80) 或上方 `pick_above_px`(20) 内；表面在上方的候选距离加倍，选最小 | §4.1 |
| 单平台端点 | `single_platform_points(graph, pid, cfg, x_range=None)`：整个平台扣 `motion.edge_margin`，`x_range` 再收窄；端点按 `rope_safe_positions` 避开绳顶且不越出范围；跨度 ≤ `sweep.point_span_px` 时原地守点；平台或范围太窄、范围颠倒、平台不存在均报 `RouteError` | §4.2 |
| 路线文件 | `PatrolPlatform`/`PatrolRoute` 不可变数据类；`new_route`、`save_route`（`<目录>/<名称>.json` 原子写入，覆盖同名）、`load_route`（路径或名称）、`route_to_dict`/`route_from_dict`；名称不能含路径分隔符、Windows 非法字符、保留名或首尾空白 | §3 |
| 加载校验与重新定位 | `resolve_route(route, graph, map_id, signature, cfg)`：校验地图ID、模式与平台数（single 恰好1个，multi ≥2）、平台不重复；拓扑签名一致时信任 `platform_id`，不一致时按 `pick` 重新定位并标 `remapped=true`，定位失败或重新定位后重复均拒绝；输出 `SweepPoint` 列表 | §3、§4.1 |
| 拓扑签名 | `topology_signature(map_dir, cfg)`：只读调用 `src.topology.cache.signature`，与 `topology.json` 一致 | §2.2 |

`config/default.yaml` 新增 `patrol_route:` 段：`pick_above_px: 20`、`pick_below_px: 80`、`routes_dir: patrol_routes`、`optimize_max_exact: 8`、`off_route_confirm_s: 0.5`、`rejoin_nearest: true`（后三项供后续步骤使用）。

多平台的进入方向动态规划与可达性检查属于 P2（§4.3）；当前 `resolve_route` 对 multi 只按点选顺序、每台左→右拼接，仅作结构校验用，不作为可执行环线。

**测试**：新增 `tests/test_patrol_route.py` 49 项，覆盖规格§6第1、2、3、6项：换算往返（4种倍率）与公式、无效倍率/边界；103010000 真实拓扑 P50/P39/P27 中点上方10px命中、P1/P7 两层之间命中下层、空白处与非有限坐标返回 None、表面上下容差与优先级；单平台端点边距、P39 及合成绳顶避让、守点退化、`x_range` 收窄与钳制、过窄/颠倒/平台过窄/平台不存在报错；路线文件往返、覆盖写入只留一个文件、9种非法名称、8种畸形字段、损坏/缺失文件；签名一致保留平台、签名变化按点选重新定位、无法定位、同签名平台缺失、地图不符、模式与数量不符、重复（含重新定位后重复）、多平台保留点选顺序、签名与缓存一致、配置段存在。实现前全部49项失败（模块与配置不存在），实现后49项通过；完整回归 953 passed（904 + 49）。

`src/motion`、`src/topology`、`src/perception`、`src/anticheat` 及现有 `sweep.py`/`loop.py` 未改动，不带路线启动的 sweep 行为不变。

**与规格示例的差异**：规格§3示例 P50 `pick: [-600, 1500]`、“y≈1515”是平台平均高度；P50 为坡面，x=-600 处表面 y=1386，点击 (-600, 1500) 在地面以下114px，按§4.1不会命中。测试改用表面上方10px的 (-600, 1376)。编辑界面点选取真实鼠标位置，不受影响。

**下一步（P1）**：接入战斗循环（`start_session(route=...)`、`_prepare_sweep`，自定义路线时关闭后台重建/自适应补环/风险计划调整，§4.4）、桥接与命令行（§4.5）、掉落回归（§4.6），然后做路线编辑界面（§5），最后请用户重启控制台做 L1/L2/L5 实机。

## 2026-10-13：P1 第二步——接入战斗循环、桥接与掉落回归（离线）

**战斗循环（§4.4）**：`CombatLoop.start_session(approved, strategy=None, route=None)`；`route` 可为路线名（从 `data/maps/<地图>/patrol_routes/` 读取）、路线 JSON 对象或 `PatrolRoute`，只允许与 `strategy='sweep'` 同用。新增 `_prepare_patrol_route`（与原 `_prepare_sweep` 一样在会话锁外执行）：加载 → `resolve_route` 校验/重新定位 → `SweepRoute(points, transition_s, static_spawns, tower=())`，`plan=None`、`tower_spawn_ids=set()`。执行仍完全复用 SweepRoute 与连贯巡逻（边走边打、连续下台阶、失败改道）。自定义路线时：不启用自适应补环；`_sweep_rebuild_boundary` 直接返回，不被自动规划结果替换；不经过 `load_or_build_route`，因此不调用 `HazardStore.adjust_plan`，`hazard_enabled` 时仍创建风险点存储供运行期补跳提示。多平台路线在此阶段拒绝启动（“多平台环线（P2）尚未实现”），避免未做方向优化和可达性检查的环线被执行。`core.map_dir` 新增，用于路线目录和拓扑签名；目录不可用时签名视为未知，按点选位置重新定位。

**状态**：`/combat/status` 的 `sweep.patrol_route` 含 `name`、`patrol_mode`、`platforms`、`x_ranges`、`remapped`、`warnings`、`loop_seconds`、`off_route_count`、`last_off_route`、`returning`；不带路线时无此字段。

**桥接与命令行（§4.5）**：`POST /combat/start` 增加可选 `route`，仍要求允许控制和 `approved=true`；`route` 配非 sweep 策略返回 400，路线不存在/无效返回 400 及原因。新增只读 `GET /patrol/routes`：列出当前地图路线、模式、解析后平台、是否重新定位、每圈秒数、是否可启动及错误原因（损坏文件也列出）。`scripts/bridge.py combat-start --approved --strategy sweep --route <名称或.json路径>`（路径存在时发送文件内容），以及 `patrol-routes`。

**掉落回归（§4.6）**：每个决策周期读取当前 Pose。空中或挂绳不判定；落在路线平台或与其重叠的同一地面（`same_surface`）视为在路线上。离开路线平台时，若当前平台属于“本段规划途经平台”（从最近一次在路线平台上的位置、或会话起点、或掉落后的回归规划算出）则不算离开，因此从别的平台启动接入、去目标途中经过中转平台都不触发。不在途经平台上持续 `off_route_confirm_s`(0.5秒) 才确认：取消当前动作（原因 `patrol_off_route`，不计导航失败），`rejoin_nearest=true` 时调用 `SweepRoute.start` 改为成本最低的路线点（单平台即两端中较近的一端），记录 `patrol_off_route`（来源平台、目标点、预计秒数），回归途中规划的途经平台不再触发；回到路线平台记录 `patrol_rejoined`（耗时）。回归中连续导航失败或无路径达到 `sweep.max_nav_failures` 时停止，原因 `patrol_return_failed`，不改为在当前平台巡逻。

**测试**：新增 `tests/test_patrol_route_loop.py` 20 项：路线点替换自动规划、按名称/对象加载、route 须配 sweep 且文件须存在、多平台暂拒、三项自动机制不触发（monkeypatch 断言自动规划与 adjust_plan 不被调用、重建不启动）、不带路线仍走自动规划；单平台只产生同平台 walk 并在两端交替、圈数增加；从别的平台启动只导航不报掉落；0.3秒抖动不触发、0.6秒确认→取消→导航回 P2→`patrol_rejoined`、主动取消不计失败；空中/挂绳/挂绳且有平台读数均不触发；途经中转平台不触发；回归连续失败停止为 `patrol_return_failed` 且按键空；`rejoin_nearest=false` 保留原目标；桥接转发与校验（200/403/400）、`/patrol/routes`、`list_routes` 有效/无效/损坏、命令行发送名称或文件内容。实现前 19 失败/1 通过（不带路线的对照本来成立），实现后全部通过；完整回归 973 passed（953 + 20）。

真实拓扑核对（106000130，离线）：P20 [87, 767]、P21 [1663, 2343]、P9 [333, 1237]、P8 [1089, 2064]、P13 [1167, 1353]，P18（宽90px）退化为守点 832；平台中点上方10px点选均命中原平台。注意 P9 与 P10、P8 与 P9 地面重叠，在重叠段点选可能命中相邻平台，编辑界面需显示命中的平台编号供用户确认。

`src/motion`、`src/topology`、`src/perception`、`src/anticheat` 未改动；不带 `route` 时 sweep 行为不变（原有测试全部通过）。

**待办**：路线编辑界面由用户实现（可用 `patrol_route` 模块的换算、点选、端点、保存/加载与 `GET /patrol/routes`）。用户提供路线文件并重启控制台后，执行实机 L1（固定平台5分钟）、L2（从别的平台出发）、L5（掉落回归）。
