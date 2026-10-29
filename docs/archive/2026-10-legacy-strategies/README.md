# 旧巡逻策略（2026-10-29 退役）

用户 2026-10-29 确认只需要四种巡逻：全地图、单平台、指定多平台、定点。它们都由 `strategy=sweep` 执行（不带 `route` 为全地图；`route` 的 `patrol_mode` 为 `single`/`multi`/`anchor`）。以下三种策略 UI 无法启动，只能经桥接 API 或测试使用，予以退役：

- `dynamic`：动态工作点调度（站点选择、清债巡回、顺路施法、Travel 分段导航）。
- `three_anchor`：三锚点主环 + 补巡。
- 静态巡逻：`patrol.mode` 的 `full_spawn` / `platform`（整图出生区路线、平台中心路线、平台横移扫描）。

源码与测试以 `.txt` 后缀保存原文，避免被导入或被 pytest 收集；也可从 Git 历史（`5dc960f` 及之前）恢复原文件。

## 删除的运行代码

| 位置 | 内容 |
| --- | --- |
| `src/combat/scheduler.py` | `SiteScheduler` 工作点调度 → `src/scheduler.py.txt` |
| `src/combat/travel.py` | `Travel` 分段导航与顺路施法 → `src/travel.py.txt` |
| `src/combat/scanning.py` | `PlatformScanner` 平台横移扫描 → `src/scanning.py.txt` |
| `src/combat/patrol/triangle.py` | 三锚点路线与调度 → `src/triangle.py.txt` |
| `src/combat/loop.py` | `combat_view`、`_dynamic_tick` 及站点相关方法、`_stop_in_range_walk`、`tick()` 中的静态巡逻分支、`start_session` 中的 dynamic/三锚点/静态初始化、`_poll_worker` 中 `combat`/`travel`/`scan`/`site_return`/`patrol` 动作回收、动作线程中的 `cast` 分支（扫荡施法在决策线程直接调用施法器） |
| `src/combat/patrol/dynamic.py` → `progress.py` | 删 `patrol_mode`、`build_route`、`choose_entry_index`、`split_long_transitions`；只保留路线进度 `PlatformPatrolFSM`、`PatrolPoint`、`PatrolState` |
| `src/combat/sites.py` | 删 `WorkSite`、`build_sites`、`leash_filter` 等工作点代码；保留 `load_spawns`、`valid_mob_id`、`_safe_anchor` |
| `config/default.yaml` | 删 `patrol.mode`/`full_spawn_route`/`waypoint_span_px`/`transit_budget_ratio`/`route_cache`/`scan_*`、`sites.leash_px`/`max_dwell_s`，以及 `sched:`、`travel:`、`three_anchor:` 三段 |

## 接口变化

- `CombatLoop.start_session(strategy=...)` 只接受 `sweep` 或不传；不传时由默认 `dynamic` 改为 `sweep`。桥接 `/combat/start` 不带 `strategy` 同理。
- `status()` 的 `mode`、`strategy` 固定为 `sweep`；不再有 `site_id`、`site_state`、调度债务等 dynamic 状态字段。
- `scripts/bridge.py combat-start --strategy` 只接受 `sweep`。

## 保留（四种巡逻仍在用）

`MobMemory`（全地图巡逻的自适应塔楼）、`view`、`costs`、`sites.load_spawns`、`CombatFSM`（击杀/施法统计与冷却计时）、`PlatformPatrolFSM`（路线进度）。

## 测试

整文件归档到 `tests/`：`test_combat_dynamic`、`test_combat_full_patrol`、`test_combat_navigation_budget`、`test_combat_range_stop`、`test_combat_scanning`、`test_combat_scheduler`、`test_combat_travel`、`test_combat_travel_execution`、`test_combat_triangle`、`test_combat_triangle_integration`、`test_combat_triangle_rope`。另从 `test_combat_integration`、`test_combat_feedback`、`test_combat_sites`、`test_combat_motion_progress`、`test_combat` 中删除只测旧策略的函数。原先借静态巡逻会话测试的门控、急停、动作计时等通用机制，已在同日提交 `5dc960f` 改为全地图巡逻会话。
