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
