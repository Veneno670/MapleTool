# MapleTool

MapleTool 是面向 Windows 冒险岛怀旧服客户端的**纯双机**视觉定位、地图路线编辑与巡逻控制工具。游戏运行在游戏机（PC2），画面经采集卡送往工具机（PC1），PC1 上的 PySide6 主界面执行人物/怪物/小地图/测谎识别与平台拓扑规划，再由 ESP32-S3 双接口硬件键鼠固件将操作发回 PC2。

当前日常入口为根目录的 `启动主UI.bat`。主 UI 为五页深色工作区，固定尺寸 **1280×800**；PC2 游戏窗口须窗口化为 **1366×768**（PC2 输出 1920×1080、缩放 100%、关闭 HDR）。角色模板截取弹窗按截图原始尺寸 1:1 显示。

本文说明架构、安装、双机接线、配置隔离与启动；详细功能与参数见[使用手册](docs/guides/USER_GUIDE.md)，全部文档导航见[文档索引](docs/README.md)。

## 核心能力

| 模块 | 主要能力 |
| --- | --- |
| 总览 | 显式连接采集卡、实时游戏画面、同帧识别标注、控制许可、可取消的 3 秒启动倒计时、停止与断开 |
| 地图路线 | 内置高清路线编辑器：支持**单平台**（守站点，追怪 / 吃花开关，≤1240px 工作范围）与**多平台闭环**（2–32 个平台；双台支持追怪补刀与跨台吃花）、地图 ID 导入、点选平台、路线生成、离线演示、保存/载入/删除 |
| 配置 | 角色独立配置、职业与 WZ 技能目录提取、逻辑键位、移动/物理参数、测谎设置（录像与提示音）、Bark 停止/跌落通知、角色模板截取 |
| 诊断 | 实时日志（级别/模块/关键词筛选、节流渲染与导出）、战斗事件流及各识别阶段耗时（最近/均值/P95） |
| 工具记录 | 测谎记录（北京时间筛选、时间线、原始事件与录像回看）；性能档位（1~5 档）与运行设备选择（测谎 YOLO 设备、怪物识别方式与加速设备） |
| 视觉与定位 | 镜头视觉世界坐标优先（`localization.visual`，含动态背景/岩浆两阶段多样化回退）+ 小地图黄点/红橙点兜底；唯一人物识别器 `src/player/tracking/`（名字 → 勋章 → 外貌、失焦局部姓名续接、头部样本画面朝向观察）；怪物识别默认 YOLO（已内置多图权重）+ 模板匹配回退；默认关闭头顶血条识别，改用**视觉死亡动作 + 消失快速松键**兼顾收手利落与防遮挡 |
| 战斗与脱困 | 指定单/多平台巡逻执行、脚点命中判定与连打防抖、对称 AOE 技能推拉面向优化（`facing_push.py`：悬崖保护、防贴脸吸怪、把外缘远程怪拉回腹地）、同平台追怪与波次清残怪、框外残怪/远程怪顺步靠拢与打空自纠偏、吃花（右上角神圣祈祷状态栏读取）、水平瞬移与瞬移上台阶、统一分级脱困（`src/recovery/`） |
| 拟人化与硬件层 | ESP32-S3 固件 4 双独立 USB HID 接口（键盘 + 相对鼠标自适应 DDA）；120Hz 高频平滑鼠标发点；偏右对数正态按键/反应时长、最短按住保护与施法↔瞬移/反向瞬移双向间隔（`input/humanize.py`）；长时挂机慢变节律漂移与波次对齐微停顿（`combat/human_rhythm.py`）；测谎 `clean_follow` + 真人手玩习惯层（`human_habit`）；平时鼠标多元化动作（弧线/小圈/轻晃/两段式/微调），与行走按键严格互斥并避让刷怪波次 |
| 测谎与安全 | 测谎预告/小游戏检测、暂停会话（保留路线进度）、自动鼠标跟随通关、ESC 关闭通过弹窗与自动恢复、异常录像与掉线弹窗检测；Windows 1ms 系统定时器与性能保护；PC1 全局热键急停（F12）/ 暂停（F9）/ 测谎中断（F7） |
| 离线工具与资产 | 支持 Addressable Shield Bundle 与 WZJS v6 解析、高清地图渲染（`src/bundle_parser/`、`tools/render.py`）、事务化地图导入、怪物模板与攻击距离表导出（`data/mobs/attacks.json`）、长测巡检与汇总（`review_run.py` / `summarize_run.py`）、测谎真人手玩轨迹采集（`scripts/lie_human/`） |

