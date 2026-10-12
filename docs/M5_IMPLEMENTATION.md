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
- 避绳站位补充边界回归：只展开当前候选附近的绳顶，不加入远处无关位置。完整289 passed in 13.63s，新增68项。
- 第五轮实机471.48秒因失焦/外部急停停止，覆盖11/12通过；51估算击杀/6.49每分钟，B8仍低于要求且未满10分钟。完整证据见M5_REPORT/F90。
- F28跳跃假落台导致无效攻击：M5独立落地门控沿用M3 300ms帧时间确认，读最新Pose、监听纵向输入，并在实际攻击前复查。8项回归，完整297项通过；M3/M4源码差异仍为空，需重启实测。
- 共享目录由另一Agent处理M3，M5改在独立工作目录C:/Users/49703/.codex/worktrees/m5-validation/MapleTool的m5-combat分支继续；用户误推main已按授权通过a33c833撤销，不据此宣布验收完成。
- 第五轮B4两片段复核为避绳横移等待，补充安全离绳后的ATTACK横移抢占；3项门控回归，完整300项通过。下一轮源码加载前完成此补充，不再切换共享目录分支。
- 用户重申M5_PLAN §2.1原仓库目录要求后，已将m5-combat切回C:/Users/49703/Documents/Claude/MapleTool；临时工作目录解除分支占用，采集辅助脚本迁回原.runtime/combat。0b0b5ef修复保留，main/M3分支未改动。后续控制台使用原目录run_console.cmd。
- 恢复开发：M3分支c94a075推送完成后，移植导航修复作为M5依赖，完整342项通过；第六轮600.10秒正常结束、12/12覆盖、6.70估算击杀/分钟，B8仍未通过，见F107与报告。
- 宽平台扫描：用户在说明五秒等待内同平台扫描方案后要求继续；跨度600px/步长320px可配置，静态巡逻点顺序和五秒门限保持。9项回放，原地等待与掉落取消用例先失败再通过；完整351项通过35.05秒。仅修改M5模块和配置，扫描失败不计导航失败、取消后等待线程回收，效果待重启实机验证。
- 第七轮扫描8次、3次发现怪物并抢占，158.20秒在P15上方平台遮名牌处perception_timeout停止；通过M3安全横移后10/10感知恢复。仅M5补充一次受限恢复，原地等待、未知平台和越台取消回归先失败后通过；8项新增/359项完整测试通过14.26秒。保持五秒保护，不攻击失效感知；需重启验证自动恢复。
- 第八轮8454683完整600.15秒、12/12覆盖、89估算击杀/8.90每分钟；P16自动遮挡恢复事件后约0.56秒感知恢复并完成整轮。冷却零违规，101次独立40MP下降最长连续10次；B4仍7段超1秒，B8仍低于15。1107张2Hz ROI JPEG覆盖整轮，结束按键为空，详见F110。
- 同平台入范围先停止APPROACH行走，停止后仍等300ms落地确认再施法；源平台新鲜定位、安全区、无纵向输入及避绳守卫保持，不提前中断navigate，不虚报到达/失败。11项回归、原不停止用例RED→GREEN，完整370项通过14.62秒；补修需重启，导航期间斜坡响应与P39五起点等验收缺口仍保留。
- 第九轮4da330b完整600.20秒、12/12覆盖、77估算击杀/7.70每分钟。三次停止后攻击键延迟0.608–0.633秒；连续49次MP消耗由两组HUD交叉确认、零冷却违规，B5通过。B4仍9段超1秒，B8仍不足15，斜坡边缘反复空打及循环3.409秒峰值保留为问题，见F112–F114。
- 新增HitFeedback只读受击结果，一秒窗口至少三个不同新鲜帧且无受击才记漏击；连续三次且仅边缘相交时重新逼近，恢复目标保留并避免同一边缘范围立即抢占，真实受击/未知观测重置连续计数，原冷却/落地/超时保护保持。加入循环阶段计时用于定位长迭代；11项回归、完整381项通过13.77秒，待用户重启后实机验证，M3/M4源码未改。
- 用户确认尝试全出生区巡逻＋停留上限：静态密度序列含37个出生区、负责全部45个出生坐标，加12个长路中转，总49点，离线相邻计划均≤原15秒预算。五秒无怪或20秒上限后交还巡逻，冷却仍遵守870ms，纵向移动安全回收，点间不因沿途怪反复抢占；失败只跳当前点。新增出生区/出生坐标覆盖字段，不以旧12/12替代新路线验收。14项新增回放，完整395项通过13.85秒，待重启实机比较覆盖及击杀效率，详见F115。
- 全出生区首轮4856867三次试验分别30.29秒移动误停、2.93秒失焦、304.41秒移动误停；较长试验19/37出生区、24/45出生坐标、20估算击杀/3.94每分钟，未完成十分钟及整圈。所有19区有同帧新鲜定位到达证据；采集覆盖实际运行至304秒，按键已释放，详见F116及M5_REPORT第十轮。
- 移动进展补修：只读新鲜递增M3 Pose，以固定动作目标的最好距离累计净接近20px才重置进展；重复/旧定位、抖动、远离及摆回旧位置不续期，新目标只建基准。保留15秒动作与30秒无进展保护，status增加last_motion_progress。无出生区当前平台按M3最短可达计划选择静态环入口，P14改接P25。7项回归，完整402项通过16.50秒；原始两段误停Pose生产函数回放90/26次净进展，最长无进展4.293/5.687秒。M3/M4未改；源代码已更新，需用户重启控制台后继续验收，不能以离线回放宣称实机问题已解决。
- 13c9e6d用户重新加载后，连续600.14秒未复现移动误停，52估算击杀/5.20每分钟，33/37区；随后88.61秒补齐剩余区，两段合计37/37、45/45，不称连续整圈或全部怪已清空。P16遮挡自动恢复，原保护保持，B4/B8仍未通过。生产源码未再修改，完整402测试最近再次通过15.49秒，结束按键为空。
- 算法新缺口：出生区锚点任务与整个平台级目标/清完过滤不一致，P50战斗可偏离锚点1500px以上，推进后回走；600秒巡逻移动297秒、空闲等待155秒。见F119和patrol-timing-audit.json，尚未修复；下一步优先统一区域追逐/清完范围，再评估路径成本，保持静态密度顺序、五秒规则、冷却与M3/M4接口边界。
- 动态重设计S0：124b5a9，仅加配置，mode=full_spawn保持原行为。`.runtime/combat/test_redesign_scaffold.py::test_redesign_scaffold_keeps_old_mode_and_adds_all_priors`真实RED→GREEN，完整402项通过14.70秒。保护配置未改，M3/M4相对13c9e6d/已验收M3分支diff为空；旧d3基线差异记录于设计§10。
- 动态重设计T0：动作阶段埋点/统一审计/监控汇总，新增`test_motion_action_timing_records_dispatch_execution_and_poll`、`test_audit_uses_observed_minutes_and_reports_debt_and_driveby`真实RED→GREEN；第十一轮表格误差<1%，42腿旧比值1.77665。工作目录完整461项通过16.34秒（含T1–T3并行未提交测试），基线402不减不跳过；dynamic尚未启用，旧清空证据不伪造，新埋点待最终集成重启实测。
- T0提交417a228。T1新增25项，首轮19项缺模块RED，其后重叠窗口/重复die/观测中断/身体遮挡回归RED→GREEN；25 passed，最新完整504 passed（含其它并行模块）。T1真实回放12/45确认，几何不可观测缺口/F122保留。T2新增17项，包含`test_combat_view_extract_preserves_legacy_and_applies_dynamic_leash`真实缺函数RED→GREEN。T3新增20项，用户批准leg=1.0，42腿实录门限失败→通过。详见重设计报告和偏离记录；提交逐项登记在后续行。
- T1提交5f9e424；T2提交588e10b，提交前完整504 passed/21.77s；T3提交7ea24e1，提交前完整504 passed/23.19s。T4提交6469e18，新增16项收益/债务/失败冷却用例RED→GREEN，提交前完整523 passed/22.34s（含未提交T6）。M3/M4相对13c9e6d/已验收M3分支diff为空，d3既有差异如实保留。
- T5新增22项逐跳/安全打断/4次上限/暂停预算/边界暂停/外部stop回归RED→GREEN，单项22 passed。T6新增19项主循环测试：首批13项缺动态接口真实RED，感知失效打断空计时/默认dynamic两项RED，跨层无导航路径仍在本站走位一项RED，其余补充模式优先级与真实P50拓扑窗口检查。基线402只增不减，旧夹具仅一行配置适配、旧断言未改。集成前后完整结果与提交在后续记录。
- T5提交02787c6，提交前完整523 passed/22.50s；T6提交fb3caa2，提交前完整523 passed/22.26s。仅显式暂存自己负责路径，无推送/合并/切分支；保护模块及配置检查通过。
- 独立只读审查6d64741..fb3caa2：六Important、一Minor，审查者完整523 passed/21.99s。主会话修复全部Important；Minor历史债务字段按B6影响升级修复，非延期。新增14项，完整537 passed/23.05s；不称独立复审通过，尚需重新加载及Phase 0/1实测。
- 审查RED→GREEN：test_camp_without_site_still_casts_in_range_during_failure_cooldown、test_dynamic_valid_recovery_frame_cancels_walk_after_platform_changed、test_dynamic_fallen_site_uses_travel_to_return_instead_of_wrong_platform_walk、test_dynamic_engage_walk_is_cancelled_when_its_source_platform_changes、test_dynamic_low_visibility_returns_to_anchor_inside_window、test_debt_status_preserves_historical_peak_after_clear、test_leg_budget_expires_even_when_waiting_on_rope_without_pending_hop、test_real_local_navigation_prediction_matches_m3_target_contract、test_different_actual_motion_edge_is_not_learned_as_predicted_edge、test_audit_uses_final_historical_peak_between_samples_for_b6。另观察恢复横移抢占和无site留守避绳两项失败后修复；补看锚点及线程回收后攻击另两项为补充覆盖。低可见回锚点夹具修正为窗口远端且视野确实不足，避免把已在锚点的补看动作误称回锚点。
- Ruling：实机B4/B8/新B6、真实M3重试/开销/时延、遮挡和轨迹身份、刷新tau/名额机制不由离线回归裁定，按Phase 0→Phase 1收集；T1严格清空缺口保留，T7/T8可选延期。当前bridge.json缺失且src已修改，需用户重启管理员控制台；不自行启动控制台或游戏。
- 审查修复提交2c7d5a6：显式暂存M5的loop/travel/audit、三份对应测试及四份文档；提交前537 passed/23.05s，保护源码/配置与设计基线和已验收M3分支一致，d3旧差异为此前M3修复。重构S0–T6及审查修复全部离线完成，当前m5-combat工作区无其它未提交代码；Phase 0/1等待用户重新加载。
- 记录提交65b90b3，提交前完整537 passed/24.17s。用户已重新加载，Phase 0.1只读120.16秒、273条感知/273条按服务端age_s校验新鲜，可见活怪2–12；固定位置条件受450.5px漂移影响。未启动战斗，结束按键为空；观测数据/视野/HUD/ROI/审计全部保存，phase0-supply.json仍complete=false，不能裁定全图供给或名额机制。见F129/F130，生产src未再修改。
- Phase 0.2a准备：临时M5 local覆盖仅将min_utility设1.0、max_uncleared_s设3600，default及M3/M4保护配置不改。受限300秒采集器在意外选点/越出P39/P50时停止并判试验失效，记录profile；当前宿主无配置热重载，需用户重启加载，结束后恢复本任务创建的覆盖。
- Phase 0.2a完成300.261秒：P50 x=-1900.9固定，21次施法、29死亡轨迹；18次独立MP匹配、最小间隔1.043545秒。后核查发现12个高处范围外死亡，原始5.795/分钟不能当已验证本角色击杀率；出生20两次跨层清债也未独立证实。另45.715秒无按键全景观测未复现。见F131/F132及原始/追加诊断数据，Phase 0保持不完整，不改tau/期限、不改验收口径、不修改生产src。
- 已停止并撤除任务创建的local覆盖，恢复正式0.05/150；旧宿主仍加载驻守配置，需用户重载。准备全景清债采集器，模型45点清空须另做独立录像复核；不把计数阈值自动判为实测完整清债。历史日志/报告保留，仅追加本轮结论。
- 本轮仅记录文档及忽略的运行时采集/诊断辅助文件，没有生产src修改，故不新增行为测试。提交前完整537 passed/27.19s；保护源码相对13c9e6d及已验收M3分支diff为空，physics/motion/topology配置一致。原d3差异仍为此前M3修复153新增/18删除，如实保留。
- 用户重载正式0.05/150配置。R7起点无平台的约38秒尝试停止并保留，调用既有M3回P50后执行600.027秒真正清债尝试。6/14工作点到达、19施法/11估算死亡、4/45模型清空，P27站点停留391.239秒；没有全图清空，Phase 0后驻守/参数标定/Phase 1不执行。原始全景、事件、审计和聚合clearing_attempts追加保留。
- 60秒异常上限修复：只改M5 loop/scheduler；到限且无活动动作时，未确认debt head順延尾部并保留所有债务，首次新建巡回也避开刚超时head；无债且无近期击杀时绕过留守滞回，有连续击杀且无债可长期驻守。无其它可达候选每60秒重试，不冒称清空、不可达或导航失败。见设计§10扩展记录及F134。
- RED→GREEN新增用例：test_dwell_timeout_rotates_unconfirmed_debt_head_without_erasing_debt、test_dwell_timeout_preserves_remaining_debt_order、test_dwell_timeout_without_debt_bypasses_stay_hysteresis、test_dwell_timeout_single_debt_site_does_not_claim_clear_or_unreachable、test_dynamic_dwell_timeout_advances_occluded_debt_site_without_fake_clear、test_dynamic_owed_dwell_limit_advances_even_with_recent_kill、test_dwell_timeout_at_first_debt_build_does_not_reselect_expired_head。另近期击杀例外、动作尚未完成、59.999秒边界共3项补充覆盖。新增夹具中到达会预置nav failures=0的断言已修正，不改旧测试断言。55项动态/调度检查及完整547 passed/27.73s，原402只增不减；本轮源代码在实机停止后才修改。
- 审查边界修复：test_rotated_debt_tour_defers_unreachable_head_without_losing_owed_site真实RED（实际camp而非后续可达site）→GREEN；全部暂不可达保留队列、无债超时仍遵守最低收益阈值另2项补充覆盖。新增合计13项，8真实RED/5补充；58项动态/调度通过，最终完整550 passed/28.05s。保护源码相对13c9e6d和已验收M3分支diff均为空，保护配置一致；d3历史M3差异保留。当前战斗停止/动作停止/按键为空，尚需用户重启验证本次源代码。
- 本次只读审查反馈两个边界：巡回新首点不可达会阻塞后续点，已用上述RED→GREEN修复；无债到限后仍被min_utility挡住是显式收益阈值要求，保留并补测试。不声称修复已经独立复审通过；实机成功仍待加载验证。
- cbf663b经用户重载后，Phase 0.2b复测600.172秒，P27第二次遮挡驻留60.192728秒后真正顺延，保留债务并到site12；上一轮391秒死等链路已有实机修复证据。61施法/44死亡轨迹、12/14工作点到达、模型13/45曾清空，32点最长600.052秒仍未确认；完整清债失败，后驻守/参数标定/Phase 1不执行。原始状态/HUD/556张全景/冻结事件/审计及两个独立诊断保留，summary停止返回时动作尚在退出，另存post-stop-guard确认running/action_running=false、active=[]。
- 本轮用户选择先修订出生身份与清债算法。新增M5_SPAWN_DEBT_REVISION.md设计草案：保留life.id种类，候选集/轨迹历史失效处理，歧义死亡不轮流分配；同类共享组仍不可由累计死亡证明全清。草案列出R1实施边界与10类失败测试，尚未实装，不借此宣称实机达标，也不改变45点B6和3秒空区证据。
- 本轮纯文档/离线诊断，没有生产源码变更；完整550 passed/27.57s，基线402与旧断言保留。M3/M4相对13c9e6d及已验收M3分支diff为空，保护配置一致；d3历史153新增/18删除如实保留。显式暂存本次五份文档，无切分支/推送/合并。独立审查最终结论与上行记录一致：没有其它Critical/Important，修复后未独立复审，不把主会话实机验证当代码复审。
- 用户明确要求进行下一步后实装R1，仅M5 sites/memory及对应两份测试。出生mob_id末尾可选字段与缓存v6、候选历史交集、冲突段/失效/过期处理、死亡种类及位置矛盾拒绝、身份证据事件完成；几何活怪仍阻止所有重叠出生活动区空确认，原3秒/80%及cooldown等保护不改，loop/scheduler不改。活体重新出现超过原0.5秒不拼接历史；相同新鲜重复帧不刷新时间，死亡保留原3秒近期关联。API可选参数兼容修订已登记任务书§5，详细规则见身份修订§7。
- 首批29项26真实RED/3补充，r1-red.xml保留；额外死亡unknown/种类矛盾真实RED及恢复段补充共2项，r1-death-type-red-valid.xml保留；死亡位置/平台矛盾2项真实RED，r1-death-location-red.xml保留。共33新增、29真实RED→GREEN/4补充。早先新夹具hittable非法引用的KeyError不计行为RED，修正后重新确认错误清债；原跨层die回归曾因把采样间隔混入死亡失效而失败，修正实现、原断言不动。
- RED→GREEN用例包括test_identity_known_type_uniquely_clears_overlapping_birth、test_identity_candidates_intersect_continuous_track_history、test_identity_conflict_cannot_rebind_and_clear_another_birth(type/zone/platform)、test_identity_gap_cannot_reuse_pre_gap_unique_origin(invalid/stale_time)、test_identity_death_type_conflict_cannot_clear_known_live_origin、test_identity_death_known_type_must_match_origin_even_if_live_type_unknown、test_identity_death_location_contradiction_cannot_clear_origin，以及种类保存/未知类型/缓存/真实地图共享组候选检查。两份目标测试最终69 passed；完整最终583 passed/23.59s，原550不减、基线402保留；原两份测试所有函数AST/断言相对a0accfe逐项相同。
- 两轮历史同输入只读回放：2875/2865帧旧4→R1 5点，2921/2836帧旧13→R1 14点，第二轮新增6/24但因映射冲突拒绝旧12，第一轮旧20死亡关联也拒绝但仍有空区确认。逐45点完整输出与身份事件在r1-replay；原始实机结果不覆盖，不把净增加当实机达标，不裁定M4或旧清债错。共享同类组仍欠债，Phase 0不完整，不执行后驻守/参数标定/Phase 1。
- 最终主会话源码检查及完整回归通过，未声称新的独立复审。保护源码相对13c9e6d/已验收M3分支diff为空，physics/motion/topology配置一致；d3既有153新增/18删除保留。只显式暂存两源码、两测试、六文档，无切分支/推送/合并。当前bridge.json不存在，须用户启动管理员控制台重载R1后才能开始新的实机取证。


