# M5 通用扫荡实现与待验收项

2026-10-12。开发基线为用户文档提交 `5196db7`，分支保持 `m5-combat`。按用户后续指示修订`M5_GENERALIZATION_PLAN.md`的G1覆盖口径，不推送、不合并，不改 M3/M4。

## 实现范围

| 项目 | 实现 | 验收状态 |
|---|---|---|
| G1 | 强连通工作组；游走区覆盖按出生点取最大值去重；刷新饱和速率；先满足最低覆盖、再按速率插入；补环边际成本剔除；保留完整平台横扫弧；静态与有效覆盖分别审计 | 本图和六张可刷怪图满足静态完整性、相对95%收益及主环下限；43绝对门限已按用户指示修正 |
| G2 | 接入 CostModel；实际 motion_steps/walk timing 学习、停止保存；实时导航预算；后台生成、圈边界安装；新图校准圈 | 历史逐跳回放完成，E2–E5整段比值证据不足；实机标定待做 |
| G3 | 轻量出生点记忆；只在圈边界评估收益/crowd/age；补环前后两圈对照事件；回程计入补环；单点主环用定时周期 | 合成/接线测试完成；600秒击杀效率待测 |
| G4 | combat.skill；方向技能只对行进前方施法；站定转向补打；左向判定框与原点镜像；主环双向、补环单向有效覆盖 | 离线完成；换职业/技能后需实机验证 |
| G5 | 风险位置聚类、停止保存；生成时避让但不降低游走区有效覆盖；不可避免标记；已知台阶提前补跳；foothold建议清单 | 离线完成；实时新增风险在停止保存后参与后续生成，第二图实机待测 |
| G6 | 原子JSON缓存；地图/拓扑/技能/配置/成本/风险/算法签名；启动锁外准备；后台重建；正式七图CLI | 锁外准备、取消竞态与坏缓存恢复测试完成；实机首tick及600秒max≤200ms待测 |

新增模块位于 `src/combat/sweep_{adaptive,cache,hazards,learning,skills}.py`。`SweepRoute` 原接口和 legacy 对照点序保留；`dynamic`、`three_anchor` 的默认调度不变。单点主环不能按每个tick计圈；从环尾接入不能把未走完的首段计为校准圈。补环统计在实际回到主环首点时结束，包含末点到主环的回程，单点守点同样收段。

`action_result` 新增 sweep 动作名、派发时实际起点和目标点，供后续严格回放 CostModel。按角色归属计数另报 `attributed_kills`，口径为估算死亡距上次施法≤2.5秒；原 `stats.total_kills` 不替代它。主环/补环分段与 `tower_effect` 也使用归属计数。每个新的 sweep 会话清零上轮 tick 峰值，施法冷却仍跨会话保留。

配置对照：`backbone: legacy`、`online_costs: false`、`tower_trigger: laps`、`skill_generalization: false`、`hazard_enabled: false` 可分别关闭新行为。`tower_every_laps: 0` 只在 laps 模式关闭补环；adaptive模式由三条条件决定。`rebuild_threshold: 0` 关闭会话内重建，仍可记录成本样本。

## 本图结果与修订后的覆盖口径

默认参数 τ=10秒、kill_cost=1秒、最低覆盖0.5，尚未由R2标定。`backbone_calibrated=false`，`tau_calibrated=false`。

103010000主环平台为 P39/P50/P25，点序为 P39→P50→P50→P25→P25→P39；每个长平台至少保留一条完整横扫弧。补环平台为 P38/P23/P22/P20/P16/P13/P12。P15无新增有效收益，P4边际成本超限，均在dropped明确列出。

| 指标 | 结果 |
|---|---:|
| 出生点总数 | 45 |
| 静态主环/主补合计覆盖 | 27/44 |
| 有效主环 E_main | 20.847749 |
| 有效主补合计 E_total | 37.008891 |
| 工作组全单元 E_reachable | 37.624593 |
| E_max（同E_reachable）/剔除后e_max_retained | 37.624593/37.008891 |
| 静态完整/有效收益95% | true/true |
| 最低覆盖是否满足 | true |
| 主环/补环预测秒数 | 58.135787/70.001107 |

