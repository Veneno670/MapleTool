# MapleTool

MapleTool 是面向 Windows 冒险岛怀旧服客户端的本地视觉定位、地图路线编辑与巡逻控制工具。项目使用 PySide6 提供主界面，通过游戏窗口截图识别人名牌、怪物和小地图位置，结合平台拓扑执行行走、跳跃、爬绳与巡逻。

当前主入口为 `run_mapletool.cmd`。主 UI 固定为 **1280×800**；游戏窗口的默认客户区尺寸为 **1366×768**，两者是不同的尺寸要求。角色模板截取弹窗按截图原始尺寸显示，可大于主 UI。

项目同时保留旧控制台、独立地图编辑器、模拟预览、离线回放及资源提取工具。本文描述当前主界面的使用流程；`docs/` 中较早的阶段报告可能记录当时尚未接入的功能，以当前代码和本说明为准。

## 功能

| 模块 | 主要能力 |
| --- | --- |
| 总览 | 显式连接游戏窗口、实时画面、同帧识别标注、控制许可、可取消的启动倒计时、停止和断开 |
| 地图路线 | 单平台、多平台闭环与单平台定点、地图点选、平台顺序编辑、路线生成、逐段动作、离线演示、保存、载入和删除 |
| 配置 | 角色独立配置、职业与技能、按键、移动参数、测谎设置、角色模板截取 |
| 诊断 | 日志筛选、搜索、导出、事件记录及各识别阶段的耗时统计 |
| 工具记录 | 测谎记录、北京时间筛选、事件时间线、原始事件弹窗及记录导出 |
| 运行核心 | 小地图定位、世界坐标转换、平台拓扑与路径规划、人物和怪物识别、巡逻与攻击状态机 |
| 离线工具 | 游戏 Bundle 解析、地图导入与渲染、怪物模板生成、技能目录提取、回放和自动化测试 |

实时预览与状态采样使用独立工作线程；预览目标帧率可设为 30 或 60 FPS，实际帧率取决于捕获、识别、硬件和窗口状态。磁盘占用统计在后台刷新，不阻塞实时状态采样。

## 环境与安装

### 环境

- Windows 桌面环境，能够打开目标游戏窗口。
- Python **3.12 或以上**；具体依赖版本见 [requirements.txt](requirements.txt)。
- Git，以及可用的 Python 包安装环境。
- 游戏客户区与 `config/default.yaml` 中的 `window.client_size` 一致；当前默认 `[1366, 768]`。
- 导入新地图、渲染场景或提取技能时，需要本机已安装客户端的 Bundle 资源目录。

