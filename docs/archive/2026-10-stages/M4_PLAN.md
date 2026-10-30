# M4 实施计划：主视口感知（自身 / 怪物 / MOT / 攻击判定盒）

> 状态：历史阶段计划 / 实施与验证记录（2026-10-22 归档）。正文中的分支、授权、参数、待办与验收结论只对应当时基线，不代表当前任务或当前实机结果。当前依据见[文档索引](../../README.md)。
> 原位置：`docs/M4_PLAN.md`。历史正文保留，文件链接按新位置更新。

> 历史阶段任务书（2026-10-20 标注）：下文目录、旧人物模块与规格优先级属于 M4 当时的开发基线。人物识别已由 [06 总纲](../../design/06_人物识别与脱困重构_实施总纲.md) 替代，不能重新执行旧人物模块的创建步骤；当前规范入口见[文档索引](../../README.md)。

> 给执行 Agent 的任务书。验收与合并由 Claude（本仓库维护会话）负责。
> 规格优先级：`docs/design/DECISIONS.md` > `docs/design/00~05` > 本文件的建议。冲突时停下来问用户。

## 0. 范围

**M4 做：** 主视口里找到自己、找到怪物并持续跟踪、算出雷电术判定盒、判定哪些怪在攻击范围内，并把结果通过桥接暴露出来。
**M4 不做（留给 M5）：** CombatFSM / PlatformPatrolFSM、逼近怪物、自动施法循环、巡逻调度。M4 只允许在**标定实验**里按攻击键。

完成后数据流应为：

```
WGC 帧 ──► VisionLoop(30Hz)：小地图定位 Pose（已有，M2/M3）
      └──► PerceptionLoop(10~15Hz，新)：自身名牌 → 怪物检测 → MOT → 判定盒/在范围内
                                         └► 屏幕坐标 ⇄ 世界坐标（用同一帧的自身屏幕位置 + Pose）
```

## 1. 开工前必读

| 文件 | 重点 |
|---|---|
| `docs/design/02_主视口人物识别与朝向判定.md` | §3 名牌分区投票、§6 判定盒 |
| `docs/design/03_多尺度怪物识别与时序追踪.md` | §3 模板与锚点、§4 金字塔匹配 + 屏蔽区 + NMS、§5 MOT、§6 攻击新鲜度 |
| `docs/design/DECISIONS.md` | **D5** MOT 门限全进配置、**D8** 速度单位 px/s、**D9** 朝向 = 最后一次方向键（V1 不做视觉朝向）、**D10** 怪物检测 10~15 次/秒、纯 CPU（无 NVIDIA GPU） |
| `docs/reports/FINDINGS.md` | **F1** 宠物名牌会和「林皇」名牌重叠，整牌分数掉到 0.44；**F5** 推测屏幕:世界 ≈ 1:1（未证实）；**F19** 跳跃时镜头竖直跟随，屏幕 y 不能直接当世界位移 |
| `docs/guides/PRESTART_CHECKLIST.md` | M4 实测项：雷电术判定盒原点与施法间隔；名牌/勋章模板；怪物精灵与屏幕渲染比例 |
| `config/default.yaml` | `skills.thunderbolt`：lt(-170,-70) rb(170,70)，`needs_facing: false` |

代码约定：中文注释、和周边代码同密度；所有门限进 `config/default.yaml`（带注释）；新模块放 `src/perception/`；感知函数必须能用离线截图回放测试（PRESTART C 条）。

## 2. 工作方式

- 在新分支 `m4-perception` 上开发，**不要推送 main**，不要改动 `src/motion/`、`src/topology/`（M3 已通过回归）。
- 每个实测发现按现有格式追加到 `docs/reports/FINDINGS.md`，从 **F39** 起编号，写「发现 / 处理」。
- 需要实机的步骤：游戏以管理员运行，用户启动 `run_console.cmd` 并勾选「允许控制」，游戏窗口保持前台。通过 `scripts/bridge.py` 访问（`status / pose / frame / actions / experiment`）。**改了 src 下的代码后，必须请用户重启控制台**才会生效。
- 大数据（录制的帧、数据集）放 `.runtime/`（已被 git 忽略）；只把少量裁剪后的测试图放进 `tests/fixtures/`（每张 < 300KB，总计 < 5MB）。
- 不新增依赖；如必须新增，写进 `requirements.txt` 并在报告中说明原因。