静态覆盖是平台安全地面上可打到的出生坐标，E按实际扫荡单元与出生点游走区比例计算。全12单元E_max为37.624593，不能与旧口径43/44混用。用户已确认这是开发文档的口径错误，并授权拆成两项：①静态覆盖工作组全部出生点，扣除明确剔除且不再可打的点；②`e_total≥0.95×e_max_retained`及`e_main≥main_min_coverage×E_max`。本图静态44/45，丢失的spawn29/P4逐个列出；冗余P15单元虽被移除，其出生点仍被覆盖，继续参与静态完整性检查。E只作路线收益与相对质量指标，不作跨地图绝对覆盖门槛。测试使用每张地图自己的上限，同时验证种子、收益最高两单元、去重上界、τ性质与完整横扫弧。

## 七图离线评估

来源：`scripts/sweep_plan.py --all --from-bundle --rebuild --report`，使用CostModel当前先验/可用缓存。只读Bundle，生成文件留在`.runtime/map-eval/`。预测耗时与模型速率均不是实机击杀证据。

| 地图 | 出生点 | 静态主环/总量 | 有效E主环/总量 | E_max/剔除后 | 主环/补环秒 | 不可达组数 | 结果 |
|---|---:|---:|---:|---:|---:|---:|---|
| 100040000 | 39 | 26/37 | 21.601/29.625 | 30.273/29.625 | 152.55/186.98 | 0 | 三项覆盖满足；主环E超过原9 |
| 101010100 | 43 | 16/16 | 15.622/15.622 | 15.622/15.622 | 23.87/0 | 3 | 三项覆盖满足；缺失方向已列出 |
| 102010000 | 36 | 23/23 | 22.974/22.974 | 22.974/22.974 | 52.41/0 | 3 | 三项覆盖满足；缺失方向已列出 |
| 103000101 | 64 | 36/64 | 35.661/63.183 | 63.183/63.183 | 77.16/147.04 | 0 | 三项覆盖满足 |
| 104040000 | 40 | 22/40 | 19.376/34.288 | 34.288/34.288 | 40.20/66.67 | 0 | 三项覆盖满足；建议第二图 |
| 104040001 | 76 | 49/76 | 45.251/72.251 | 72.251/72.251 | 65.35/83.37 | 0 | 三项覆盖满足 |
| 105040300 | 0 | — | — | — | — | — | Bundle无怪物life；no_reachable_spawn_group |

准确结果为6张可刷怪图生成路线、1张无出生点明确拒绝，不能写成“7图全部通过”。CLI批量命令因此返回1，summary保留这项错误。六张路线都满足静态完整、有效收益95%及主环下限；不可达分组不导致停止其余地图。JSON保留逐个spawn_id及其平台、剔除/不可达原因、是否仍覆盖，另有缺失方向和风险簇。100040000真正剔除spawn13/P1和spawn35/P41；其余图的冗余剔除不产生静态丢失点。Markdown区分静态数、有效E、各图E_max与剔除后上限；legacy同样输出诊断。

## 验证与审查

关键行为均先观察失败测试再实现。最近RED→GREEN包括：单点回程收段、在线成本变化反映导航预算、CLI有效E字段/标签、action_result实际起终点、会话tick峰值重置、legacy有效分母。旧精简配置在legacy诊断扩展中曾出现`point_span_px`缺失回归；修正生产默认值，旧测试未改。失败XML和最终通过XML均留在runtime，不跳过失败、不减原669项基线。

最终完整回归：`.venv/Scripts/python.exe -m pytest -q -p no:logging --junitxml=.runtime/combat/generalization-relative-final.xml`，**763 passed in96.72s**，原669项不减，新增94项。先前758项完整通过后，按用户修订口径新增逐点审计测试及4个坏缓存参数案例。最后一次独立覆盖复核13 passed/19.66s，无新增重要项。独立只读审查曾复现并协助修复：方向框左向镜像、风险避让损失有效覆盖、坏缓存元数据、短环floor导致重复重建、不同怪物种类误计crowd、补环回程漏计、拆断横扫单元、单点守点边界。审查未进行实机操作。

M3/M4保护：相对本轮基线`5196db7`，`src/motion`、`src/topology`、`src/perception`差异为空；physics/motion/topology三段配置与基线一致。任务书要求的`git diff d3c2f05`本身已有历史M3修复：controller/navigator共153增18删，不是本轮引入。保留该历史差异，不回退已提交修复。