## R1用户重载后的Phase 0取证（2026-10-11）

97f0518在当前仓库m5-combat运行600.172970秒，未修改生产源码。原始证据191302-phase0-clear-tour包含新增memory/sites源码哈希、555全景/10Hz HUD、冻结事件及逐45点身份分析；所有manifest源码哈希一致。停止后独立post-stop-guard验证running/action_running=false、active=[]。完整清债13/45，外部玩家攻击由用户确认，本轮死亡轨迹不算本角色击杀率或供给标定；详见报告/F141–F142，Phase 1未启动。

诊断脚本首次defaultdict遍历产生45个空键，已修成仅计非空清空原因，并对原始事件/tour-analysis断言13点一致；不改原始记录。首次完整回归582通过/1个HTTP连接WinError10053失败，单项复跑1通过、完整复跑583通过28.33秒，保留全部XML（F143）。本轮无新生产行为，不增加镜像测试。保护配置与13c9e6d一致，M3/M4相对13c9e6d及已验收分支为空；d3旧差异来自先前M3修复。只提交M5文档，不推送、合并或切分支。未改src，无需重复要求重启；下一段供给测试需要无人攻击频道。

- 193210 Phase 0.2b：600.030秒/41施法/25死亡轨迹/12工作点/模型12出生点；用户确认后段外部攻击，完整清债和受控供给仍失败。P27第二次到达后168.014秒驻留，单点巡回每60秒重选自己，F144/F145及报告保存原始证据。
- 巡回末点修复：test_last_unconfirmed_tour_stop_timeout_revisits_other_owed_sites、test_single_covering_head_timeout_prefers_alternate_owed_work_window、test_last_stop_timeout_debt_rebuild_does_not_apply_utility_threshold三项决策真实RED→GREEN；另外无其它欠债/其它点冷却/不可达债务保留三项补充。只改scheduler；超时后重建全部当前欠债并后置原点，不改记忆/冷却/清空门限。首次GREEN一项新增断言误将零失败计数字典视作空，修正为无非零失败；旧测试AST/断言不改。调度+dynamic专项64通过4.64秒。
- HTTP复查：两次完整588通过/1失败30.80/30.50秒，WinError10053；单项1通过0.77秒。test_combat_stop_cancels_before_reading_body_and_drains_before_response真实RED（成功响应时请求正文位置0而非2），bridge先停止再消费有界正文后回复，顺序保持停止优先。新增+集成27通过3.11秒，最终完整590通过34.14秒（583+7，4真实RED/3补充）。XML均保留，不改旧断言/不跳过；不扩大为所有网络根因已修复。无新依赖，公开调度接口不变。
- 当前m5-combat，M3/M4与13c9e6d及已验收M3分支diff为空，physics/motion/topology相同；d3旧差异保留。只暂存本轮指定文件，未推送/合并。停止与按键空检查通过；修改src后须用户重启管理员控制台，末点恢复与新HTTP处理尚待实机验证。


