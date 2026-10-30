# M5 增补：指定平台巡逻实施记录

依据：`docs/specs/M5_FIXED_PATROL_SPEC.md`。分支：`m5-fixed-patrol`，基于 `m5-combat` 的 `e3fa88e`（与规格写的 `41e8902` 只差三个文档提交，代码相同）。不推送、不合并。

## 2026-10-13：P1 第一步——离线纯算法

新增 `src/combat/patrol/route.py`（不依赖 Qt/桥接，拓扑只读）：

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

**测试**：新增 `tests/combat/patrol/test_patrol_route.py` 49 项，覆盖规格§6第1、2、3、6项：换算往返（4种倍率）与公式、无效倍率/边界；103010000 真实拓扑 P50/P39/P27 中点上方10px命中、P1/P7 两层之间命中下层、空白处与非有限坐标返回 None、表面上下容差与优先级；单平台端点边距、P39 及合成绳顶避让、守点退化、`x_range` 收窄与钳制、过窄/颠倒/平台过窄/平台不存在报错；路线文件往返、覆盖写入只留一个文件、9种非法名称、8种畸形字段、损坏/缺失文件；签名一致保留平台、签名变化按点选重新定位、无法定位、同签名平台缺失、地图不符、模式与数量不符、重复（含重新定位后重复）、多平台保留点选顺序、签名与缓存一致、配置段存在。实现前全部49项失败（模块与配置不存在），实现后49项通过；完整回归 953 passed（904 + 49）。

`src/motion`、`src/topology`、`src/perception`、`src/anticheat` 及现有 `sweep.py`/`loop.py` 未改动，不带路线启动的 sweep 行为不变。

**与规格示例的差异**：规格§3示例 P50 `pick: [-600, 1500]`、“y≈1515”是平台平均高度；P50 为坡面，x=-600 处表面 y=1386，点击 (-600, 1500) 在地面以下114px，按§4.1不会命中。测试改用表面上方10px的 (-600, 1376)。编辑界面点选取真实鼠标位置，不受影响。

**下一步（P1）**：接入战斗循环（`start_session(route=...)`、`_prepare_sweep`，自定义路线时关闭后台重建/自适应补环/风险计划调整，§4.4）、桥接与命令行（§4.5）、掉落回归（§4.6），然后做路线编辑界面（§5），最后请用户重启控制台做 L1/L2/L5 实机。

## 2026-10-13：P1 第二步——接入战斗循环、桥接与掉落回归（离线）

**战斗循环（§4.4）**：`CombatLoop.start_session(approved, strategy=None, route=None)`；`route` 可为路线名（从 `data/maps/<地图>/patrol_routes/` 读取）、路线 JSON 对象或 `PatrolRoute`，只允许与 `strategy='sweep'` 同用。新增 `_prepare_patrol_route`（与原 `_prepare_sweep` 一样在会话锁外执行）：加载 → `resolve_route` 校验/重新定位 → `SweepRoute(points, transition_s, static_spawns, tower=())`，`plan=None`、`tower_spawn_ids=set()`。执行仍完全复用 SweepRoute 与连贯巡逻（边走边打、连续下台阶、失败改道）。自定义路线时：不启用自适应补环；`_sweep_rebuild_boundary` 直接返回，不被自动规划结果替换；不经过 `load_or_build_route`，因此不调用 `HazardStore.adjust_plan`，`hazard_enabled` 时仍创建风险点存储供运行期补跳提示。多平台路线在此阶段拒绝启动（“多平台环线（P2）尚未实现”），避免未做方向优化和可达性检查的环线被执行。`core.map_dir` 新增，用于路线目录和拓扑签名；目录不可用时签名视为未知，按点选位置重新定位。

**状态**：`/combat/status` 的 `sweep.patrol_route` 含 `name`、`patrol_mode`、`platforms`、`x_ranges`、`remapped`、`warnings`、`loop_seconds`、`off_route_count`、`last_off_route`、`returning`；不带路线时无此字段。

**桥接与命令行（§4.5）**：`POST /combat/start` 增加可选 `route`，仍要求允许控制和 `approved=true`；`route` 配非 sweep 策略返回 400，路线不存在/无效返回 400 及原因。新增只读 `GET /patrol/routes`：列出当前地图路线、模式、解析后平台、是否重新定位、每圈秒数、是否可启动及错误原因（损坏文件也列出）。`scripts/bridge.py combat-start --approved --strategy sweep --route <名称或.json路径>`（路径存在时发送文件内容），以及 `patrol-routes`。

