# 人物识别模块代码梳理

> 历史归档（2026-10-20）：本文记录旧阶段实现，不作为当前代码规范或验收结论。当前说明见[现行依据](../../../design/06_人物识别与脱困重构_实施总纲.md)。原位置：`docs/PLAYER_RECOGNITION_CODE_MAP.md`。

整理日期：2026-10-18。依据当前工作区代码及合并后的配置，不以旧设计文档代替实现。
本次只新增梳理文档，不修改识别行为；重做规则留待讨论。工作区原有大量未提交修改，本次未整理或覆盖这些改动。

## 1. 模块边界与调用链

人物相关能力分为三个问题：小地图上的世界位置、主画面中谁是自己和脚底在哪里、人物朝向。它们目前并非同一个识别算法。

```text
截图 FramePacket
  ├─ MinimapTracker → Localizer → Pose（世界位置、平台/绳索状态）
  └─ Core 发布 FrameObservation（同帧截图 + Pose + 输入朝向/按键）
       → PerceptionLoop → PerceptionEngine.process
           → PlayerDetector.detect → PlayerView
           → 旧模式才使用 PlayerContinuity
           → 屏幕脚底 + 世界脚底 → WorldProjection
           → 怪物世界坐标 / 攻击范围 / 感知快照
           → 战斗、巡逻与 UI
```

截图与 Pose 强制时间戳一致；朝向和按键由发布时读取输入驱动状态得到，尚不是按截图时间回溯的输入历史。

| 文件 | 当前职责 |
| --- | --- |
| `src/core.py` | 初始化感知引擎，发布截图、定位与输入状态 |
| `src/minimap/tracker.py` | 小地图匹配、黄点检测、置信度与歧义 |
| `src/world/localizer.py` | 小地图坐标转换、世界定位与平台/绳索关联 |
| `src/perception/observation.py` | 同帧输入契约与线程安全发布 |
| `src/perception/engine.py` | 调用人物/怪物检测，控制补偿分支、投影和攻击范围 |
| `src/perception/player.py` | 身份获取、候选投票、局部/全局搜索、遮挡跟踪和状态维护 |
| `src/perception/body.py` | 静态整身模板、在线姿势学习、镜像、分块验证和歧义排除 |
| `src/perception/feature.py` | 用户圈选多边形特征匹配及镜像朝向证据 |
| `src/perception/continuity.py` | 旧模式短时背景运动补偿和站定锚点 |
| `src/perception/projection.py` | 用屏幕/世界脚底建立坐标转换 |
| `src/input/input_driver.py` | 记录最后发送的左右方向，默认 right |
| `m7/template_capture.py`、`m7/character_profiles.py` | 截取模板、标注几何、角色配置和模板版本管理 |

## 2. 当前实际启用的流程

`PlayerDetector.joint_identity` 为配置开关与特征模板存在状态的逻辑或。默认配置开启；本次读取合并后的本地配置也为 true，身份保持窗口为 0.8 秒。
因此即使把开关关掉，只要模板元数据中仍配置 feature，仍会走新流程。

### 获取与重新获取

1. 优先在上次名牌中心附近搜索；默认局部半径为 140×90 像素。
2. 对名牌/称号模板分块匹配，半分辨率搜索提名点，原尺度复核，按几何一致性聚类，并核对颜色。
3. 新流程要求候选簇至少包含完整姓名牌命中，仍受最低票数等共识条件约束。不是 OCR，也不是只读人物名字字符串。
4. 称号与帽子只加排序分，分别为 0.02 和 0.04；它们被遮挡不否决完整姓名牌。单独称号或姓名牌碎片不能新建身份。
5. 在可用且可信的小地图参照下检查位移一致性；无可信参照不等同于身份核验通过。
6. 离上次位置超过默认 60 像素的跳变候选，需要默认 2 帧一致或运动核验支持。不同位置候选排名太接近时放弃本帧。
7. 局部失败时先试短时遮挡跟踪，再扩大到中心区域和限频全屏搜索。全屏粗检后仍在候选附近原尺度复核。
8. 完整姓名牌通过后刷新身份时间，输出 `labels_confirmed` 或 `motion_consistent`。

### 遮挡跟踪

- 只有最近确认身份后的 0.8 秒内才允许维持；帽子命中不刷新身份期限。
- 配置帽子特征时优先走特征跟踪；此分支匹配失败会直接返回失败，不再尝试整身兜底。
- 没有帽子特征时才尝试整身跟踪。
- 候选受运动范围门控；特征跟踪在小地图不可信时额外受屏幕中心先验约束。
- 身份过期清理确认点、跟踪位置、跳变候选和动态整身模板，之后需要重新获取身份。
- 新模式下引擎每次重置 `PlayerContinuity`，不允许站定锚点或背景补偿重新激活过期身份。

搜索预算默认 80ms，是阶段间的软预算，不是整帧耗时硬上限；未完成区域在下一张新帧上重新匹配。

## 3. 旧流程仍然保留

配置关闭联合身份且没有 feature 元数据时，进入 `_detect`：