## 2026-10-11 三锚点主环与有界临时补巡

用户确认后在当前m5-combat增加独立triangle模块并接入已有dynamic执行器；主环恰好三点，补巡候选不扩主环。POST start追加可选strategy，CLI使用`combat-start --approved --strategy three_anchor`；运行会话不能改策略。未设置参数的旧调用保持旧执行模式及动态调度，默认配置未切新策略。

先失败测试，再实现固定方向、真实到达/三腿进度、服务与往返预算、严格保留出生债务、异常失败/冷却、同ID重新到达、补巡探查公平性及安全地面服务。真实地图静态34/45覆盖；8/45/2/60/120为试验初值，未改清空门限/安全阈值。主环退化恢复从实际回环到达计时，健康主环不会因慢返回跳过B/C；不能靠假到达推进。

最终新增36项（590→626），完整626 passed in50.54s，独立只读审查无剩余Important；原测试AST及保护模块/配置保持。接口约定见M5_REDESIGN_BRIEF新增修订，预算/未实施事项见M5_THREE_ANCHOR_PROPOSAL§7，TDD证据见M5_REPORT本次追加。无新实机效率/清债结论，修改src后按任务书§7由用户重启管理员控制台，再继续Phase 0。


## 2026-10-11 首次三锚点短测后的有界离绳补修