真实宿主会请求管理员权限，以保持与游戏进程的输入权限一致。同一时间只运行一个真实宿主，不要同时启动主 UI 和旧控制台。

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
.\run_mapletool.cmd
```

该环境同样需要安装项目依赖。启动脚本不会自动安装依赖。

## 启动入口

| 入口 | 用途 |
| --- | --- |
| `run_mapletool.cmd` | 当前五页主 UI，连接真实核心 |
| `run_mapletool.cmd --preview` | 五页界面预览，不启动真实核心 |
| `run_console.cmd` | 旧控制台，保留调试与兼容入口 |
| `run_m7_patrol_editor.cmd` | 独立高清巡逻编辑器 |
| `run_m7_preview.cmd` | 独立模拟界面，使用演示后端 |
| `run_m7_replay.cmd` | 离线回放入口 |
| `run_m7_offline_check.cmd` | 生成离线验证包并执行专项检查 |

也可以直接启动主宿主：

```powershell
.\.venv\Scripts\python.exe -m m7.host
```

关闭并重新启动宿主后，代码更新、配置修改及新角色模板才会进入当前运行实例。

## 首次使用

1. 打开游戏，确认窗口客户区尺寸符合配置，进入已导入的地图。
2. 关闭其他真实控制台，启动 `run_mapletool.cmd`。
3. 在“总览”点击“连接游戏窗口”，等待新鲜画面和当前地图状态。
4. 在“配置”选择角色，确认已有正确的名牌、称号、人物和帽子模板；新角色按下文流程截取。
5. 在“地图路线”载入已有路线，或点选平台、生成路线并保存。
6. 回到“总览”，选择当前地图的一条可执行路线，打开“允许控制”。
7. 点击“开始巡逻”。倒计时为 3 秒，期间可以取消；倒计时结束后尝试激活游戏并准备路线。
8. 使用“停止”结束巡逻；“断开游戏窗口”会停止巡逻、关闭允许控制并停止预览。

连接、预览和编辑地图本身不会启动巡逻。“开始巡逻”是否可用取决于窗口、定位、感知、角色模板、路线和当前动作状态。

默认全局急停键为 **F12**：松开按键、停止巡逻并关闭允许控制。再次启动需要重新打开允许控制。默认测谎鼠标中断键为 **F7**，它与巡逻全局急停是不同的操作。

游戏失焦时，核心释放按键并暂停巡逻；当前默认 `combat.focus_resume_s: 30.0`，在期限内回到游戏前台可继续，否则结束会话。

## 地图与巡逻路线

### 已包含的地图数据

仓库当前包含以下地图 ID 的数据：

- `103010000`
- `104040000`
- `106000130`
- `107000400`

这些数据是否适用于本机客户端，仍取决于地图资源版本和运动参数。平台 ID 是当前拓扑中的标识；修改地图或物理参数后，路线需要重新校验。

### 创建、载入和删除

进入“地图路线”：

1. 打开对应地图，或输入地图 ID 导入。
2. 选择“单平台”“多平台闭环”或“单平台定点”，在地图画布上点选平台。
3. 多平台路线可以调整平台访问顺序、移除平台或清空列表。
   单平台定点在“定点参数”里设置：巡逻间隔（倍数 × 预计往返，或手动填固定秒数）、每次巡逻圈数、站位容差（默认按平台长度自动）、同平台小步追开关。人物平时站在平台中点附近打怪，定时把整个平台巡逻一遍，掉下平台会自动回来。详见 `docs/M8_ANCHOR_PATROL_SPEC.md`。
4. 填写路线名称，点击“生成路线”，检查可达性、闭环、预计每圈时间和逐段动作。
5. 使用“离线演示”检查路线示意，再点击“保存路线”。

在“保存的路线”下拉框选择路线后，点击“载入”即可编辑；旁边的“删除”按钮删除当前选中的保存路线。删除后地图页和总览的路线列表刷新，当前编辑的平台保留，允许重新生成或另存。

删除采用归档方式，副本存入对应路线目录的 `.trash/`；它不会继续出现在路线列表。需要恢复时，可从副本取回原路线文件。若文件在列表刷新后被其他操作修改，删除会拒绝旧版本，需刷新后再操作。

真实模式的路线目录：

```text
data/maps/<地图ID>/patrol_routes/<路线名称>.json
data/maps/<地图ID>/patrol_routes/.trash/<归档文件>.json
```

路线文件包含地图 ID、巡逻模式、平台选择、点选坐标及拓扑签名；编辑器生成的路线还可包含离线预览信息。预计时间不包含战斗停留，离线演示不是角色实际移动的录像。

掉落回归使用新鲜、可信的小地图定位及落地确认，不要求姓名/称号仍能识别。普通巡逻回到路线平台后继续原路线；定点模式回到指定平台和站位点，若正在定时巡逻则结束该轮，回位后重新计时。回归期间暂停攻击，使用独立的有限导航预算；小地图定位失效、无返回路径或预算耗尽会停止。普通巡逻回位后人物仍不可识别时，最多等待 5 秒恢复识别。定点所有阶段统一处理：小地图定位新鲜可信时，不因人物遮挡、搜索延后或主视口帧延迟触发 5 秒感知停机；攻击仍由原有综合人物证据判断，定位失效时保留保护。诊断日志包含 `patrol_off_route`、`patrol_rejoined`、`patrol_return_complete`，失败时记录 `patrol_return_failed` 及原因。

### 导入新地图

在主 UI 的地图路线页使用地图 ID 导入，或执行：

```powershell
.\.venv\Scripts\python.exe scripts/import_map.py 103010000 --source 'D:\Game\StreamingAssets\aa\w'
```

将示例路径替换为本机 Bundle 目录。导入会生成 `map.json`、`minimap.png`，按选项补充场景渲染，并提取缺少的怪物模板。只导入基础数据可添加 `--no-render`。

构建拓扑并检查路径：

```powershell
.\.venv\Scripts\python.exe scripts/build_topology.py 103010000
.\.venv\Scripts\python.exe scripts/build_topology.py 103010000 --path '50:-1000:1'
```

完整地图渲染与资源验证说明见 [Bundle 工具 README](tools/bundle_parser/README.md)。`scene.png` 和拓扑缓存/可视化图片由本机生成，不随 Git 提交。

## 角色模板与技能

### 截取角色模板

1. 在总览连接游戏，停止巡逻，让角色名称与称号清晰可见。
2. 在配置中选择或输入角色名，点击“截取角色模板”。
3. 依次框选完整姓名牌（含姓名文字与背景颜色）、称号/勋章文字、完整人物。
4. 完整人物框从帽子上方开始，并包含名牌；不满足时该框会被拒绝。
5. 点击人物脚底中心。
6. 在放大的全身图上点击顶点圈出帽子，并选择截图中的朝向（朝左/朝右）；右键撤销顶点，
   末点自动连回起点。之后保存角色模板；需要重选时点击“重新选择”。

帽子多边形用于名牌/称号被遮挡时继续跟踪已确认的自己，只取圈内像素参与匹配，
所以不要圈进背景、技能特效或其他人物；朝向必须选择，用于生成镜像模板。
身份规则、遮挡时限与限制见 [人物识别模块设计](docs/design/06A_人物识别模块开发文档.md)。

弹窗完整显示原始截图，**一个截图像素对应一个视口像素**，不会因窗口缩放自动缩小图片。对于 1366×768 截图，图片视口至少为该尺寸，弹窗额外预留说明与按钮空间。

各角色模板位于 `data/templates/players/<角色名>/<捕获编号>/`，角色配置位于 `config/characters/<角色名>.yaml`。模板与角色配置留在本地，Git 默认忽略；首次克隆后应为自己的角色建立模板。新模板保存后重启宿主。

### 技能目录

配置页高级设置可以从本地资源提取职业技能；也可使用：

```powershell
.\.venv\Scripts\python.exe -m tools.bundle_parser.skill_catalog --source 'D:\Game\StreamingAssets\aa\w' --output .runtime/m7/skills/catalog.json
```

配置页选择职业和主攻技能后保存，重启即按所选 WZ 矩形范围统一进行识别、选怪、走位和巡逻，无需逐技能标定或改代码。方向镜像、近身盲区、目标数量、窄范围余量与规划缓存均跟随所选技能；重新选择雷电术保存时也使用 WZ 范围。目录采用提取到的最高等级。当前默认 `combat.attack_mode: hold`：有可攻击活怪时持续按住技能键，由游戏控制连发，无目标或暂停时松键。以下间隔仅用于 `tap` 点按兼容模式：攻击按键间隔按 `max(特效帧总时长, cooltime冷却毫秒数) × 1.1` 设置，雷电术为 `7 × 75 × 1.1 = 577.5ms，向上取整为578ms`；这是用户指定的估算规则，不是游戏实际施法耗时。只有缺少可用时长时才回退到870ms，可通过技能的 `cast_interval_ms` 调整；`combat.cooldown_ms` 默认0，不再增加统一870ms下限。到期提前唤醒战斗检查，避免被200ms轮询取整。特殊弹道、召唤、蓄力等机制不由矩形范围推断。字段依据与限制见 [攻击节奏说明](docs/ATTACK_CADENCE.md)。

## 配置说明

运行配置按以下顺序递归合并，后面的同名字段覆盖前面的值：

1. `config/default.yaml`：项目默认值。
2. `config/local.yaml`：当前环境覆盖。
3. `config/characters/<当前角色>.yaml`：角色专属覆盖。

随后根据速度和跳跃百分比推导运动参数。主 UI 的正式配置保存带备份、写锁和外部修改检测；未保存修改离开配置页时会提示处理方式。正式配置在宿主启动时读取。

常用配置：

| 配置项 | 用途 |
| --- | --- |
| `character.name` | 当前选中角色 |
| `window.title` / `window.match` | 游戏窗口标题及匹配方式 |
| `window.client_size` | 游戏客户区尺寸 |
| `bot.map_id` | 启动时地图；运行中可识别已导入地图并切换 |
| `input.keys` | 逻辑键到物理按键的映射 |
| `input.emergency_key` | 全局急停键，默认 F12 |
| `preview.fps` | 预览目标帧率，30 或 60 |
| `combat.skill` | 巡逻主攻技能 |
| `combat.focus_resume_s` | 失焦后保留会话的期限 |
| `physics.speed_percent` / `physics.jump_percent` | 移动速度和跳跃力参数 |
| `anticheat.*` | 测谎检测、鼠标控制与恢复选项 |
| `runtime.dir` | 运行文件根目录，默认 `.runtime` |

本次提交包含当前 `config/local.yaml`，启动地图为 `106000130`，并保留当前扫荡策略覆盖。更换环境时可编辑该文件；删除覆盖文件后会回到项目默认值，但仍可能受到选中角色配置的覆盖。

## 诊断和工具记录

“诊断”提供级别、模块和关键词筛选，支持暂停滚动、导出日志及打开日志目录。各阶段显示最近耗时、近 60 秒均值及 P95；异步阶段不能直接相加作为端到端耗时，未采集指标显示“—”。清空显示不删除日志文件。

“工具记录 → 打开工具”进入测谎记录，支持日期、类型和关键词筛选。选中一条记录后，可查看过程和巡逻恢复信息，点击“查看原始事件”打开独立的只读 JSON 弹窗；关闭弹窗会释放对象，不改变主 UI 布局。

配置页的“测谎设置”新增自动录像和提示音。默认检测到预告或小游戏即录制游戏画面，回到待机后保存 AVI（MJPEG，30 FPS，不录系统声音），可在对应工具记录点击“打开测谎录像”。视频和说明文件位于 `.runtime/recordings/lie-detector/`；单段最多 10 分钟或 512 MiB，已有录像不会自动删除。提示音默认关闭，点击“选择音频”选择本机 WAV、MP3 或 WMA 文件后开启，播放固定 10 秒：长音频从头截取前 10 秒，短音频循环补足。可在“提示音输出设备”选择系统默认、扬声器或耳机，点击“刷新”重新枚举设备；指定设备断开时记录错误，不切换到其它设备。“测试播放”立即试听当前文件和输出设备，播放期间可停止，失败原因显示在按钮旁；自动提示音仍需保存配置后重启生效。同一轮预告和小游戏只触发一次，音频/录像错误只记日志，不影响测谎暂停、处理和恢复。

记录存储时间带时区，显示、日期筛选和导出使用 **北京时间 UTC+8**。小游戏结束或恢复巡逻不等于游戏判定通过，工具不会根据这些事件推断最终通过结果。

| 内容 | 默认位置 |
| --- | --- |
| 核心日志 | `.runtime/logs/console.log` |
| 本机桥接信息 | `.runtime/bridge.json` |
| 巡逻事件与缓存 | `.runtime/combat/` |
| 测谎记录源 | `.runtime/m7/logs/lie-detector-records.json` |
| 测谎记录导出 | `.runtime/m7/logs/lie-detector-records-export.json` |
| 技能目录 | `.runtime/m7/skills/catalog.json` |
| 离线检查报告 | `.runtime/m7/offline-report.json` |

测谎记录源损坏时保留原文件并显示错误；导出禁止覆盖记录源。桥接令牌保存在本机运行目录，不应提交到仓库。

## 命令行桥接

主宿主启动后，在项目根目录执行以下只读查询：

```powershell
.\.venv\Scripts\python.exe scripts/bridge.py status
.\.venv\Scripts\python.exe scripts/bridge.py perception
.\.venv\Scripts\python.exe scripts/bridge.py combat-status
.\.venv\Scripts\python.exe scripts/bridge.py patrol-routes
```

桥接客户端读取 `.runtime/bridge.json`，默认服务地址为 `127.0.0.1:47815`。查询已有宿主，不需要另启动旧控制台。

控制命令示例：

```powershell
.\.venv\Scripts\python.exe scripts/bridge.py combat-start --approved --strategy sweep --route 'P50固定平台'
.\.venv\Scripts\python.exe scripts/bridge.py combat-stop
.\.venv\Scripts\python.exe scripts/bridge.py stop
```

启动仍要求允许控制、正确地图、可执行路线、游戏前台与有效导航。更多接口见 [接口说明](docs/INTERFACES.md) 与 `scripts/bridge.py --help`。

## 常见问题

### 未找到游戏窗口或没有新画面

确认游戏已打开且未最小化，窗口标题、窗口类和客户区尺寸与配置一致。在总览重新连接，并从诊断检查捕获错误。默认使用 WGC，配置中保留屏幕捕获回退。

### “开始巡逻”不可用

检查是否已连接、允许控制是否开启、路线是否可执行、定位是否有效，以及当前角色模板是否完整。测谎期间、动作尚未退出或会话运行中也会限制启动；未完成标定的技能不能用于巡逻。

### “连接或采样失败”

本版已将磁盘占用扫描移出实时采样，避免大量截图/实验文件触发状态超时；同一轮采样故障只请求一次急停，直到取得新鲜状态。若仍出现该提示，查看 `.runtime/logs/console.log` 中的具体原因，关闭旧宿主后重新启动。

### 修改配置后没有立即生效

配置和模板在宿主启动时读取。保存后关闭主 UI，再重新运行 `run_mapletool.cmd`。

### 地图编辑器没有高清场景或路线变为不可执行

确认地图已导入，并从本机 Bundle 重新生成场景。检查地图、拓扑签名与物理参数；必要时重新载入路线、生成并保存。首次克隆不会包含 Git 忽略的场景图片和拓扑缓存。

### 提示控制台已在运行

关闭其他 `run_mapletool.cmd` 或 `run_console.cmd` 实例再启动。主宿主使用锁文件和本机桥接检查防止重复实例。

## 开发与验证

完整自动化测试：

```powershell
.\.venv\Scripts\python.exe -m pytest tests tests_m7 -q
```

`pyproject.toml` 的默认 `testpaths` 只包含 `tests`，因此仅运行 `pytest` 不会覆盖全部 `tests_m7`。

针对主界面或本轮修复的检查：

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_storage_status.py tests/test_m0.py tests_m7/test_workspace.py tests_m7/test_preview_fixes.py tests_m7/test_live_host.py tests_m7/test_character_profiles.py -q
.\.venv\Scripts\python.exe -m compileall -q src m7 scripts tools
git diff --check
```