### 2.1 运行环境（已由 Claude 预先确认，2026-10-09）

- **在本仓库目录 `C:\Users\49703\Documents\Claude\MapleTool` 里工作**（切到 `m4-perception` 分支即可），不要另外 clone：`.venv/`、`.runtime/bridge.json`（桥接地址与令牌，控制台每次启动重写）、`reference/` 都被 git 忽略，新 clone 里没有，`scripts/bridge.py` 会找不到控制台。
- Python：`.venv/Scripts/python.exe`；开工前 35 个测试全部通过。
- 桥接可用；开工前基线 `vision_fps ≈ 21.4`（`/status`），捕获 ≈ 26 FPS。
- 资源包目录存在：`E:/冒险岛online/mxdclassic/Maplestory_Classic_Data/StreamingAssets/aa/w`。导出命令已验证可用（从仓库根目录运行）：
  ```
  .venv/Scripts/python.exe -m tools.bundle_parser.extract_mob --source "E:/冒险岛online/mxdclassic/Maplestory_Classic_Data/StreamingAssets/aa/w" --output tools/output/mobs --mob-id 0130100 --map-id 103010000
  ```
  输出 `tools/output/mobs/extract-<时间戳>/sprites/Mob/<id>/<动作>/<帧>.png`（RGBA）+ `manifest.json`（每帧 origin、size）。`0130100` 实测有 `stand`(1)、`move`(4)、`hit1`(1)、`die1`(3) 共 9 帧，约 62×51。动作名带编号（`hit1`、`die1`），不要写死成 `hit`/`die`。
- 同一时间只能有一个会话操作游戏。执行 Agent 工作期间，Claude 不会发送任何按键。

## 3. 实施步骤

### 步骤 1　采集数据集（实机）

1. 新增 `scripts/collect_frames.py`：按指定频率调用 `/frame` 保存 Client Area PNG，同时调 `/pose`，把每帧的 `t / pose / 当前按键` 写进同目录的 `index.jsonl`。
2. 在 103010000 采集下列场景，每类 ≥ 40 帧，存 `.runtime/datasets/m4/<场景>/`：
   站立、左右行走、跳跃（含下跳）、挂绳/爬绳、施放雷电术、宠物名牌与自己重叠、画面里有其他玩家、多怪同屏、怪物受击/死亡。
   行走/跳跃/爬绳可以直接用 `scripts/nav_report.py <平台>` 让角色自动跑；施法用 `/actions`。
3. 本图怪物 ID（来自 `map.json` 的 `life`）：`0130100`×24、`0100101`×8、`1210102`×6、`1120100`×5、`1110100`×2。名字以游戏内为准，写进报告。

### 步骤 2　UI 屏蔽区（离线）

在 1366×768 截图上确认固定 UI 的矩形，写进配置 `perception.exclude`（建议初值，需逐个核对）：
小地图面板 `(0,0,222,215)`、左侧任务告知与图标 `(0,305,205,140)`、底部聊天与状态栏 `(0,690,1366,78)`、右下快捷栏 `(1205,610,161,82)`、右上图标 `(1330,0,36,36)`。
怪物检测在这些区域内一律不出结果。

### 步骤 3　自身定位：名牌 + 勋章（离线为主）

1. 从数据集截取模板，存 `data/templates/player/`：
   - `nametag.png`：蓝底白字「林皇」名牌；
   - `medal.png`：「诚实的冒险家勋章」那一行，作为第二锚点（F1）。
2. 实现 `src/perception/player.py`：按设计 02 §3.3 做分区投票（整牌 + 左/中/右 + 6 个重叠小块，每块带到名牌中心的偏移，投票聚类距离 ≤ 6px）；勋章的投票结果按固定偏移折算成名牌中心，一起参与投票。
3. 颜色指纹（02 §3.2）和「离屏幕中心近」的先验（02 §3.4）用来排除其他玩家。
4. 输出 `PlayerView`：`found`、名牌中心、**脚底点** `(feet_sx, feet_sy)`、身体框、分数、投票数。脚底点与名牌的偏移从「站立」帧标定：名牌顶边 ≈ 脚底线（02 §3.1 模式 1），用实测值写进配置。
5. 朝向：按 D9，直接取 `InputDriver.facing`，不做视觉判定。
6. 只在屏幕中心附近的 ROI 内搜索（例如中心 ±400×±300），找不到时再全屏搜一次。