实时预览与状态采样使用独立工作线程；预览目标帧率默认 15 FPS（1~60 可调），磁盘容量统计在后台刷新，不阻塞实时状态。

## 双机方案与硬件要求

![双机方案接线图](docs/images/dual-pc-setup.svg)

当前代码已统一为**纯双机架构**（`capture.backend: card`、`input.backend: esp32`）：PC1 运行 MapleTool，PC2 只运行游戏、不安装工具；旧的本机窗口捕获（`src/window/`）与 Win32 SendInput 路径已移除。

### 接线

| 线缆 | 从 | 到 | 作用 |
| --- | --- | --- | --- |
| HDMI | PC2 显卡 | GC553 的 IN | 游戏画面进入采集卡 |
| HDMI | GC553 的 OUT | 显示器 HDMI | 画面直通，人在 PC2 前照常观看 |
| USB-C 转 USB 3 | GC553 | PC1 | 画面送给工具（1920×1080@60，RGB24） |
| DP | PC1 | 显示器 DP1 | 查看工具界面 |
| USB（CH343 串口） | PC1 | ESP32 的 COM 口 | 工具下发键鼠指令（921600 波特率） |
| USB（原生） | ESP32 的 USB 口 | PC2 | 在 PC2 枚举为双独立接口 USB 复合键鼠（固件 4） |
| KVM | 实体键鼠 | PC1 / PC2 | 一套键鼠在两台电脑间切换 |

### PC2（游戏机）设置

- 显示器输出 **1920×1080**、系统缩放 **100%**、单显示器、关闭 HDR、显卡输出动态范围设为「全（Full）」。
- 游戏窗口化 **1366×768**，完整落在屏幕内且不被遮挡（识别按 1366×768 标定，不要全屏）。
- 建议关闭游戏内怪物血条显示（工具默认关闭血条识别，减少画面遮挡干扰）。
- 电源选项中关闭屏幕、睡眠均设为「从不」（熄屏后 HDMI 断流会触发失焦保护）。
- 鼠标属性 → 指针选项：取消「提高指针精确度」，速度滑块放正中间，确保相对坐标鼠标 1:1 映射像素。
- 键盘重复延迟调最长、速率调最慢（暂保留，见[硬件层审核报告](docs/reports/2026-12-03_硬件层审核报告.md) H8）。

### PC1（工具机）环境与安装

- Windows 桌面环境，Python **3.12 或以上**（依赖见 [requirements.txt](requirements.txt)）。
- 测谎与怪物 YOLO 推理依赖 `torch`、`torchvision`、`ultralytics`；Intel Arc 显卡请按 `requirements.txt` 注释安装 XPU 版 torch，NVIDIA 显卡安装 CUDA 版 torch。
- ESP32-S3 开发板须烧录最新固件 4（`firmware/maple_hid/`），烧录与验证见 [firmware/README.md](firmware/README.md)。
- 导入新地图、高清渲染或提取技能目录时，需本机可访问客户端 Bundle 资源目录。
- 真实宿主会请求管理员权限（打开采集卡与全局热键需要）；同一时间只运行一个宿主实例。

在 PowerShell 中建立 Python 环境：

