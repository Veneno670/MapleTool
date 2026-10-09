# 开工前确认清单（2026-10-09）

状态：⬜ 待确认 ✅ 已确认

## A. 需要用户拍板

| # | 事项 | 结论 | 状态 |
|---|---|---|---|
| A1 | 管理员控制台 + 本地白名单桥接方案（D14） | 采用 | ✅ 默认 |
| A2 | 急停 / 暂停全局热键 | 不做；保留控制台急停按钮 + 游戏窗口失焦即释放全部按键 | ✅ |
| A3 | 键位表 | 跳跃 ALT、雷电术 A、绳梯用方向上/下；无拾取键、不使用瞬移 | ✅ |
| A4 | HP/MP 处理 | 不做自动吃药，不做 HP 报警 | ✅ |
| A5 | 首个验收地图 | 废都南方工地 103010000（世界 4670×2065，canvas 291×129） | ✅ |
| A6 | 游戏界面固定状态：窗口模式 1366×768、小地图展开、UI 位置不变 | 固定不动 | ✅ 默认 |
| A7 | Windows 显示缩放 / 多显示器 | 实测 DPI 96（100%） | ✅ |
| A8 | 项目内 `.venv` | 建 | ✅ 默认 |
| A9 | 本地 Git 仓库（不推送） | 初始化 | ✅ 默认 |
| A10 | 异常情况 | V1：释放按键 + 停机 + 报警。后续接入测谎仪检测（仅检测与提醒人工处理）与断线重连 | ✅ |
| A11 | 截图与日志 | `.runtime/`，自动滚动删除，上限 5GB | ✅ |

## B. 需要实测（经控制台由 Claude 执行）

| 里程碑 | 实测项 |
|---|---|
| M0 | WGC 能否捕获 Unity 窗口、帧率、Client Area 偏移；SendInput 扫描码（方向键/ALT/A）是否生效；DPI |
| M1 | Bundle 导出的 Foothold / 梯绳 / canvas 与客户端是否一致 |
| M2 | 小地图面板位置、画布 inner_box、黄点颜色；屏幕小地图与 `minimap.png` 是否 1:1；世界坐标换算校验 |
| M3 | 移速、跳跃初速、重力、终端下落速度、站立偏移、爬绳速度、下跳时序；世界→屏幕像素比例 |
| M4 | 雷电术判定盒原点与施法间隔；角色名牌/勋章模板；怪物精灵与屏幕渲染比例 |

## C. 默认决定（无异议即执行）

- 目录：`src/{capture,window,input,bridge,minimap,world,topology,motion,perception,combat,ui}`，`tests/`，`config/`，`data/`（导入后的地图与精灵）。
- 配置：YAML（可写注释）；MOT 等门限全部进配置（D5）。
- 测试：pytest；感知模块必须能用离线截图回放测试。
- 日志：结构化（JSON Lines）+ 控制台人类可读。

## D. 参考代码取用表

许可：KenYu / Kisnnnnn / Jeremyzzzzz 为 MIT（拷贝需保留版权声明，记入 `THIRD_PARTY_NOTICES.md`）；Chi-Hao-Huang 无许可证，**只借鉴思路，不拷贝代码**。
Kisnnnnn 与 Jeremyzzzzz 的窗口标题均为「冒险岛怀旧服」，与本项目是**同一客户端**，其标定数值可作初值。