5fa48c7短测163.358秒：P27未到达、P12及补巡P25到达，返回P50失败取消留下R1无平台；约27秒camp没有调用既有M3离绳能力。23施法/23死亡轨迹（归属未独立证明）、模型12/45，未完成主环/全图清债；Phase 0长测未开始，日志/audit保留，停止按键空。

新增_three_anchor_rope_recovery，仅在当前三点策略、新鲜M3/M4确认同绳无平台且有拓扑上端安全站位时，派发一次原Navigator到上端平台+安全walk。使用30秒既有stuck预算，失败/定位不确认/无出口即停；rope_recovery owner独立回收，不记site到达/清空，不抢占恢复动作攻击。新增8项回放（前5真实RED、3补充），另1真实RED修初次補巡占位3腿遥测，main_legs真值0与一次初次许可分离。

完整626→635 passed in51.45s，旧断言保留；保护模块/配置不改。启动规划等锁7225.776ms及两条217ms超周期仍未解决，不隐藏；等待重载恢复实测与未完成Phase 0。

独立只读补修复审：35项专项通过11.45秒；使用真实_submit线程及内存导航器额外验证先navigate再walk、用户停止/失焦取消并释放按键和控制锁，无第二动作，不记假到达/清空；初次许可/真腿数分离通过。最终无剩余Important，未编辑文件或操作游戏。此证据不代替新实机离绳成功率或启动性能验证。