G2历史证据：`.runtime/combat/g2-history-replay.json`记录第十一轮42段相邻静态锚点估计，actual/predicted中位1.0191、MAE1.4842秒。这不是实际起点测量。E2/E3/E3重测/E4/E5分别23/22/29/19/39条导航记录，可学习34/31/44/26/65个实际hop；旧日志缺发起Pose和目标，不能严格复原整段predict_leg比值，故不判G2整段回放验收通过。后续使用新增遥测补齐。

## 继续实机前的准备

只读status/perception/combat-status预检保存在`.runtime/combat/generalization-preflight.json`：当前缺少`.runtime/bridge.json`，未能连接控制台，没有发键或启动战斗。源码改动后必须由用户重启管理员控制台；这来自开发任务书§1第6条。重启后再次检查允许控制、管理员、前台、感知有效和没有已有动作，才开始采集。

本机采集脚本`.runtime/combat/sweep_live_trial.py`已加入R2_main_only、R2_tower_every_lap、R3_round_A/B、R6_recovery、R9_calibration/trial。R2强制300秒、R3强制600秒、R9校准120秒/试跑600秒；manifest记录全部新增模块、实际扫荡/刷新配置和技能，local配置存在时也冻结哈希。仍需录像复核无人干扰、归属死亡和MP，不能凭启动成功判定验收。

R2配对配置正式位于`config/experiments/r2_main_only.yaml`和`r2_tower_every_lap.yaml`，本机runtime保留同步副本。两段均关闭online_costs、hazard_enabled和路线重建，仅tower_every_laps分别为0/1；不读取变化的成本表或风险文件，主环与补环点序固定。CLI也遵守online_costs开关，预生成与线上准备使用相同成本。每次应用配置后均由用户重启管理员控制台，不能只改磁盘配置就假定旧进程已加载。R2不作为G2在线校准或G5实机验收。

本机`config/local.yaml`已同步修订后的R2_main_only片段并预生成缓存。该文件不提交；仓库default.yaml仍为ratio/online_costs/adaptive。默认配置下本图主环预测58.14秒；R2固定离线成本下预测55.66秒，两段一致。R2第二段和R3配置尚未应用；R3恢复online_costs/hazard_enabled后需重启，且清楚记录参数是否真正标定。

```powershell
# R2第一段配置：laps、tower_every_laps=0、rebuild_threshold=0。
.venv/Scripts/python.exe .runtime/combat/sweep_live_trial.py --phase R2_main_only --duration 300
# 第二段换成every_lap配置并重启后：
.venv/Scripts/python.exe .runtime/combat/sweep_live_trial.py --phase R2_tower_every_lap --duration 300
# 受控标定完成后恢复adaptive，填入实测参数并重启，再连续两轮：
.venv/Scripts/python.exe .runtime/combat/sweep_live_trial.py --phase R3_round_A --duration 600
.venv/Scripts/python.exe .runtime/combat/sweep_live_trial.py --phase R3_round_B --duration 600
```

R2尚无新数据，不能产生phase0-supply拟合结论；R3/B8仍未达标（此前E5为10.1只/分钟），R4响应、R5清空间隔、R6补测、R7性能、R9第二图和R10最终验收均待后续实机/用户确认。G4/G5只完成离线部分。2-opt为文档可选项，本轮未实现。

## 审查后修订：控制变量与测试配置

此前763通过是在应用local.yaml之前测得；用户复测762通过/1失败，本轮已直接复现`test_calibration_and_rebuild_require_boundary_and_samples`被本地rebuild_threshold=0污染。新增tests/conftest.py，在测试收集前给默认load_config使用仅含仓库default.yaml的临时目录；显式指定目录仍测试真实local覆盖。生产加载行为不改，本机local保留。修订后完整回归769 passed in98.54s，较此前新增6项；XML为.runtime/combat/r2-review-fixes-full.xml。独立只读针对性回归11 passed/6.71s。

R2参数扫描（固定离线成本）：下限0.5、τ=10/20/40时均为P39/P50/P25，55.660秒；下限0.7时三种τ均为9个平台主环、115.012秒、补环为空。原始结果保存在.runtime/map-eval/r2-parameter-sensitivity.json。这段参数区间主要由覆盖下限决定路线；不把“非递减”测试解释为τ必须改变主环。两段频率对照不足以标定覆盖下限，也不能验证τ对路线的影响；若R3前不加不同覆盖比例对照，报告须明确下限仍是假设，backbone_calibrated保持false。