**掉落回归（§4.6）**：每个决策周期读取当前 Pose。空中或挂绳不判定；落在路线平台或与其重叠的同一地面（`same_surface`）视为在路线上。离开路线平台时，若当前平台属于“本段规划途经平台”（从最近一次在路线平台上的位置、或会话起点、或掉落后的回归规划算出）则不算离开，因此从别的平台启动接入、去目标途中经过中转平台都不触发。不在途经平台上持续 `off_route_confirm_s`(0.5秒) 才确认：取消当前动作（原因 `patrol_off_route`，不计导航失败），`rejoin_nearest=true` 时调用 `SweepRoute.start` 改为成本最低的路线点（单平台即两端中较近的一端），记录 `patrol_off_route`（来源平台、目标点、预计秒数），回归途中规划的途经平台不再触发；回到路线平台记录 `patrol_rejoined`（耗时）。回归中连续导航失败或无路径达到 `sweep.max_nav_failures` 时停止，原因 `patrol_return_failed`，不改为在当前平台巡逻。

**测试**：新增 `tests/combat/patrol/test_patrol_route_loop.py` 20 项：路线点替换自动规划、按名称/对象加载、route 须配 sweep 且文件须存在、多平台暂拒、三项自动机制不触发（monkeypatch 断言自动规划与 adjust_plan 不被调用、重建不启动）、不带路线仍走自动规划；单平台只产生同平台 walk 并在两端交替、圈数增加；从别的平台启动只导航不报掉落；0.3秒抖动不触发、0.6秒确认→取消→导航回 P2→`patrol_rejoined`、主动取消不计失败；空中/挂绳/挂绳且有平台读数均不触发；途经中转平台不触发；回归连续失败停止为 `patrol_return_failed` 且按键空；`rejoin_nearest=false` 保留原目标；桥接转发与校验（200/403/400）、`/patrol/routes`、`list_routes` 有效/无效/损坏、命令行发送名称或文件内容。实现前 19 失败/1 通过（不带路线的对照本来成立），实现后全部通过；完整回归 973 passed（953 + 20）。

真实拓扑核对（106000130，离线）：P20 [87, 767]、P21 [1663, 2343]、P9 [333, 1237]、P8 [1089, 2064]、P13 [1167, 1353]，P18（宽90px）退化为守点 832；平台中点上方10px点选均命中原平台。注意 P9 与 P10、P8 与 P9 地面重叠，在重叠段点选可能命中相邻平台，编辑界面需显示命中的平台编号供用户确认。

`src/motion`、`src/topology`、`src/perception`、`src/anticheat` 未改动；不带 `route` 时 sweep 行为不变（原有测试全部通过）。

**待办**：路线编辑界面由用户实现（可用 `patrol_route` 模块的换算、点选、端点、保存/加载与 `GET /patrol/routes`）。用户提供路线文件并重启控制台后，执行实机 L1（固定平台5分钟）、L2（从别的平台出发）、L5（掉落回归）。

## 2026-10-13：P1 实机验收（L2/L1/L5 通过，P39 首次启动失败已定位）

用户重启管理员控制台后由本会话通过桥接执行。全部记录于 `.runtime/combat/`，姿态日志在 `.runtime/patrol/`。

**L2（从别的平台出发）通过**：角色起始在 P21（x≈915.5）。启动 `P50固定平台` 后控制台自行导航到 P50，状态 `current_platform` 变为 50，全程 `off_route_count=0`，没有把接入途中的中转平台误判为掉落。

**L1（固定平台 5 分钟）通过**：记录 `20261013-173230-473796-events.jsonl`，运行 404.2 秒，P50 上完成 **5 圈**（`laps=5`），主环圈时 66.3～70.8 秒；29 次施法 / 26 次估算击杀（3.69 只/分钟）；`off_route_count=0`、导航失败 0、`max_tick_ms=67.1`。两条 `sweep_stop_cast` 是主动暂停移动施法，原失败事件保留。

**P39 首次启动失败（12 秒，`perception_timeout`）**：记录 `20261013-174133-487158-events.jsonl`。角色当时在 P50（x≈-1018.3），路线为 `P39固定平台`。事件链：2.76 秒与 5.61 秒两次 `patrol_off_route` 误判（分别在 P42 与 P50）→ 每次误判取消动作并重新导航 → 第二次导航的两步跳跃均失败（`落在 P50，目标 P39`、`急停`）→ 8.28 秒玩家被遮挡 → 恢复行走 3.4 秒后 `motion_failed` → 11.81 秒感知超时。