### 步骤 4　屏幕 ⇄ 世界换算（实机标定）

镜头会跟随角色（F19，水平方向一般也跟随），所以**不要**用屏幕绝对坐标。统一用相对换算：

```
world_x = pose.x      + (sx - feet_sx) * k
world_y = pose.feet_y + (sy - feet_sy) * k
```

其中 `pose` 和 `feet_s*` 必须来自**同一帧**。需要实测的是比例 `k`（F5 推测为 1）：
- 方法 A：在地图边缘（镜头被夹住不滚动）左右行走，比较屏幕脚底位移和小地图世界位移；
- 方法 B：在镜头不动时，用屏幕上能看到的平台端点（Foothold 端点的世界坐标已知）对照。

结果写进 `perception.screen_to_world`，并在 FINDINGS 记录。

### 步骤 5　怪物模板（离线）

1. 用 `tools/bundle_parser/extract_mob.py` 导出 5 种怪：
   ```
   .venv/Scripts/python.exe -m tools.bundle_parser.extract_mob --source "E:/冒险岛online/mxdclassic/Maplestory_Classic_Data/StreamingAssets/aa/w" --output tools/output/mobs --mob-id <ID> --map-id 103010000
   ```
   （已验证可用，见 §2.1。）
2. 新增 `scripts/build_mob_templates.py`：把导出的帧转成 `data/templates/mobs/<mob_id>/<action>_<frame>.png`（RGBA）+ `meta.json`（origin、尺寸、动作）。保留 stand / move / hit1 等动作；die1 等死亡动作单独标记，**不能**作为「新鲜命中」。
3. **渲染比例**：在数据集里找到同一种怪，比较屏幕尺寸和精灵尺寸，得出 `mob_scale`（设计 03 §8.1 提到经典版可能有固定缩放，这里必须实测）。写进配置与 FINDINGS。
4. 锚点：按 03 §3.2 用 Sobel 能量自动提取每帧的局部高反差切片，作为第二通道。

### 步骤 6　怪物检测器（离线）

实现 `src/perception/mobs.py`：
- 带 alpha 掩码的模板匹配（03 §8.3）。比较 `TM_CCORR_NORMED` 和 `TM_CCOEFF_NORMED`（D6 在小地图上用的是后者）在本数据集上的效果，选更好的一个，并在报告里给出数据。
- 金字塔粗检（约 0.5~0.6 倍）→ 原尺度 ROI 精检 → IoU NMS（阈值 0.35，可配置）。
- 只检测本地图 `life` 里出现的怪物 ID。
- 屏蔽区内的结果丢弃。
- **性能预算（纯 CPU）**：1366×768 单帧检测 ≤ 60ms（才能达到 D10 的 10~15 次/秒），且不能明显拖慢现有 VisionLoop（开工前先记录基线 `vision_fps`，当前实测约 21~27）。必要时降低粗检分辨率、减少模板帧数或只在屏幕中下部搜索。
- 输出 `MobDetection(mob_id, bbox, score, action, ts)`。

### 步骤 7　MOT 跟踪（离线）

实现 `src/perception/tracker.py`，按 03 §5、§6：
- 贪心关联（中心距离 + IoU），EMA 平滑，**速度单位 px/s**（D8）。
- 所有门限进配置（D5）。攻击新鲜度主判据只用一个：「距上次真实模板命中 ≤ `fresh_s`（默认 0.5s）」。
- 死亡/消失：超过 `drop_s` 无命中即删除；die 动作命中不刷新新鲜度。
- 输出 `TrackedMob`，带 `track_id`、屏幕框、**世界坐标**（步骤 4）、`fresh`。

### 步骤 8　雷电术判定盒（实机标定）

1. 判定盒按世界坐标计算：以角色**脚底点**为原点，`lt(-170,-70)`、`rb(170,70)`，左右对称（`needs_facing: false`）。**原点是脚底还是身体中心、y 轴方向**都要实测确认。
2. 标定实验（新增 `scripts/exp_skill_box.py`）：站在有怪的平台上，`/actions` 按一次攻击键，用 `/experiment` 以 30fps 录下前后 1.5s；离线看哪些怪出现受击（伤害数字 / hit 动作），对照它们和角色的世界坐标差，反推判定盒边界。至少 20 次施法、覆盖左右两侧和上下层。
3. 施法间隔：连续每 100ms 按一次攻击键、持续 5 秒，用 MP 条长度的变化（每次 -40 MP）或技能特效出现次数，算出实际可施法间隔，写进 `skills.thunderbolt.cast_interval_ms`。
4. 实现 `src/perception/attack.py`：给定 Pose 和 TrackedMob 列表，输出每只怪是否在判定盒内，以及 M5 需要的「最近的范围外怪物」。