crowd观测按最近一圈主环耗时过期，保留原观测/年龄/fresh诊断，过期不关闭age/gain后备。缓存新增默认32份上限，保留当前计划和最近缓存；只清理当前目录匹配命名的JSON，不递归、不处理符号链接和其它文件。


## 2026-10-12：感知超时修复（基线389493c）

用户明确授权本次对M4玩家识别作最小性能修复，保持识别门槛、0.5秒新鲜度和5秒停止门限；仅src/perception/player.py是受保护目录的授权例外。src/motion、src/topology与physics/motion/topology配置未改，M4怪物识别/投影/攻击逻辑未改。

失败样本的玩家名牌识别在局部/中心搜索失败后叠加全屏粗检和原尺度回退，单帧慢路径造成感知结果发布时已过期。新perception.player.search_budget_ms默认80，是搜索阶段之间的软预算：完成当前阶段仍无共识且超预算，就保存剩余搜索区域，下一张当前帧继续搜索。仅保存区域/尺度，不保存旧图、投票或分数；缺证据返回found=false且不输出几何。识别分数、颜色、投票、候选数规则保持原样。图像尺寸改变时重启区域搜索，成功后清空待搜索区域，0关闭分帧并保留同帧全部回退。不能抢占单次OpenCV调用，因此80ms不是整个识别函数的硬上限。响应数组的NaN处理改为原地执行，减少完整矩阵复制。

M5 sweep.require_player_evidence默认true：当前帧必须识别到玩家才能刷新最后有效感知时间；新鲜帧中found=false也进入原遮挡恢复，避免优化后持续新帧让会话无限盲走。false恢复原只看帧新鲜度的口径。sweep.recovery_from_edge默认true：在新鲜M3定位、确认落地、平台实际范围内的边缘缓冲区允许向平台安全区内横移；平台外、绳上、落地未确认仍拒绝，dynamic/three_anchor保留原边缘规则。恢复仍最多120px、每次失效仅一次，并受原5秒总期限约束；false关闭该边缘例外。

RED证据为perception-budget-red.xml（2失败）、perception-edge-red.xml（2失败）、perception-fresh-occlusion-red.xml（1失败）。搜索预算夹具最初注入不存在的模块属性失败，修正新夹具后再观察真实行为RED；未把夹具错误当实现失败。新增11项后完整780 passed in114.31s，XML为.runtime/combat/perception-timeout-full.xml；95项联合专项通过，之后增加尺寸改变/颜色门控2项亦纳入全回归。

.runtime/combat/perception_timeout_replay.py对第二段134张同序列场景比较389493c与新代码：玩家搜索平均58.597→30.797ms，P95 516.306→166.333ms，峰值554.438→360.654ms，超过500ms帧10→0。两边均识别121张，原能识别的帧无新增漏检，中心坐标最大差0px，8张搜索被分帧。输入为JPEG75的690行场景补零HUD至768行，只用于热点与耗时对照，不能替代完整无损帧召回标注或实机验收；统计仅玩家搜索耗时，不冒充整体感知耗时。原样本、阶段profile和timeout-budget-replay.json均保留。

采集脚本manifest新增玩家识别源码哈希。实机尚未复测，控制台需由用户重启加载代码/配置。先复测每圈补环300秒观察原遮挡段；修复改变了感知和恢复行为，正式R2配对需在相同新版本重测两段，并记录初始状态差异。此前143.992秒超时样本不回写为通过；R2、MP匹配问题与R3均仍未验收。


## 2026-10-12：051d297感知修复实机复测

用户重启管理员控制台并确认就绪后，以固定每圈补环配置采集`.runtime/combat/20261012-110255-sweep-R2`，事件日志为`20261012-110257-221133-events.jsonl`。启动前管理员/允许控制/前台/无动作检查通过；一次前台瞬时不满足的启动尝试在预检阶段终止，未启动战斗。随后正常运行300.112秒，由采集器按时停止，stop_reason=user_stop；停止后另读状态确认running=false、action_running=false、按键为空。manifest冻结051d297及玩家识别源码哈希。