| 来源 | 文件/位置 | 用途 | 方式 |
|---|---|---|---|
| Kisnnnnn | `src/input/GameWindowCapturor.py` | WGC 捕获：关边框、等首帧、FPS 统计、守护线程 | 改写为 M0 捕获层 |
| Kisnnnnn | `src/input/KeyBoardController.py` | 全局输入锁、失焦立即释放按键 | 思路（输入层自写 ctypes SendInput） |
| Kisnnnnn | `MonsterDetector._detect_by_hp_bar` | 怪物血条检测，作模板匹配的补充通道 | V1.1 移植 |
| Kisnnnnn | `MonsterDetector.get_player_global_position` | 定位拒绝 + 定期漂移校正 | 思路 |
| Kisnnnnn | `MonsterDetector._apply_movement_watchdog` | 一级脱困：反向 + 跳 | 思路 |
| Jeremyzzzzz | `tools/yolo_monster_viewer.py: DetectionTracker` | MOT 关联：尺寸比门控、确认命中数、预测框 | 参考实现 TrackedMob |
| Jeremyzzzzz | `resolve_minimap_canvas` | 画布尺寸中位数稳定器 | 思路 |
| Jeremyzzzzz | `MinimapRedMarkerTracker` | 其他玩家红点 2 帧确认 | 移植 |
| Jeremyzzzzz | `config/config_shanda_legacy.yaml` | 同客户端的小地图/血条/OCR 区域标定值 | 作初值后实测校正 |
| Jeremyzzzzz | `auto_combat.py: detect_lie_detector` | 测谎仪弹窗识别（仅报警） | 移植 |
| Jeremyzzzzz | `auto_combat.py: camera_predicted_x` | 小地图 x → 屏幕 x 相机模型，用于自身定位交叉校验 | 思路 |
| KenYu | `utils/common.py: nms / get_iou` | NMS 工具函数 | 可直接用 |
| Chi-Hao-Huang | `is_player_climbing` / `RopeTraverser` | 爬绳姿势模板验证、跳跃抓绳、爬完判定 | 思路 |
| Chi-Hao-Huang | `locate_tag_with_fallback` | 局部 ROI 优先、全屏回退 | 思路 |
| Chi-Hao-Huang | `PatrolLapTracker` / `find_occupied_layers` | 每层折返计数、目标平台有人则跳过 | 思路 |
| 用户 tools | `bundle_parser/*`、`extract_mob.py`、`render_map` | 地图拓扑、canvas、怪物精灵的唯一数据源 | 直接使用 |

明确不取用：KenYu 的颜色路线图/RuneSolver/routeRecorder；Jeremyzzzzz 的 `auto_combat.py` 主体与「安全点/测谎规避」；所有 YOLO 训练链；所有 pyautogui 输入。

## E. KenYu 功能取舍（2026-10-09 用户确认）

| 编号 | 功能 | 决定 |
|---|---|---|
| 1 | normal 模式 | 被平台图 + 路径规划巡逻替代 |
| 2 / 3 | patrol 模式 / aux 辅助模式 | 不要 |
| 4 / 5 | 彩色路线图 / 多路线轮换 | 被平台图与循环巡逻替代 |
| 6 / 7 | routeRecorder / 小地图拼接 | 被 Bundle 数据替代 |
| 8 | 瞬移走路 | 不要（不使用瞬移） |
| 9 / 10 | 边缘瞬移防坠 / 卡住随机按键 | 被防跌落刹车与分级脱困替代 |
| 11 | 名牌模板定位 | 参考 |
| 12 | 组队红血条定位 | 不要（Unity 版组队无头顶红血条） |
| 13 / 14 | 怪物模板三模式 / template_free | 被金字塔匹配替代 / 不要 |
| 15 | 小地图白边框与黄点 | 只借思路 |
| 16 | 其他玩家红点检测 | 保留 |
| 17 | KenYu 的 AOE 攻击实现 | 不要（攻击由 CombatFSM 实现） |
| 18 | 方向攻击（判断左右并转身） | 要做：技能配置带 `needs_facing`，雷电术为 false，后续技能可能为 true |
| 19 | 定时 Buff | 不要 |
| 20–25 | 自动吃药、解符文、有人换频道、定时换频道、自动组队、邮件通知 | 全部不要 |
| 26 | PySide6 主界面 | 只参考布局，自行实现 |
| 27 / 28 | 调试窗口与录像截图 / Profiler | 保留，并入控制台 |
| 29 | mob_maker | 被 `extract_mob.py` 替代 |
| 30 | AutoDiceRoller | 不要 |