```powershell
git clone https://github.com/Veneno670/MapleTool.git
cd MapleTool
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

如需使用外部 Python 环境，可通过环境变量指定（该环境须已安装项目依赖）：

```powershell
$env:MAPLETOOL_PYTHON = 'C:\Path\To\python.exe'
.\启动主UI.bat
```

### 配置与角色数据隔离

仓库仅提交通用默认配置 `config/default.yaml`，以下与个人账号、本机环境相关的文件全部在 `.gitignore` 中忽略，**不会随代码上传到 GitHub**：

- `config/local.yaml`（本机覆盖项：当前选中角色、性能档位、推理设备、诊断开关等）
- `config/characters/`（各角色的独立职业、技能、按键与移动参数档案）
- `data/templates/players/`（各角色截取的名牌、全身与帽子视觉模板）
- `config/bark.local.json`（个人 Bark 通知密钥）与 `.runtime/`（运行日志、录像与缓存）

在新电脑克隆仓库后，直接启动主 UI，在「配置」页填写角色名并截取模板，工具会自动在本地生成上述文件。

### 首次硬件自检（接线与烧录后）

关闭主程序，在**管理员 PowerShell** 中依次验证采集卡与 ESP32 鼠标 1:1 标定：

```powershell
# 1. 检查采集卡帧率与游戏客户区定位（输出在 .runtime/diagnostics/card/）
.\.venv\Scripts\python.exe scripts\diagnostics\card_check.py
# 可选：--latency 测端到端延迟；--input 测键鼠落点（PC2 先打开记事本）

# 2. 校验相对坐标鼠标 1:1 位移精度（各段误差须 ≤ 2px）
.\.venv\Scripts\python.exe scripts\diagnostics\mouse_calibrate.py
```

## 启动入口

日常双击根目录的 `启动主UI.bat` 即可（经 `scripts/launchers/启动主UI.vbs` 隐藏控制台窗口）。全部辅助入口集中在 `scripts/launchers/`（见 [scripts/launchers/README.md](scripts/launchers/README.md)）：

| 入口 | 用途 |
| --- | --- |
| `启动主UI.bat` | 日常启动五页主 UI，隐藏控制台窗口 |
| `scripts/launchers/run_mapletool.cmd` | 同一主 UI 的调试入口，保留控制台输出 |
| `scripts/launchers/run_lie_human_collector.cmd` | 测谎小游戏真人手玩轨迹采集与录像对比工具 |
| `tools/启动地图Render.cmd` | 独立离线高清地图渲染查看器（`tools/render.py`） |

也可以从命令行直接启动主宿主：

```powershell
.\.venv\Scripts\python.exe -m src.ui.host
# 或
.\.venv\Scripts\python.exe -m src.app
```

> 代码更新、配置保存或新截取角色模板后，需关闭并重启主宿主生效。

## 首次使用

1. 在 PC2 打开游戏（窗口化 1366×768），进入已导入的地图。
2. 在 PC1 双击 `启动主UI.bat`，在「总览」点击**连接游戏窗口**，确认实时画面、地图识别与 ESP32 连接状态正常。
3. 在「配置」新建或选择角色，确认已有完整的名牌（含名字文字框）、人物与帽子模板；新角色按[使用手册 · 截取角色模板](docs/guides/USER_GUIDE.md#截取角色模板)操作。
4. 在「地图路线」载入已有路线，或点选平台（单平台 / 多平台闭环）、设置参数、生成并保存路线。
5. 回到「总览」，选择当前地图的一条可执行路线，勾选**允许控制**，点击**开始巡逻**（3 秒倒计时内可随时取消）。

### 运行中控制与热键

热键读取的是 **PC1 键盘**（将 KVM 切到 PC1 后按键即可，显示器可停留在 PC2 画面；在 PC2 键盘上按无效）：

- **F12**（`input.emergency_key`）：全局急停——立即松开全部按键、停止巡逻并关闭允许控制。
- **F9**（`input.pause_key`）：全局暂停 / 继续——松开按键、保留路线进度、不限时长；暂停期间测谎仍正常处理。
- **F7**（`anticheat.interrupt_key`）：测谎小游戏中立即中断本轮鼠标跟随，交回手动。

采集画面找不到游戏客户区持续约 1 秒（如显示器切源导致 HDMI 重握手 3~5 秒）时，核心自动释放按键并暂停巡逻；默认 `combat.focus_resume_s: 30.0`，期限内恢复画面可自动继续。**测谎期间请勿切换显示器输入源。**

## 开发、复盘与验证

### 长测复盘

正常关闭主程序后，在项目根目录运行离线综合巡检与汇总脚本（对照[实测验证标准](docs/reports/2026-11-25_实测验证标准.md)与拟人化红线，日志格式与统计口径见[长测日志与复盘指南](docs/guides/LONG_RUN_LOGGING.md)）：

```powershell
# 对最新一次运行执行完整体检（击杀、瞬移、按键、鼠标、测谎、拟人化专项）
.\.venv\Scripts\python.exe scripts\diagnostics\review_run.py