## 2026-10-11 a3c1887重载失败记录与Travel执行衔接补修

短测180.100秒21施法/14估算死亡、模型4/45；清债长测600.168秒58施法/39估算死亡、模型15/45、最长600.070秒，没有完整三段主环。三批补巡均未到达；绳上自动恢复未触发，供给/Phase 0仍未完成。原始两轮与停止检查详见报告，不改口径/不覆盖日志。

src/combat/loop.py仅Travel中间navigate成功返回后不强走理论落点x，实际位置交回Travel重规划；最后工作点walk、combat/patrol/rope_recovery端点walk保持，预算和取消条件不改。回收Travel即flush事件，防止下一visit清队列抹掉失败hop。新增test_combat_travel_execution.py 8项，3真实RED→GREEN/5兼容覆盖；首轮新夹具旧模式travel=None问题及修正后真RED两份XML都保留。78专项通过2.54秒，完整635→643 passed in66.57s；独立只读41专项通过1.13秒，无Critical/Important，额外取消验证导航返回ok也不覆盖已取消失败、无后续walk。

a3c1887旧测试AST未变，M3/M4/default.yaml diff为空，无新依赖；仅本轮明确文件提交、不推送/合并/切分支。当前宿主仍旧源码，按任务书§7由用户重启再先短测衔接；性能启动持锁7秒和清债/供给不可观测性仍未解决。