本轮90次施法、60次估算死亡均满足距此前本角色施法≤2.5秒，计60只、11.996只/分钟；五分钟为16/14/5/8/17只。行走/站定/停步施法为73/9/8次，占81.11%/10.00%/8.89%。主环2圈、补环完成1次，跳点0、导航失败0；10条sweep_stop_cast是主动停步施法，不当导航失败。按5Hz快照分段，主环185.350秒47只（15.214只/分钟）、补环114.752秒13只（6.797只/分钟），边界归属有约一个采样周期误差。第一补环按事件阶段边界为105.684秒11只，末尾第二补环未完成计2只；分段统计包含开局接入及末尾残段，不能当两条完整环的对照。pair-audit的lap_ends_s仅按phase/next_index筛选，包含开局残段及补环回程，183.602秒差值不能当纯主环圈时。

约140.998秒P23、187.062秒P16各触发一次player_occlusion_recovery，恢复动作均成功；之后依次经过P13/P12并回到主环，没有再触发perception_timeout。1412个快照包含1384张不同感知frame_id；按不同帧统计，整体感知处理均值88.325ms、P95 131.910ms、峰值468.660ms，采样帧中超过500ms为0；采样FPS最低2.7。46张未识别到玩家，其中31张为搜索分帧、15张为缺少一致证据；32个快照仍标记stale，不能称完全没有过期。此为整条感知的采样数据，不能与此前JPEG回放的玩家搜索耗时混用，也不保证未采样帧没有更高峰值。原0.5秒新鲜度、5秒停止门限保持。

决策循环仍有一次340.659ms峰值，事件分解为ground_and_kills 339.904ms、perception_and_health 0.438ms；它发生在约22.466秒，与玩家搜索耗时分开记录。尚未定位这一阶段的具体慢调用，不判R7性能通过。HP最低1330/1344；严格MP下降匹配65/90（72.22%），未匹配不直接判施法失败，MP验收仍待复核。282张场景JPEG、HUD及快照采集错误为空，小地图other_yellow观测均0，完整独立画面干扰/死亡复核尚未完成。

本轮main/tower点序和T_main55.660秒/T_tower64.629秒与旧第一段逐项相同，但感知/恢复代码版本不同，不能混成正式同版本R2配对。原第一段及143.992秒失败样本保留；phase0-supply.json追加retry_after_051d297，complete、tau_calibrated及backbone_calibrated仍false。R3尚未开始。下一步同版本重测主环300秒：本机local.yaml已切换仓库r2_main_only配置并预生成缓存，磁盘配置尚未由旧控制台加载；按任务书§1第6条，仍需用户重启管理员控制台。


## 2026-10-12：同源码主环对照与R2配对记录

用户再次重启管理员控制台并确认就绪后，运行固定主环配置300.114秒，记录`.runtime/combat/20261012-111513-sweep-R2`。本轮HEAD为985c615，它相对051d297仅追加报告；与上一轮补环manifest逐文件比较，采集的源码/default.yaml哈希全部一致，仅local.yaml不同。sweep配置仅tower_every_laps为0/1，其余配置、spawn和技能相同；运行时main/tower逐点及T_main55.660秒/T_tower64.629秒相同。预检管理员、允许控制、游戏前台、感知有效且无动作均通过。采集器满时停止，stop_reason=user_stop；另读状态确认战斗/动作停止、按键为空。

| 指标 | 同源码主环 | 同源码每圈补环 |
|---|---:|---:|
| 时长（秒） | 300.114 | 300.112 |
| 施法 / 估算死亡 / 归属死亡 | 61 / 54 / 52 | 90 / 60 / 60 |
| 归属速率（只/分钟） | 10.396 | 11.996 |
| 逐分钟归属死亡 | 16 / 7 / 7 / 9 / 13 | 16 / 14 / 5 / 8 / 17 |
| 主环圈数 / 完成补环数 | 3 / 0 | 2 / 1 |
| 严格MP匹配 | 45/61（73.77%） | 65/90（72.22%） |
| 决策峰值（ms） / tick_overrun | 77.406 / 0 | 340.659 / 1 |
| 感知采样峰值（ms） / 不同帧超过500ms | 524.490 / 1 | 468.660 / 0 |
| 采样FPS最低 | 3.8 | 2.7 |
| 遮挡恢复 / 导航失败 / 跳点 | 0 / 0 / 0 | 2 / 0 / 0 |