# 汇总指定运行目录的关键指标
.\.venv\Scripts\python.exe scripts\diagnostics\summarize_run.py '.runtime/run_logs/<运行目录>'
```

### 自动化测试

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
.\.venv\Scripts\python.exe -m compileall -q src scripts tools
git diff --check
```

`pyproject.toml` 默认 `testpaths = ["tests"]`（含 `tests/ui`，使用假核心、内存输入与离屏 Qt，且 `tests/conftest.py` 自动隔离本机 `local.yaml` 与角色档案），缓存统一写入 `.runtime/pytest-cache/`。部分选路测试读取本机生成的 `data/maps/<地图>/topology.json`（Git 忽略），缓存过期时首次运行会自动重建。

## 目录结构

```text
MapleTool/
├── 启动主UI.bat            # 日常启动入口
├── src/
│   ├── app.py              # 正式主界面入口（python -m src.app）
│   ├── core.py             # 控制核心、OS 性能保护与生命周期（测谎编排在 anticheat/control.py，定位线程在 world/vision_loop.py）
│   ├── common/             # 配置、日志与磁盘容量管理、角色档案、技能、性能档位、Bark 通知、掉线检测、异常录像
│   ├── capture/            # 双机采集卡取帧（capture.py / card.py）与采集画面光标定位（cursor.py）
│   ├── input/              # ESP32 硬件键鼠后端（esp32_hid.py / esp32_mouse.py）、逻辑驱动与拟人按住采样（humanize.py）、热键、卡键防呆
│   ├── minimap/            # 小地图定位、地图自动识别、红/橙点排除（vendor/ 为参考原版）
│   ├── world/              # 世界坐标解算与卡尔曼滤波（localizer.py / filter.py）、独立定位线程（vision_loop.py）
│   ├── topology/           # 平台拓扑建图、缓存、路径规划与渲染
│   ├── motion/             # 动作边执行（controller.py + jump/climb/teleport mixin）、瞬移上台阶、导航与选路风险
│   ├── player/             # 人物识别唯一实现（tracking/：名字/勋章/外貌/抗遮挡镜头/画面朝向观察）与脚点标定
│   ├── perception/         # 观测快照、YOLO/模板怪物检测与追踪（含死亡消失快速松键标记）、状态栏吃花读取、攻击范围与遮挡内缩
│   ├── recovery/           # 统一脱困线索、恢复阶梯、状态机与执行器（06B）
│   ├── combat/             # 战斗主循环（loop.py）、施法、对称技能推拉面向（facing_push.py）、追怪、吃花、波次时钟、长时节律与微停顿（human_rhythm.py）
│   │   ├── control/        # CombatLoop 组件：会话、动作线程、脱困衔接、路线控制（含残怪/远程怪顺步靠拢）、扫荡推进
│   │   ├── patrol/         # 指定路线文件与校验、单/多平台规划、单平台守站点状态机、防击落边缘保护
│   │   └── sweep/          # 运行时路线对象（route.py）、顺滑走位（motion.py）与技能选择
│   ├── anticheat/          # 测谎 YOLO 跟踪（tracker/）、120Hz clean_follow + human_habit 鼠标跟随、多元化平时挪鼠标、光标核对、弹窗关闭与录像
│   ├── bridge/             # 本机 HTTP 调试查询与控制接口（默认关闭，bridge.enabled: false）
│   ├── bundle_parser/      # 客户端 Bundle（含 Shield/WZJS v6）解析、地图高清渲染、怪物攻击表与技能目录提取
│   ├── mapimport/          # 地图与怪物模板低资源事务化后台导入
│   ├── review/             # 历史日志索引、会话质量分析、基准对比与便携报告生成
│   └── ui/                 # 主 UI 宿主（host.py）、核心适配、角色配置、路线存储、模板截取与数据校验
│       ├── workspace/      # 五页深色工作区（总览 / 地图路线 / 配置 / 诊断 / 工具记录与性能档位）
│       └── render/         # 嵌入式高清路线编辑器（editor.py / canvas.py）与离线演示
├── config/                 # 通用默认配置（default.yaml）与实验配置；本机 local.yaml、角色档案 characters/ 与 Bark 密钥由 Git 忽略
├── data/
│   ├── maps/               # 已导入地图数据、底图 scene.png 与保存路线（topology.json / topology*.png 由本机生成并忽略）
│   ├── mobs/               # 客户端导出的怪物攻击距离与击退属性表（attacks.json）
│   ├── models/mobs/        # 地图级怪物 YOLO 权重与 meta.json（101030111 / 200010111 / 200010300 / 211042200）
│   ├── templates/          # 光标、增益、掉线、怪物模板（个人角色模板 players/ 由 Git 忽略）
│   └── physics/            # 客户端 Physics.wzjson 物理常量快照
├── firmware/               # ESP32-S3 双接口 USB HID 键鼠固件（固件 4）
├── scripts/                # 地图导入、拓扑构建、角色截取、桥接客户端
│   ├── diagnostics/        # 运行复盘（review_run.py / summarize_run.py）、采集卡/鼠标标定、击退推拉实测与专项报告
│   ├── experiments/        # 物理/移动/技能离线标定实验
│   ├── lie_human/          # 测谎真人手玩轨迹采集与分析工具
│   └── launchers/          # 启动脚本与辅助入口
├── tools/                  # 离线地图渲染工具（render.py）、素材录制（recorder/）等
├── tests/                  # 按 src 包组织的自动化测试（含架构分层检查 test_layering.py）
├── docs/                   # 项目文档（精简现行分区 + archive/ 归档），总索引见 docs/README.md
└── .runtime/               # 本机运行日志、录像与缓存，Git 忽略（仅通用职业技能目录进库）
```