## 2026-10-11 765ea59重载短测与用户批准的导航预算修订

180.173秒短测40个中间navigate无额外walk、3个失败hop全部保留，P12/P27实际到达且最终walk成功；未完整主环/未到P50，19施法/11估算死亡3.661/分钟、模型13/45、最长180.124秒。启动7540.362ms及209.227/228.513ms超周期仍保留。原M3独立P16→P22三边10.708秒成功、P22→P39两边4.971秒成功，已累计导航惩罚不清，不作受控比较，原始结果/samples/status/13JPEG保存。

用户明确批准有界导航预算先短测。Travel构造增加可选navigation_timeout_s=None，只给显式three_anchor注入combat.stuck_timeout_s；navigate min(30,原Leg剩余)，最终walk/默认dynamic原公式，整段初始预算、暂停/重规划计时、取消/失败/实际到达及改道不学习规则保持。新增5项，3真实RED/2兼容；首次新模式夹具缺status导致错误，仅修新夹具后再观察3预期失败，两份RED XML保留。107专项通过16.95秒，完整643→648 passed in64.22s；独立只读38专项通过1.03秒、无Critical/Important。

765ea59旧测试AST未变，M3/M4及保护配置为空diff。BRIEF接口与ALGO/三点方案偏离记录已追加；只暂存本轮明确文件，不推送/合并/切分支。新预算仍无实机证据，按任务书§7由用户重启管理员控制台后先短测，未完成Phase 0/B6/B8与性能缺口不改口径。