离线复算：`P50(-1018.3/-970.7/-938.1) → P39(-2805)` 的规划确实途经 P42（`[39,42,50]`），因此站在 P42 上本不应算离开路线。`_patrol_watch` 的途经平台集合来自 `_patrol_reset` 中 `sweep.current` 对应的 `_plan`，会话起点位于 P50 时该集合与导航实际走法一致；本轮失败与开头 4 秒内 P42→P39→P50 的实际落点序列有关（连续两次落在“不是路线平台也不是当前途经集合”的平台上）。同一条路线后续**两次重跑均正常**，详见下节。

**P39 重跑通过**：第二次从绳顶进入（P25→P28→P39），记录 `20261013-180938-420824-events.jsonl`，运行 364.0 秒完成 **8 圈**、`off_route_count=0`、40 次施法（边走 32 / 停步 8）34 次估算击杀（5.6 只/分钟）、1 次遮挡恢复、`max_tick_ms=67.4`、10 条主动 `sweep_stop_cast`。姿态日志 543 个采样中 530 个在 P39，其余为进入途中的 P25/P28。

**L5（掉落回归）通过（用户人工确认）**：记录 `20261013-181622-129460-events.jsonl`。用户手动使角色从 P39 落到 P50：34.72 秒记录 `patrol_off_route`（`from_platform=50`、`x=-2301.8`、预计 10.824 秒），41.91 秒记录 `patrol_rejoined`（**回归耗时 7.185 秒**），随后继续导航回 P39 路线点。会话在 68.28 秒以 `external_stop_or_focus_lost` 结束（游戏失焦的保护停止），之后 `combat-status` 确认 `running=false`、`action_running=false`、无按住键。用户回复“L5我手动标记已经通过”。

**结论**：L1、L2、L5 通过，P1 收尾。P39 首次启动的误判未再复现（两次重跑 0 次误判），如实记录为一次未定位到确定性根因的启动期异常，保留原始事件；如再次出现，优先在同一位置复现并检查 `_patrol_leg` 的建立时机。L3/L4/L6/L7 属于 P2 与全图对照，待做。

## 2026-10-13：P2 第一步——多平台环线方向DP与可达性（离线）

**核心实现（规格§4.3）**：`plan_multi_platform(graph, platform_ids, cfg, x_ranges=None, cost=None)` → `PatrolRoutePlan`（`points`、`legs`、`walk_seconds`、`transition_seconds`、`loop_seconds`、`errors`、`warnings`）。每个平台用 §4.2 生成两端点（或守点），只决定**每个平台从哪一端进入**：平台内部横扫成本与方向无关，因此是纯方向优化。DP 状态 `best[i][o]`（覆盖前 i 台、第 i 台按方向 o 结束的最小移动耗时），最后枚举首台方向求闭环最小；复杂度 O(4n)，n=1 时固定 `[左,右]` 往返（一圈 = 去 + 回）。方向成本 `leg_cost` 默认用 `find_path(...).total_time`，传入 `CostModel` 时用 `predict_leg`（与自动规划口径一致），传字典时按端点对缓存，同一对端点只算一次。

**可达性检查**：闭环任一段 `leg_cost` 为 inf 即拒绝，`errors` 指明具体段（`P39 → P50 无路径（可能只能下跳不能上去）`），`points` 置空。平台不在拓扑、平台过窄等沿用 §4.2 的 `RouteError` 文案。使用绳梯的段写入 `warnings`；`legs[].platforms/actions` 给出该段实际途经平台与动作，界面据此画虚线并说明绳梯。

**接入（§4.4）**：`resolve_route` 改为统一走规划器（`single` 与 `multi` 共用），`ResolvedRoute` 新增 `plan` 字段；固定平台模式不再单独拼点，因此每圈秒数与实测口径一致。`loop.py` 去掉“多平台尚未实现”的拒绝分支，改为接受 `single`/`multi`；每圈秒数取自 `plan.loop_seconds`，无法闭环时在启动阶段报错。`sweep.patrol_route` 新增 `legs`（`from_platform`、`to_platform`、`seconds`、`via`）。`list_routes` 去掉“多平台暂不能启动”的固定警告，改为 `executable=True` 并输出 `legs`。折叠算法（§“折叠”）对方向 DP 成立：单平台折叠必为 `min(L,R)`，与 DP 等价。