### 步骤 9　集成与调试接口

1. `src/core.py` 新增 `PerceptionLoop` 线程（10~15Hz，可配置），只读最新帧和最新 Pose，结果存为不可变快照 `core.perception.latest`。
2. 桥接新增两个只读接口（写进 `src/bridge/server.py` 顶部的接口说明）：
   - `GET /perception`：自身、怪物列表（含 track_id、世界坐标、fresh、in_range）、处理耗时；
   - `GET /frame?overlay=1`：在帧上画出名牌框、脚底点、怪物框 + ID、判定盒，用于人工检查。
3. 新增 `scripts/perception_watch.py`：按 2Hz 拉 `/perception` 打印摘要，并每 N 秒存一张 overlay 图到 `.runtime/shots/`。
4. 控制台 UI 如果顺手可以加一个只读状态行；不是必须。

### 步骤 10　测试与报告

- `tests/test_perception.py`：名牌投票（含宠物重叠帧、挂绳帧）、屏蔽区、模板匹配、NMS、MOT（用合成序列测试关联、外推、死亡删除、新鲜度）、判定盒几何、屏幕⇄世界换算。
- 全部测试（含已有 35 个）必须通过：`.venv/Scripts/python.exe -m pytest -q`。
- 写 `docs/archive/2026-10-stages/M4_REPORT.md`：每一步做了什么、实测数据、阈值取值依据、已知问题、偏离本计划的地方及原因。

## 4. 验收标准（由 Claude 逐项检查）

| # | 项目 | 标准 | 验证方式 |
|---|---|---|---|
| A1 | 测试 | 全部 pytest 通过；新增感知测试 ≥ 15 个，且全部基于离线图或合成数据 | 运行 pytest |
| A2 | 自身检出 | 数据集各场景合计 ≥ 300 帧，检出率 ≥ 98%；宠物重叠、挂绳、施法场景各自 ≥ 95%；不把其他玩家认成自己 | 离线回放脚本 + 抽查 overlay |
| A3 | 自身精度 | 站立帧脚底点与人工标注误差 ≤ 4px | 抽 20 帧人工核对 |
| A4 | 换算比例 | `k` 有实测数据支持（≥ 2 组），写入 FINDINGS | 查数据 |
| A5 | 怪物检测 | 人工标注 ≥ 60 帧：召回 ≥ 90%、精确率 ≥ 95%；屏蔽区内 0 检出；同一只怪 0 重复框 | 标注集回放 |
| A6 | MOT | 连续 30s 录制中：同一只怪 ID 切换 ≤ 2 次；怪物死亡后 ≤ 0.6s 内 `fresh=false` | 回放 + overlay |
| A7 | 判定盒 | 原点、边界、施法间隔均有实验数据（≥ 20 次施法）；在范围内判定与实际受击一致率 ≥ 90% | 查实验记录 |
| A8 | 性能 | 感知 ≥ 10 次/秒；VisionLoop 不低于开工前基线的 90%（`/status` 的 `vision_fps`）；连续运行 10 分钟无异常 | 实机运行 |
| A9 | 接口 | `/perception`、`/frame?overlay=1` 可用；桥接仍只有白名单操作 | 调用 |
| A10 | 不回归 | `scripts/nav_regression.py --n 15 --seed 1009`：到达 ≥ 14/15、边首试 ≥ 90%（M3 基线 15/15、93%） | 实机运行 |
| A11 | 文档 | FINDINGS 从 F39 起有记录；`docs/archive/2026-10-stages/M4_REPORT.md` 完整；配置项都有注释 | 阅读 |

## 5. 交付方式

完成后告诉用户「M4 已完成，分支 `m4-perception`」，并附上：提交列表、`docs/archive/2026-10-stages/M4_REPORT.md` 的结论、未达标项及原因。
Claude 验收通过后负责合并到 `main` 并推送到 GitHub（`Veneno670/MapleTool`，私有仓库）。