## 2026-10-11 b607680重载实测及当前逻辑审阅

短测180.163秒多边导航15.933秒成功，但首补巡插入并最近入口返回，仍未完整环；计划300秒验证在124.783秒因游戏测谎UI感知超时停，按键空。两轮模型12/45、11/45及未独立归属死亡9、12保留，不称效率或清债通过；没有新源码改动。

用户要求先提交当前代码、列出实际巡逻/攻击逻辑。b607680已是当前源码提交，新增M5_PATROL_LOGIC_REVIEW记录首次补巡/最近入口/失败跳点导致主环缺段，以及每Leg四次移动暂停额度导致长walk忽略范围候选。原快照与动作交集18/45个采样，缺完整ground/feedback门控，不当B4最终计数。报告/FINDINGS F161–F164只追加证据，保持停止，等待用户审阅算法，不运行新的巡回。

本次提交前重新完整验证：648 passed in63.43s，XML保存为.runtime/combat/bounded-navigation-live-record-full.xml；源码与config/default.yaml相对b607680无差异，M3/M4未改。此次只提交四份说明/记录文档，不推送、不合并、不切分支。


## 2026-10-12：G1–G6通用扫荡离线交付

以用户文档提交5196db7为基线完成本轮实现，保持m5-combat，无worktree/切分支/reset/stash/推送/合并。新模块、配置关闭方式、审查修复、七图表与待实机项见[M5_GENERALIZATION_IMPLEMENTATION.md](M5_GENERALIZATION_IMPLEMENTATION.md)。按用户明确指示同步修订G1文档的静态/有效双指标：逐出生点列出剔除/不可达，报告E_max及剔除后上限，用相对95%与主环覆盖下限验收。