主环本轮54次估算死亡中2次超过此前本角色施法2.5秒窗口，剔除后52只；不采用状态总死亡数54作为效率。行走/站定/停步施法52/0/9，占85.25%/0%/14.75%。11条sweep_stop_cast为主动中断移动施法；3个完整主环周期86.719/71.977/72.662秒，开局9.050秒接入残段不单独计圈。主环分段约300.100秒、52只（10.397只/分钟），补环段不存在；不能填补环速率0代表经过补环。

1415个快照包含1403张不同感知帧，整体处理均值71.786ms、P95 115.930ms、峰值524.490ms；约15.466秒采样到这张峰值帧，player.found=true，但发布年龄0.606秒、stale=true，随后恢复，未perception_timeout。8个快照stale，14张玩家失检（12张搜索分帧、2张缺证据），没有触发遮挡恢复。这说明阶段间软预算并不保证整体感知每帧≤500ms；原0.5秒/5秒门限保持，不能把本轮描述为完全无慢帧。HP最低1331/1344，283张场景及HUD采集错误为空，小地图other_yellow观测均0；MP未匹配和完整独立画面干扰/死亡复核仍待完成。决策峰值主要在sweep_dispatch_and_events 76.800ms，本轮300秒内未超200ms，但不满足R7要求的600秒，也不能消除上一轮340.659ms问题。

两段同源码300秒数据已齐，配对审计保存在`.runtime/combat/r2-same-version-pair-051d297.json`，phase0-supply.json追加same_behavior_version_pair_051d297与duration_pair_complete=true，旧第一段/超时样本仍保留。实际顺序为补环先、主环后，启动相隔738.774秒；补环段第一快照为P14 x546.4，主环段为P39 x-1664.7，初始积怪未统一。观察差异为补环多1.599只/分钟，但可见活怪只是局部视野，不能据此证明名额机制、拟合τ或把差异全部归因于补环。R2标定complete、tau_calibrated、backbone_calibrated及quota_mechanism_proven仍false；main_min_coverage仍为默认假设，R3未开始。后续需受控刷新观测与MP/完整画面复核，并继续定位决策慢峰值；本机仍保留main_only配置，本轮没有源码修改。


## 2026-10-12：决策341ms峰值的细分诊断（基线73f8176）

回查110255样本，3458.4118072这一tick记录estimated_kill(track12)，随后tick_overrun为340.659ms，ground_and_kills占339.904ms。该阶段同时包含M3定位读取、GroundMonitor（含锁）、死亡扫描、core.emit及JSONL打开/写入/关闭；原记录不能区分具体慢调用。对相同小事件在本机runtime重复同步写入2000次，平均0.204ms、P95 0.332ms、峰值0.643ms，未复现341ms。因此尚不能把历史峰值判为磁盘、界面或落地锁问题，本轮也不声称完成性能修复。

新增combat.profile_tick_details，仓库默认false。本机诊断时启用，status新增tick_profile_enabled、last_tick_profile与max_tick_profile；后者保留最慢墙钟tick的同轮细分证据，不被随后快tick覆盖，新sweep会话清零。tick_overrun同样保存profile。细分记录定位读取、落地判定、击杀观察、界面事件发送、JSON序列化、文件打开/写入/关闭的墙钟耗时、当前线程CPU耗时和调用次数；键带所属阶段前缀。kill_observation包含其事件输出子区间，两层不能直接相加。CPU明显小于墙钟只能提示等待/调度等因素，仍不能直接证明某把锁或某个设备是根因。

细分只接收当前决策线程的调用，异步施法线程读取落地状态不会混入；超时事件自身的输出不递归计入本轮profile。总体tick计时/200ms门限和原有超时记录口径保留，详细区间从感知阶段开始，先前gate/worker仍看原phases_ms。本轮没有改M3/M4源码、physics/motion/topology、识别门槛、0.5秒新鲜度或5秒停止门限，也没有改变攻击、恢复和死亡计数行为。