**测试**：`tests/combat/patrol/test_patrol_route.py` 新增 5 项（按点选顺序覆盖各平台、单平台退化为两端点、方向 DP 与 2^n 暴力枚举结果一致且不劣于任意方向组合、环线不可闭合时拒绝并指出该段、平台不在拓扑）；`tests/combat/patrol/test_patrol_route_loop.py` 新增 3 项并改写 1 项（多平台路线可启动且 `legs` 覆盖两段、环线不可闭合时启动报错、多平台掉落后回归最近路线点、`list_routes` 多平台可启动且带 `legs`；原“多平台暂拒”改为“多平台可启动”）。新增全部先写失败用例。专项 79 项通过；完整回归 **982 passed**（含 1 项 float 精度测试 `test_stopped_session_keeps_its_final_kill_rate` 在整套运行中偶发失败，单独运行与其所在文件运行均稳定通过，已确认与本次改动无关）。

**真实拓扑核对（103010000，离线）**：`[50,39,25]` → `P50(1680→-2850) → P39(-2805→-615) → P25(-600→175) → 回P50`，每圈 75.22 秒（移动 55.52 秒），`P50→P39` 经 P45 与绳梯；`[39,42,50]` 每圈 76.24 秒；`[50,44,25]` 每圈 80.41 秒，两段用绳梯；`[25,38,39]` 每圈 51.35 秒，无绳梯。四条环线均能闭合，方向由 DP 选出（例如 `[50,39,25]` 首台选从右端 1680 进入）。

**下一步（P2 剩余）**：路线编辑界面（§5，`tools/patrol_editor/`）由用户实现，需要显示各段预计秒数、经过平台、绳梯与无路径红标；实机 L3（三平台环线≥3圈）、L4（106000130 多平台）、L6（多平台掉落回归）、L7（全图对照）。

## 2026-10-13：图形化路线编辑器接入（codex/m7-console）

用户决定 M7 成为唯一应用，后续单平台/多平台实机测试都用图形化编辑器发起。M7 分支曾以 a33c833 回退 m5-combat 合并，因此先把 m5-fixed-patrol 合入（d3419a2，生产源码取 M5 侧；M7 在共享目录的改动全部是该回退造成的删除）。

接入内容（f26b5c4、7c5b040、3775b85）：
- 规划：`src/ui/render/routes.generate` 改为调用 `plan_multi_platform`，进入方向、每圈秒数、哪一段不通都与战斗循环一致；删除编辑器自带的 endpoint_path 规划。窄平台（≤point_span_px）按生产规则折叠为守点。
- 地图：物理/拓扑参数取 default.yaml+local.yaml，签名用 `src.topology.cache.signature`。
- 存储：`PatrolStore(paths, data_root)` 写入控制台正式目录 `data/maps/<地图>/patrol_routes/<名称>.json`，名称经 `check_name` 校验；无 preview 的控制台路线也列入编辑器。
- 启动：新增 `src/ui/bridge_client.py`（只做 localhost HTTP），编辑器与地图页的“用此路线启动巡逻”经 `/combat/start` 带 route 启动，控制台拒绝原因原样显示；预览失效后不能启动。
- 签名差异：签名对源码原始字节取哈希，换行符不同的 checkout 结果不同（103010000：主仓库 f1e6b664…，本 worktree e10a18f6…）。编辑器改为与控制台相同，按 pick 重新定位并提示，只有定位不到才拒绝。

验证：编辑器选 P50+P39 保存，控制台 `resolve_route` 返回 remapped=False、每圈 68.4 秒与编辑器一致；P50 固定平台旧签名路线可按 pick 重新定位后打开。M7 测试 163→174 通过，M5 测试 983 通过。尚未用该界面做实机启动。

## 2026-10-13：L3 实机（三平台环线，经图形化编辑器启动）通过

首次由编辑器“用此路线启动巡逻”发起。第一次点击被控制台以“需允许控制、游戏前台及有效 M3 导航”拒绝（点击时前台是编辑器；该请求返回 HTTP 500，编辑器按代码应显示“启动失败”，用户转述的提示未核实原文）；3390d80 让桥接客户端先把控制台找到的游戏窗口切到前台、等控制台确认后再发 `/combat/start`，重启编辑器后启动成功，游戏自动切到前台。

路线 `工地平台巡逻`（P39→P50→P38，编辑器与控制台每圈预计 86.3 秒，`remapped=false`）。记录 `20261013-231325-044926-events.jsonl`，运行约 442 秒后用户停止（`user_stop`，停止后无按住键、`action_running=false`）：