先写失败测试再实现，原测试文件未改。94项新增参数案例后最终763 passed/96.72s，XML为.runtime/combat/generalization-relative-final.xml；独立只读最后13项通过/19.66s。M3/M4相对5196db7无本轮修改；保护配置一致，d3c2f05历史M3修复差异保留。真实本图与六张可刷怪图满足修订后的离线覆盖性质，无出生点图明确拒绝。

G2整段回放仍缺历史实际Pose；R2–R7、R9无新增实机证据，R10只完成本轮报告/审查部分。实机采集脚本仍在本机runtime，已添加R2/R3/R6/R9阶段、固定时长和全部源码/配置哈希。本机local.yaml准备R2_main_only；审查后两段均关闭在线成本、风险输入和重建，仅补环频率不同，正式配置位于config/experiments/；默认仓库配置保留adaptive。重启管理员控制台后先做只读预检，未连接或已有控制动作时不得启动采集。

审查修订新增6项测试，本机local保留时完整769 passed/98.54s。测试默认配置隔离，显式目录仍支持local覆盖；crowd默认一圈过期，age/gain后备不变；路线缓存默认最多32份。固定成本下τ=10/20/40均不改变本图路线，下限0.5/0.7才分别得到55.660/115.012秒主环；两段R2不能标定最优覆盖下限，未加该对照前backbone_calibrated保持false。详见通用化实施报告。


## 2026-10-12：R2第一段实测

固定主环300.195秒完成4圈，78施法、71估算死亡，按本角色施法≤2.5秒归属计69只、13.791只/分钟；逐分钟14/13/15/13/14。补环/跳点/导航失败/超周期均0，max_tick75.84ms。严格MP匹配54/78仍待核查；完整干扰复核和R2第二段未完成，不判R3或标定通过。完整数据见M5_REPORT及runtime audit。已准备第二段每圈补环配置，主补点序与第一段完全一致，待用户重启管理员控制台加载。此次仅追加记录，无源码变化。


## 2026-10-12：R2第二段失败记录

每圈补环试验在143.992秒因perception_timeout停止，固定主补点序与第一段相同。计33只归属死亡、37施法；主环24只/66.994秒，补环9只/76.979秒，未完成补环或300秒。感知峰值618.53ms、2次遮挡恢复、1次补跳；决策峰值95.478ms，严格MP匹配17/37仍未通过。原始134帧/HUD/事件及复算审计保留，R2完整配对与刷新标定未完成，R3未开始；仅追加报告，不改M3/M4及门限。


## 2026-10-12：授权修复玩家识别慢路径

只在用户明确授权下修改M4 player.py，扩大搜索按阶段预算分帧，仍只用当前帧证据且保持识别门槛。M5增加玩家证据门控和平台边缘向内恢复，原0.5秒/5秒门限不变。11项新增回归后完整780 passed/114.31s；134帧离线P95玩家搜索516→166ms，识别结果121张和坐标一致。未实机复测，需重启控制台后复测；正式R2两段须同新版本。细节、关闭开关和软预算限制见通用化实施报告。


## 2026-10-12：感知修复300秒实机复测

051d297重载后每圈补环实测300.112秒，2次遮挡恢复成功、补环完成1次、无感知超时，60归属死亡/90施法（11.996只/分钟）；停止后动作与按键为空。1384张不同感知采样帧峰值468.660ms，但仍有stale快照；决策峰值340.659ms集中ground_and_kills，R7不通过。严格MP匹配65/90，完整画面复核仍待完成。原样本保留，正式R2需同版本主环对照；local已准备main_only和缓存，仍需用户重启。完整数据及限制见M5_GENERALIZATION_IMPLEMENTATION。


## 2026-10-12：同源码主环300秒配对补测

985c615（相对051d297仅报告变化）重载主环配置运行300.114秒，61施法、54估算死亡中52归属，10.396只/分钟；3圈、补环0、无超时/导航失败/跳点。与此前补环段源码及点序一致，仅补环频率不同。决策峰值77.406ms；整体感知采样仍有一帧524.490ms，随后恢复，原门限保持。严格MP匹配45/61，完整画面复核仍待完成。两段时长数据齐全，但起点/积怪未统一，观察补环多1.599只/分钟不作因果结论，τ/名额/覆盖下限未标定；上一轮340.659ms决策峰值仍待定位，R7/R3未通过。phase0-supply保留旧失败并追加同源码配对审计，本轮仅更新报告。
