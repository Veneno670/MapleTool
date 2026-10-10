# M5 实施记录

依据 `docs/M5_PLAN.md` 和用户 2026-10-11 确认，使用六状态 CombatFSM、三状态巡逻、5Hz 调度、静态密度路线及 5 秒清完。旧设计 05 的拾取/全局状态不进入 M5；DECISIONS 的 D12/D13 编号不重定义。

## 约束与接口

- 在当前目录 `m5-combat` 分支开发，不推送或合并。
- 不修改 perception/motion/topology，不新增依赖。通过 `core.perception_status()` 消费与 `/perception` 相同的数据。
- 调用 `find_path(graph, start_pid, start_x, goal_pid, walk_speed)`、`Navigator.navigate(goal)`、`MotionController.walk_to_x()`；施法使用配置逻辑键和 `InputDriver.tap()`。
- FSM 只输出动作；动作线程与桥接共用 executor 控制锁，取消通过既有 Event。停止到动作线程退出前禁止重启。
- 时序统一 perf_counter；状态/施法/失败事件留存 `.runtime/combat/`。击杀只能是 die 动作估计，不把六目标上限当作已命中数量。
- HP 在 M5 只读 HUD 数字，识别失败显式 unknown；低于 30% 停止，整体状态 emergency，战斗六状态不增加第七项。

## 执行任务

1. 目标选择与施法：先写测试并确认失败；实现有限坐标、fresh/死亡过滤、范围优先/距离/可达、密集逼近站位、六目标上限、冷却 ≥870ms。验证全套测试后提交。
2. 战斗与巡逻：先写合成时间序列测试；实现六/三状态、丢失/超时/重试/黑名单、密度路线及缓存、空巡一圈等待、导航失败跳过。验证全套测试后提交。
3. 宿主与桥接：先写接口及安全测试；实现异步动作、5Hz 检查、HP/感知/卡死停止、控制锁/授权/急停、状态/统计、监控 CLI。验证全套测试后提交。
4. 实机与交付：用户重启控制台后验证 B3–B9/B11，保留录像/MP/导航证据；没有实机数据的项目明确待验。完成报告和配置说明，独立代码审查，再提交。

## 重点检查

- 失焦/停止与导航返回竞态，绝不清除外部急停后重新按键。
- 旧感知帧、无世界位置/平台、重复 die 帧不能施法或重复累计击杀。
- 目标移动到别的平台与范围内新目标抢占，先等待移动线程退出才施法。
- 全路线不可达、没有出生点、错误缓存：停止或重建，不无限循环。
- 冷却配置不得缩短 F48 下限；计时从实际 key-down 开始，重启不清空硬件冷却。

## 验证记录

- 基线 d3c2f05：221 passed in 10.32s。
- 当前 bridge.json 不存在，实机测试尚未启动。
- Task 1/2 complete: 52bd7e7；34 新测试 RED→GREEN，完整 255 passed in 11.42s。
- Task 3: 14 接口/线程/HP 测试 RED→GREEN，另 4 个边界回归 RED→GREEN；当前新增 52 项。
- Ruling: 使用更新后的 M5 计划覆盖旧状态/频率/路线/M6 范围；用户已明确批准，旧设计引用保留用于说明模块接口。
- Ruling: 原 FINDINGS F63–F76 已被 M4 使用，后续从 F77 编号；重用编号会混淆既有证据。
- Ruling: 非只读 start 要求 approved=true、允许控制、前台；状态/停止只需原有令牌。
- Task 3 complete: 9253a62；完整273 passed in 13.64s，CLI及真实地图/内存输入宿主初始化检查通过。
- Final review: 独立只读审查 bd1e4f6..9253a62，无Critical，两个Important；审查过程不改文件/分支。
- Final: fixed 空闲退避与目标丢失阻挡贴脸攻击 — 两个命名回归 RED→GREEN。
- Final: fixed 停止后速率下降 — test_stopped_session_keeps_its_final_kill_rate RED→GREEN。
- Final: Ruling: 逼近计时原标Minor，但影响B3/统计评估，升为Important — 范围进入时记录一次实际逼近时长，回归 RED→GREEN。
- Final: fixed 范围外密集区域选择 — 按M5§5.4，密度同级再最近；回归 RED→GREEN。
- 最终离线验证：278 passed in 13.31s，新增57项；M3/M4源码差异为空。实机预检旧宿主404，需要重启。
- Final: Ruling: 审查未判通过的实机响应/逼近/冷却/覆盖/效率/导航回归全部保留待验；代价为仍需实机运行，不能合成代替。
- 实机导航seed1009：15/15到达，动作边首试105/114=92.11%，通过。旧截图经用户授权清除有SHA256一致副本的11,558张，释放约3GiB。
- 四轮战斗实测保留全部未达数据，见M5_REPORT/F86–F89。挂绳施法、短时识别失效取消移动、跨点追逐阻碍路线、M3等待取消延迟、绳顶停车名牌遮挡均已有失败→通过回归修复。
- 当前完整288 passed in 13.77s，新增67项。M3/M4源码差异为空；绳顶停车修复需重启，连续10分钟/完整巡逻覆盖等仍未通过。