- 名牌/称号分块投票即可定位，允许称号单独反推名牌位置。
- 顺序大致为附近名牌、附近整身、扩大范围名牌；有中心优先和小地图位移过滤。
- 整身命中也会更新 `_confirmed`，所以 `body.relock_s` 不是自最后一次姓名牌确认起算的不可续期总窗口。
- 引擎可以继续使用短时运动补偿或站定锚点，产生 `continuity` / `stationary` 来源。

这套流程与新流程的身份保证不同。重做时需要明确保留兼容、迁移还是移除，不能只更换一个模板匹配函数就认为全部旧逻辑消失。

## 4. 输出与下游依赖

`PlayerView` 包含 `found`、`nametag_center`、`feet`、`body_box`、`score`、`votes`、`facing`、`visual_facing`、`identity`、`source`、`reason`、`ts`。

- 脚底由名牌中心加 `feet_offset` 得到，不是实时检测鞋底。当前角色合并后的偏移为 `[-1.0, -13.0]`，会覆盖默认值。
- `body_box` 通常按配置宽高推算；特征跟踪和补偿结果可不提供身体框。
- `score` 是匹配分数，不是识别正确概率。
- `facing` 沿用输入；`visual_facing` 只作诊断。攻击范围当前仍使用 `observation.facing`。
- 引擎只有在人物有有效屏幕脚底且 Pose 有效时才建立投影；这影响怪物世界位置和攻击范围。
- `src/combat/view.py` 使用人物脚底建立视野投影，并可使用身体框处理遮挡；其他战斗流程也依赖人物可见性和感知新鲜度。

因此重做需要同时定义“确认是自己”“允许继续跟踪”“脚底是否可用于控制”，不能只讨论 `found` 一个布尔值。

## 5. 配置与模板来源

配置合并顺序：`config/default.yaml` → `config/local.yaml` → 当前角色配置，后者覆盖前者。主要识别参数位于 `perception.player`。

模板通常保存在 `data/templates/players/<角色>/<版本>/`，角色配置中的 `character.template_dir` 指向具体版本。无角色名时引擎仍保留 `data/templates/player` 旧路径。

| 文件 | 用途 |
| --- | --- |
| `nametag.png`、`medal.png` | 姓名牌、称号分块匹配 |
| `body.png`、`body_mask.png` | 可选整身静态外观及前景掩码 |
| `feature.png`、`feature_mask.png` | 可选多边形帽子特征 |
| `meta.json` | 截图尺寸、几何偏移、特征多边形和标注朝向 |

截取新模板会创建新版本目录，再更新角色配置。帽子特征需要整身框和标注朝向；运行时会生成镜像。左右相近时返回未知视觉朝向。

## 6. 讨论前需要知道的实现细节

以下是读代码确认的现状，不代表已确定的新方案或已复现的故障：

1. `player.py` 同时承担模板分区、匹配、身份策略、搜索调度、跟踪状态和几何输出，后续调整容易相互影响。
2. 注释和结果名称有历史遗留：`_detect_joint` 的说明提到姓名牌加帽子，成功 reason 仍为 `name_and_medal_confirmed`，实际只要求完整姓名牌这一硬证据，另受票数、颜色、运动等约束。
3. 虽然运行规则允许称号被遮挡，但新流程初始化后的 `self.missing` 检查仍要求姓名牌和称号模板都存在。“画面不可见”和“模板文件不存在”行为不同。
4. 新流程在线整身学习条件是 `body` 存在且配置了 feature；但配置 feature 后遮挡跟踪只走 feature 分支。学习和实际兜底使用的关系值得重新明确。
5. 屏幕中心仍参与排序和部分跟踪过滤，不是完全摆脱中心先验的身份识别。
6. 静态模板是原尺寸匹配；新方案需明确外观、分辨率、缩放与动画姿态变化如何处理。
7. 旧朝向融合文档位于 `docs/backlog/PLAYER_FACING_FUSION.md`，其方案不能当作已实现功能。

## 7. 现有验证基线

本次实际执行以下测试，共 **78 passed in 3.50s**：

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_player_joint_identity.py tests/test_polygon_feature.py tests/test_perception_player.py tests/test_player_tracking_roi.py tests/test_player_search_budget.py tests/test_perception_engine.py tests_m7/test_character_profiles.py
```

覆盖身份获取、称号/帽子遮挡、部分姓名牌拒绝、颜色干扰、跳变确认、镜像歧义、搜索预算、投影接入和模板配置。
这是选定离线测试的基线，不代表全部测试或实机巡逻通过。本次没有启动游戏控制或实机采样。
后续可参考 `scripts/verify_player_live.py`、`scripts/perception_watch.py` 与真实帧测试建立新方案对照。

## 8. 下一轮讨论顺序

1. 先明确最想解决的实际失败场景：认成别人、特效遮挡漏识别、脚底漂移、朝向错误或耗时。
2. 再确定用于确认自身身份的证据，以及只允许维持跟踪的证据。
3. 明确短时遮挡、长时间丢失、地图边缘与重新获取的规则。
4. 决定脚底和朝向是否纳入本次重做，以及哪些状态允许战斗继续。
5. 最后按这些规则划分模块、迁移旧逻辑，并用固定样本比较误认、漏检、恢复时长及耗时。

本文件是现状地图，不是已经批准的重做设计。