离线验收：

```powershell
.\.venv\Scripts\python.exe -m m7.offline_check
```

测试使用假核心、内存输入、临时目录及离屏 Qt 验证可取消启动、布局、记录、配置冲突和状态采样等行为。自动化通过不等于所有地图、所有职业和真实客户端场景已完成实机验收。

2026-10-15 本次提交验证：完整测试 **1335 项通过**，Python 编译检查和 Git 补丁空白检查通过。

## 目录结构

```text
MapleTool/
├── m7/                     # PySide6 主 UI、角色配置、路线编辑、适配器与离线工具
├── src/
│   ├── core.py             # 真实控制核心及生命周期
│   ├── capture/            # 游戏窗口捕获
│   ├── window/             # 窗口查找、几何和 DPI
│   ├── input/              # 按键驱动、输入门控、急停
│   ├── minimap/            # 小地图跟踪和地图识别
│   ├── world/              # 世界定位
│   ├── topology/           # 平台建图、缓存和路径规划
│   ├── motion/             # 行走、跳跃、绳梯与导航
│   ├── player/             # 自身人物识别、身份跟踪与他人区域
│   ├── perception/         # 观测快照、怪物检测跟踪、投影与攻击范围
│   ├── recovery/           # 统一脱困线索、状态机与动作执行适配
│   ├── combat/             # 战斗、巡逻与指定平台路线
│   ├── anticheat/          # 测谎检测、鼠标控制和通过弹窗
│   ├── bridge/             # 本机 HTTP 查询与控制接口
│   ├── ui/                 # 保留的旧控制台界面
│   └── common/             # 配置、日志、存储和计时
├── config/                 # 默认值、当前覆盖与标定配置
├── data/maps/              # 地图数据及正式保存路线
├── data/templates/         # 识别模板；角色个人模板默认忽略
├── scripts/                # 导入、分析、标定与桥接命令
├── tools/                  # Bundle 解析与地图渲染工具
├── tests/                  # 核心、定位、导航和资源测试
├── tests_m7/               # UI、适配器、配置与记录测试
├── docs/                   # 设计、实现与验证报告
│   ├── design/             # 专项设计与早期参考设计，适用范围见文档索引
│   ├── backlog/            # 待评审、待开发方案，不代表已实现
│   └── archive/            # 已被替代的阶段方案与历史审核记录
└── .runtime/               # 本地运行输出，Git 忽略
```