新增10项测试先观察RED（decision-profile-red.xml、decision-profile-kills-red.xml），分别注入定位/落地/击杀观察/界面/文件打开写入关闭延迟，核对墙钟与CPU归属、事件落盘顺序、开关、峰值保留/重置和工作线程隔离。完整790 passed in94.42s（decision-profile-full.xml）；新增启用状态字段后最终专项10 passed/0.50s（decision-profile-final-focused.xml）。

离线前半段回放使用原1412快照重复3次，每组4236 tick；73f8176/新代码关闭诊断/开启诊断均计180次死亡。均值0.0184/0.0251/0.0281ms，P95 0.0269/0.0329/0.0467ms，峰值0.5065/13.0290/0.7123ms，保留关闭诊断组的偶发峰值。这里使用内存驱动、恒定HP和空派发，实际runtime写盘但界面接收器为内存列表；只用于检查诊断开销，不模拟实机界面/锁竞争，不能代替R7或证明341ms消失。输出位于.runtime/combat/decision-peak-probe/。

正式诊断配置config/experiments/r7_tick_profile.yaml已应用本机local.yaml：profile_tick_details=true，固定离线成本/路线、每圈补环，风险学习和重建关闭。路线已预生成，P39/P50/P25主环与既有点序一致，预测55.660/64.629秒。采集脚本新增R7_tick_profile阶段并要求600秒，manifest记录诊断开关，预检校验控制台status的tick_profile_enabled，防止磁盘已改而进程未重载。命令为`.venv/Scripts/python.exe .runtime/combat/sweep_live_trial.py --phase R7_tick_profile --duration 600`。当前只读状态确认仍是旧控制台（缺新字段），战斗/动作均停止、按键空；按任务书§1第6条，须由用户重启管理员控制台后采集真实细分证据，再针对确认的慢调用修复。R7与341ms根因仍未关闭，R3未开始。

## 2026-10-12：第二图改为106000130，仅做功能验证

用户调整范围：本图每圈补环符合日常巡逻，暂停R2刷新/名额标定与R3效率追求；第二图从104040000改为106000130，只核对遇怪攻击、路线规划执行、偏离或受阻后的纠偏恢复。先跑120秒，按缺失的功能证据补测。允许普通频道，记录外部玩家；不以击杀数、刷新或原正式性能门槛判本轮通过。原验收缺口仍保留。

新增data/maps/106000130/map.json和minimap.png，以及2130100、3210100、3210800三种怪物模板（10/12/9帧），逐帧PNG摘要与meta一致，检测器实际载入24个代表模板，无资源错误。配置config/experiments/r9_functional_106000130.yaml已应用本机local：map_id=106000130，每圈补环，固定离线成本/路线，关闭风险学习/成本重建/校准圈，开启细分计时。没有修改攻击门控、导航、纠偏或识别源码及保护配置。

离线主环平台顺序P9/P10/P20/P18/P14/P13/P15/P17/P21/P8，补环P6/P3。主环预测67.855秒、补环26.466秒，主环静态58/62，全环62/62；E_main=55.391、E_total=59.391、E_max=59.857、剔除后上限59.391。P5/P19/P16独立单元被剔除，但对应出生点均仍被其他单元静态覆盖，未漏出生点、无不可达分组。主环闭合及补环出入合计18段均有拓扑路径；21个平台中点均可规划返回当前主环目标。这些是离线模型结果，不表示实机到达、实际清空或纠偏已通过。

审计输出.runtime/combat/r9-106000130-preparation.json，路线报告.runtime/map-eval/r9-106000130/；重复加载命中缓存。完整790 passed/90.10秒（r9-106000130-full.xml）。采集脚本新增R9_functional阶段，manifest记录map_id和三项功能目标，关闭效率验收标记并检查控制台诊断字段。命令：.venv/Scripts/python.exe .runtime/combat/sweep_live_trial.py --phase R9_functional --duration 120。该脚本仍在忽略的.runtime目录，本次未将其移入仓库。

实机核对时须区分：平地walk施法保持方向键，斜坡停打取消walk等落地；从录像确认技能本身是否停步、施法结束能否继续巡逻，不能用walking_casts计数推断取消了方向键。当前只读预检因缺.runtime/bridge.json无法连接，无实机启动；需用户切到106000130并按开发文档§1第6条重启管理员控制台后再预检。首次短测未发生纠偏时明确记为未观测，追加有偏离证据的短测，不能记作通过。
