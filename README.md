# MapleTool

MapleTool 是面向 Windows 冒险岛怀旧服客户端的本地视觉定位、地图路线编辑与巡逻控制工具。项目使用 PySide6 提供主界面，通过游戏窗口截图识别人名牌、怪物和小地图位置，结合平台拓扑执行行走、跳跃、爬绳与巡逻。

当前日常入口为根目录的 `启动主UI.bat`。主 UI 固定为 **1280×800**；游戏窗口的默认客户区尺寸为 **1366×768**，两者是不同的尺寸要求。角色模板截取弹窗按截图原始尺寸显示，可大于主 UI。

项目同时提供独立地图编辑器、资源提取工具、怪物识别评测工具和 ESP32 硬件输入固件（旧的模拟预览与离线回放已于 2026-10-29 归档）。本文说明安装与启动；详细使用流程见[使用手册](docs/guides/USER_GUIDE.md)。`docs/` 中较早的阶段报告可能记录当时的状态，以当前代码和现行文档为准。

## 功能

| 模块 | 主要能力 |
| --- | --- |
| 总览 | 显式连接游戏窗口、实时画面、同帧识别标注、控制许可、可取消的启动倒计时、停止和断开 |
| 地图路线 | 单平台（守站点，追怪 / 吃花两个开关，可限定工作范围）与多平台闭环、地图点选、平台顺序编辑、路线生成、逐段动作、离线演示、保存、载入和删除 |
| 配置 | 角色独立配置、职业与技能、按键、移动参数、测谎设置、停止通知、角色模板截取 |
| 诊断 | 日志筛选、搜索、导出、事件记录及各识别阶段的耗时统计 |
| 工具记录 | 测谎记录、北京时间筛选、事件时间线、原始事件弹窗及记录导出；按电脑配置选的五个性能档位和测谎 YOLO 运行设备 |
| 运行核心 | 小地图定位、世界坐标转换、平台拓扑与路径规划、人物和怪物识别（含血条击杀确认、刷新淡入期识别）、巡逻与攻击状态机、统一脱困、测谎自动通关与恢复 |
| 输入 | Windows SendInput 或 ESP32-S3 硬件键鼠（`input.backend`），全局急停与暂停 / 继续 |
| 双机 | 游戏在另一台电脑：画面经 GC553 采集卡进工具，按键经 ESP32 发回，见[双机方案](#双机方案) |
| 离线工具 | 游戏 Bundle 解析、地图导入与渲染、怪物模板生成、技能目录提取、怪物识别评测、长测日志汇总和自动化测试 |

实时预览与状态采样使用独立工作线程；预览目标帧率可设为 1~60 FPS（默认 15），实际帧率取决于捕获、识别、硬件和窗口状态。磁盘占用统计在后台刷新，不阻塞实时状态采样。

## 环境与安装

### 环境

- Windows 桌面环境，能够打开目标游戏窗口。
- Python **3.12 或以上**；具体依赖版本见 [requirements.txt](requirements.txt)。
- Git，以及可用的 Python 包安装环境。
- 游戏客户区与 `config/default.yaml` 中的 `window.client_size` 一致；当前默认 `[1366, 768]`。
- 导入新地图、渲染场景或提取技能时，需要本机已安装客户端的 Bundle 资源目录。
- 测谎跟踪使用 YOLO（`torch`、`torchvision`、`ultralytics`）；Intel Arc 显卡按 `requirements.txt` 中的说明安装 XPU 版 torch。
- 可选：ESP32-S3 开发板作硬件键鼠，烧录与接线见 [firmware/README.md](firmware/README.md)，在配置里把 `input.backend` 设为 `esp32`。
- 可选：工具和游戏分开在两台电脑上跑，需要采集卡和 ESP32，见[双机方案](#双机方案)。

真实宿主会请求管理员权限，以保持与游戏进程的输入权限一致。同一时间只运行一个真实宿主。

### 建立 Python 环境

在 PowerShell 中执行：

```powershell
git clone https://github.com/Veneno670/MapleTool.git
cd MapleTool
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

若使用其他已安装且符合要求的 Python，可用其可执行文件创建 `.venv`。下面所有命令都从项目根目录执行，不要求激活虚拟环境。

主入口也支持使用指定的 Python 环境：

```powershell
$env:MAPLETOOL_PYTHON = 'C:\Path\To\python.exe'
.\启动主UI.bat
```

该环境同样需要安装项目依赖。启动脚本不会自动安装依赖。

## 启动入口

日常双击根目录的 `启动主UI.bat` 即可。界面源码统一位于 `src/ui/`，旧版控制台已移除；`python -m src.app` 同样启动正式主界面。它调用 `scripts/launchers/启动主UI.vbs` 隐藏控制台窗口；辅助文件请保留在该目录。调试、路线编辑等入口集中在 `scripts/launchers/`。

| 入口 | 用途 |
| --- | --- |
| `启动主UI.bat` | 日常启动五页主 UI，不显示控制台窗口 |
| `scripts/launchers/run_mapletool.cmd` | 同一主 UI 的调试入口，保留控制台输出 |
| `scripts/launchers/run_m7_patrol_editor.cmd` | 独立高清巡逻编辑器（`python -m src.ui.editor_app`） |

旧的五页预览、演示后端和离线回放已于 2026-10-29 归档到 `docs/archive/2026-10-m7-preview/`。

也可以直接启动主宿主：

```powershell
.\.venv\Scripts\python.exe -m src.ui.host
```

关闭并重新启动宿主后，代码更新、配置修改及新角色模板才会进入当前运行实例。

## 首次使用

1. 打开游戏，确认窗口客户区尺寸符合配置，进入已导入的地图。
2. 关闭其他真实控制台，双击根目录的 `启动主UI.bat`。
3. 在“总览”点击“连接游戏窗口”，等待新鲜画面和当前地图状态。
4. 在“配置”选择角色，确认已有正确的名牌（含名字文字框）、人物和帽子模板；新角色按[使用手册](docs/guides/USER_GUIDE.md#截取角色模板)截取。
5. 在“地图路线”载入已有路线，或点选平台、生成路线并保存。
6. 回到“总览”，选择当前地图的一条可执行路线，打开“允许控制”。
7. 点击“开始巡逻”。倒计时为 3 秒，期间可以取消；倒计时结束后尝试激活游戏并准备路线。
8. 使用“停止”结束巡逻；“断开游戏窗口”会停止巡逻、关闭允许控制并停止预览。

连接、预览和编辑地图本身不会启动巡逻。“开始巡逻”是否可用取决于窗口、定位、感知、角色模板、路线和当前动作状态。

默认全局急停键为 **F12**：松开按键、停止巡逻并关闭允许控制。再次启动需要重新打开允许控制。默认测谎鼠标中断键为 **F7**，它与巡逻全局急停是不同的操作。

巡逻中按 **F9** 暂停，再按一次继续（`input.pause_key`）：松开按键、路线进度保留，不限时长；暂停期间测谎照常自动处理。手动开始、停止巡逻或急停会清除暂停。

游戏失焦时，核心释放按键并暂停巡逻；当前默认 `combat.focus_resume_s: 30.0`，在期限内回到游戏前台可继续，否则结束会话。

## 双机方案

![双机方案接线图](docs/images/dual-pc-setup.svg)

工具和游戏分开跑：PC1 跑 MapleTool，PC2 只跑游戏、不装工具。PC1 读不到 PC2 的窗口，画面靠采集卡送过来，按键和鼠标靠 ESP32 送过去，所以双机必须配 ESP32。

### 接线

| 线 | 从 | 到 | 作用 |
| --- | --- | --- | --- |
| HDMI | PC2 显卡 | GC553 的 IN | 游戏画面进采集卡 |
| HDMI | GC553 的 OUT | 显示器 HDMI | 直通，人在 PC2 前照常看画面 |
| USB-C 转 USB 3 | GC553 | PC1 | 画面送给工具（1920×1080@60，RGB24） |
| DP | PC1 | 显示器 DP1 | 看工具界面 |
| USB（CH343 串口） | PC1 | ESP32 的 COM 口 | 工具发指令 |
| USB（原生） | ESP32 的 USB 口 | PC2 | 在 PC2 上是一个普通的 USB 键盘和鼠标 |
| KVM | 键盘、鼠标 | PC1 / PC2 | 一套键鼠在两台电脑间切换 |

### PC2 设置

- 游戏窗口化 **1366×768**，整个窗口在屏幕内、不被遮挡；屏幕 1920×1080、缩放 100%、单显示器、关 HDR。不要改成 1920×1080 全屏，识别全套按 1366×768 标定。
- 显卡输出动态范围设为「全」（Full）。
- 关闭屏幕、睡眠都设为「从不」：屏幕睡眠后 HDMI 停止输出，工具会报「PC2 没信号」。
- 键盘重复延迟调最长、速率调最慢：双机下工具读不到 PC2 的自动重复，「松键避开自动重复」不起作用。

### PC1 配置

`config/local.yaml`：

```yaml
capture:
  backend: card
input:
  backend: esp32
```

采集卡的设备序号、分辨率、客户区位置等在 `config/default.yaml` 的 `capture.card` 一节，默认值对 GC553 可直接用。采集卡要管理员权限才能打开，工具本身以管理员运行。接好线后可以先关掉工具，在**管理员 PowerShell** 里自检：

```powershell
.\.venv\Scripts\python.exe scripts\diagnostics\card_check.py
```

它报告采集帧率并找出游戏窗口，结果在 `.runtime/diagnostics/card/`（`full.png` 里红框是找到的客户区）。加 `--latency` 测 ESP32 → PC2 → 采集卡 → PC1 的总延迟（实测中位约 49ms），加 `--input` 测鼠标落点和键盘（先在 PC2 打开记事本）。

### 运行中

- 工具在采集画面里按窗口边缘找到 1366×768 客户区，再用状态栏精修到像素。找不到游戏窗口约 1 秒就按失焦处理：松开全部按键、暂停巡逻，30 秒内找回自动继续。
- 显示器从 DP1 切到 HDMI 时 PC2 会重新握手，采集断约 3~5 秒，按失焦处理，界面不会断开。**测谎时不要切显示器。**
- 热键读的是 PC1 的键盘：把 KVM 切到 PC1 再按 F12 急停、F9 暂停 / 继续、F7 中断测谎鼠标，屏幕停在 PC2 的 HDMI 上也可以。在 PC2 的键盘上按没有效果。

## 使用手册

地图路线的创建与管理、停止通知与掉线检测、角色模板与技能、配置合并规则、诊断与工具记录、命令行桥接和常见问题，见[使用手册](docs/guides/USER_GUIDE.md)。

巡逻共三种，都由全地图扫荡（`strategy=sweep`）执行：不选路线为**全地图巡逻**；路线的巡逻模式为单平台或多平台闭环时，分别是**单平台巡逻**和**指定多平台巡逻**。单平台始终守一个站点，带追怪、吃花两个开关（2026-11-04 起原“定点”“单平台巡逻”合并，旧路线照常能跑）。

## 开发与验证

完整自动化测试：

```powershell
.\.venv\Scripts\python.exe -m pytest tests -q
```

`pyproject.toml` 的默认 `testpaths` 为 `tests`，会递归覆盖 `tests/ui`；仅运行 `pytest` 即包含界面测试。只检查界面时可指定 `tests/ui`。

针对主界面或本轮修复的检查：

```powershell
.\.venv\Scripts\python.exe -m pytest tests/common/test_storage_status.py tests/core/test_console_basics.py tests/ui/test_workspace.py tests/ui/test_preview_fixes.py tests/ui/test_live_host.py tests/ui/test_character_profiles.py -q
.\.venv\Scripts\python.exe -m compileall -q src scripts tools
git diff --check
```

测试使用假核心、内存输入、临时目录及离屏 Qt 验证可取消启动、布局、记录、配置冲突和状态采样等行为。自动化通过不等于所有地图、所有职业和真实客户端场景已完成实机验收。

2026-11-27 代码整理后：完整测试 **1906 项通过**、2 项跳过。部分测试读取本机生成的 `data/maps/<地图>/topology.json`（Git 忽略）；该文件过期时选路类测试可能在第一次运行时失败，运行中会自动重建，再跑一次即可。

## 目录结构

```text
MapleTool/
├── src/
│   ├── app.py              # 正式主界面入口（python -m src.app）
│   ├── core.py             # 真实控制核心及生命周期（测谎编排在 anticheat/control.py，定位线程在 world/vision_loop.py）
│   ├── common/             # 配置、日志与容量管理、计时、角色档案、技能、通知、留证录像（最底层，不依赖其他包）
│   ├── window/ capture/    # 窗口查找与 DPI；游戏窗口捕获、双机采集卡画面（card.py）、采集画面找光标（cursor.py）
│   ├── input/              # 按键驱动（SendInput / ESP32 硬件键鼠）、鼠标（Win32 / ESP32）、点按时长随机、急停与暂停热键
│   ├── minimap/            # 小地图定位与地图识别（vendor/ 为参考原版）
│   ├── world/              # 世界定位（小地图黄点 / 镜头坐标 → 世界坐标、平台/绳梯归属）、定位线程
│   ├── topology/           # 平台建图、缓存和路径规划
│   ├── motion/             # 动作边执行（controller.py + jump/climb/teleport mixin）、导航与选路风险
│   ├── player/             # 人物识别（tracking/ 为唯一实现）、脚点标定与数据契约
│   ├── perception/         # 观测快照、怪物检测跟踪、血条、刷新淡入、状态栏、投影与攻击范围
│   ├── recovery/           # 统一脱困线索、状态机与动作执行适配
│   ├── combat/             # 战斗循环 loop.py（状态与 5Hz tick 调度）、施法、追怪、吃花、统计
│   │   ├── control/        # CombatLoop 组件：会话、动作线程、脱困衔接、指定路线、全地图扫荡
│   │   ├── sweep/          # 全地图巡逻：计划生成（plan.py）、运行时路线（route.py）、缓存、风险点、自适应塔楼
│   │   └── patrol/         # 指定路线：路线文件（route.py）、单平台/多平台规划、单平台状态机、路线进度、边缘保护
│   ├── anticheat/          # 测谎检测（tracker/ 为 YOLO 跟踪）、鼠标自动通关与平时挪鼠标、光标核对、通过弹窗、录像与提示音
│   ├── bridge/             # 本机 HTTP 查询与控制接口
│   ├── bundle_parser/      # 客户端 Bundle 解析与地图渲染
│   ├── mapimport/          # 地图/怪物模板导入
│   └── ui/                 # 主 UI 宿主（host.py）、核心适配、角色配置、路线存储、数据校验
│       ├── workspace/      # 正式五页主界面
│       └── render/         # 高清巡逻路线编辑器（editor.py + 画布 canvas.py，editor_app.py 为独立入口）与路线演示
├── config/                 # 默认值（default.yaml）、当前覆盖配置（local.yaml）、实验配置
├── data/
│   ├── maps/               # 地图数据及正式保存路线
│   ├── templates/          # 识别模板；角色个人模板默认忽略
│   └── mobs/ physics/      # 客户端怪物时序与物理常量快照
├── firmware/               # ESP32-S3 硬件键鼠固件
├── scripts/                # 地图导入、拓扑构建、角色截图等常用命令与桥接客户端
│   ├── diagnostics/        # 只读诊断与运行分析
│   ├── experiments/        # 一次性实验与采集
│   └── launchers/          # 主 UI 辅助启动、调试与路线编辑器入口
├── tools/
│   ├── render.py render_tool/  # 地图渲染工具
│   └── spawn_fade/         # 刷新淡入识别的核对与报告
├── tests/                  # 按 src 包分目录（combat/、perception/、ui/ ……）；test_layering.py 检查依赖方向
├── docs/                   # 文档；索引见 docs/README.md
│   ├── guides/             # 使用与操作说明（含使用手册）
│   ├── specs/              # 现行规格、接口与需求
│   ├── reports/            # 发现、审计、实测与迁移记录
│   ├── plans/              # 带日期的执行计划
│   ├── research/           # 调研记录
│   ├── design/             # 专项设计与早期参考设计，适用范围见文档索引
│   ├── backlog/            # 待评审、待开发方案，不代表已实现
│   └── archive/            # 已退役功能与历史阶段的文档、源码
└── .runtime/               # 本地运行输出，Git 忽略
```

`.venv/`、`.runtime/`、个人角色配置/模板、资源工具输出和本机生成的场景/拓扑文件由 `.gitignore` 排除；保存路线与当前提交的环境覆盖配置属于版本管理内容。

根目录保留启动入口、项目配置与说明文件。可复用的诊断和分析命令放在 `scripts/`（长测汇总入口为 `scripts/diagnostics/summarize_run.py`）；一次性排查脚本、截图及分析中间文件放在 `.runtime/analysis/`，不要放置根目录 `tmp_*` 文件。pytest 缓存统一写入 `.runtime/pytest-cache/`。

现行依据、专项规范及其覆盖关系见[文档索引](docs/README.md)；历史阶段方案与审核记录见[历史文档索引](docs/archive/README.md)。

## 进一步阅读

- [使用手册](docs/guides/USER_GUIDE.md)
- [文档索引](docs/README.md)
- [主界面真实接入](docs/guides/M7_LIVE.md)
- [高清巡逻编辑器](docs/guides/M7_RENDER_EDITOR.md)
- [指定平台巡逻规格](docs/specs/M5_FIXED_PATROL_SPEC.md)
- [单平台守站点、追怪与吃花（B13）](docs/backlog/MOB_CHASE.md)；旧[定点巡逻规格](docs/specs/M8_ANCHOR_PATROL_SPEC.md)仅作历史参考
- [核心接口](docs/specs/INTERFACES.md)
- [测谎模块接口](docs/specs/M6_INTERFACE.md)
- [Bundle 解析与渲染](src/bundle_parser/README.md)
- [怪物识别说明](docs/guides/MOB_DETECTION.md)
- [ESP32 硬件输入固件](firmware/README.md)
- [2026-10 代码结构整理记录](docs/plans/2026-10-29-code-structure-cleanup.md)

功能说明基线：**2026-10-15**；目录结构、巡逻模式与功能表同步：**2026-11-10**；双机方案与暂停键：**2026-11-26**。