- **3 圈完成**（`laps=3`，第 4 圈已到 P50），全程无 `patrol_off_route`、无导航失败；20 次失败动作全部是主动停步施法 `sweep_stop_cast`。
- 73 次施法 / 63 次估算击杀（8.4 只/分钟，L1 单平台 P50 为 3.69 只/分钟），`max_tick_ms=72.1`。
- 实际圈时 121 / 146 / 114 秒，比预计 86.3 秒慢 30%～70%：预计值只算行走，不含停步施法；另有 8 次 `player_occlusion_recovery`（P38 x≈-1556 三次、P45 x≈-2664 五次，都是名牌被上层平台遮挡后横移恢复），P38→P39 段（预计 6.9 秒）最慢一次 22 秒。
- 结论：L3 通过。圈时预计偏乐观是已知口径（不含战斗），如需更准的预计应计入施法停顿；遮挡恢复点固定，后续可考虑在规划里避开或缩短。

## 2026-10-13：L6 实机（多平台掉落回归）通过（用户确认）

路线 `工地平台巡逻`，由编辑器启动，记录 `20261013-233957-805766-events.jsonl`，运行 504.8 秒，以 `external_stop_or_focus_lost` 结束（游戏失焦的保护停止），停止后无按住键。

- **人工掉落（主样本）**：用户在 P39 往左横扫途中使角色掉下，202.4 秒移动 `motion_failed`，203.3 秒在路线外 P43（x=-1788.6）记录 `patrol_off_route`（目标 P50 x=-2850，预计 7.8 秒），205.1 秒在 P50 记录 `patrol_rejoined`（**回归 1.869 秒**），212.4 秒到达 P50 路线点，之后照常完成第 1 圈并进入第 2 圈。用户回复对这次 L6 满意。
- 另有 3 次非人工的离线回归，全部自行恢复并按原路线继续：开局从 P42 接入（0.2 秒）；88.8 秒 P50 往右走误上 P44（0.4 秒）；101.7 秒 P39 右端误上 P30（0.4 秒）。`off_route_count=4`，无 `patrol_return_failed`。
- 同次运行的问题：P38 x≈-1555 名牌遮挡恢复在 432～471 秒连续触发 9 次，角色在 P38 左端停留约 50 秒，单圈因此明显拉长；P45 x≈-2664 仍每圈 1～3 次。
- 此前一次启动（`20261013-232458-632051-events.jsonl`）在第一个路线点 P39 x≈-615 停步施法后 7 秒内无任何事件，15.7 秒 `perception_timeout` 停止，期间没有触发遮挡恢复；原因未定位，之后两次运行未复现。

## 2026-10-14：L4 实机（106000130 单平台 + 多平台环线）通过

换图前编辑器新增按地图 ID 导入（ad37496），并修复离线渲染器的同层绘制顺序与背景相机（72218b9：P11/P12 被大树物件遮住、背景大片蓝色底图）。控制台 `bot.map_id` 改为 106000130 后重启，路线均由编辑器保存并启动。

- **单平台 P8**（`单平台巡逻`，预计 14.4 秒/往返）：记录 `20261014-003828-097536-events.jsonl`，约 90 秒后用户要求的一分钟检测结束、`user_stop`。在 x=1089 与 x=2064 之间往返 **5 圈**，单程 7.2～10.5 秒；无掉落、无导航失败、无遮挡恢复，唯一失败动作为 `sweep_stop_cast`；9 施法 / 7 估算击杀（本平台怪少）；`max_tick_ms=64.3`。
- **多平台 P9→P8→P13**（`多多平台巡逻`，预计 36.1 秒/圈），用户要求跑 2 分钟：
  - 第一段 `20261014-004245-775474-events.jsonl`：从 P13 接入，依次到达 P8 两端、P9 左端；43.8 秒 M6 检测到 3 帧瞬时测谎信号（`Trigger aborted (transient pulse of 3 frames)`，误触发）停止会话为 `lie_detector_active`，回到 IDLE 后约 2 秒 M6 按 `strategy=sweep route=多多平台巡逻` **自动恢复**。
  - 第二段 `20261014-004332-954552-events.jsonl`：从 P9 左端接续，58.5 秒走完完整一圈（P9→P13→P8→回到 P9），第二圈途中 73.7 秒误上路线外 P16，2.42 秒回到 P13 并按原路线继续；91.6 秒用户停止，停止后无按住键。8 施法 / 6 估算击杀，`max_tick_ms=67.1`。
  - 两段合计约 135 秒、约 1.7 圈。状态里 `laps` 仍为 0：圈数从接入点起要求完整一圈且 `index` 回到 0 才计数，掉落回归调用 `start()` 会把进度清零，所以中途接入/回归后显示偏少，实际路线已完整走过。
- 结论：L4 通过，指定平台巡逻不依赖地图。附带验证了 M6 测谎打断后按原路线自动恢复。L7（全图对照）按用户决定暂缓。