`.venv/`、`.runtime/`、个人角色配置/模板、资源工具输出和本机生成的场景/拓扑文件由 `.gitignore` 排除；保存路线与当前提交的环境覆盖配置属于版本管理内容。

现行依据、专项规范及其覆盖关系见[文档索引](docs/README.md)；历史阶段方案与审核记录见[历史文档索引](docs/archive/README.md)。

## 进一步阅读

- [主界面真实接入](docs/M7_LIVE.md)
- [独立实时预览](docs/INDEPENDENT_PREVIEW.md)
- [人物与怪物并行检测](docs/CPU_PARALLEL_PERCEPTION.md)
- [高清巡逻编辑器](docs/M7_RENDER_EDITOR.md)
- [指定平台巡逻规格](docs/M5_FIXED_PATROL_SPEC.md)
- [防击落端点内缩](docs/M5_EDGE_MARGIN_PLAN.md)
- [核心接口](docs/INTERFACES.md)
- [测谎模块接口](docs/M6_INTERFACE.md)
- [离线包与回放](docs/M7_OFFLINE.md)
- [Bundle 解析与渲染](tools/bundle_parser/README.md)

功能说明基线：**2026-10-15**；目录结构与文档引用同步：**2026-10-20**。上方测试结果保留原验证日期，不代表本次文档同步重跑了全量测试。