## 进一步阅读

- [使用手册](docs/guides/USER_GUIDE.md)
- [文档索引与适用范围](docs/README.md)
- [长测日志与复盘指南](docs/guides/LONG_RUN_LOGGING.md)
- [怪物识别说明](docs/guides/MOB_DETECTION.md)
- [ESP32-S3 硬件输入固件](firmware/README.md)
- [测谎模块说明](src/anticheat/README.md) · [测谎接口规格](docs/specs/M6_INTERFACE.md)
- [Bundle 解析与地图渲染](src/bundle_parser/README.md)
- [人物识别重写开发说明](docs/specs/PLAYER_RECOGNITION_REWRITE.md) · [统一脱困开发文档](docs/design/06B_统一脱困模块开发文档.md)
- [单平台守站点、追怪与吃花（B13）](docs/backlog/MOB_CHASE.md) · [巡逻端点规则](docs/specs/PATROL_BOUNDARIES.md)
- [硬件层审核报告](docs/reports/2026-12-03_硬件层审核报告.md) · [拟人化审计清单](docs/reports/2026-12-03_长测日志拟人化缺陷分析与修改清单.md) · [瞬移与施法间隔审查](docs/reports/2026-12-04_瞬移与施法间隔审查.md)

文档同步基线：**2026-12-23**。
