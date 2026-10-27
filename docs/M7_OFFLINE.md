# M7 后续流程离线版

状态：离线实现完成；M5/M6具体接口、真实宿主和游戏实测按用户要求跳过。此版本继续使用方案1的原生界面。离线数据格式属于M7，不代表已确认的M5/M6协议。

## 最短操作顺序

1. 打开 `scripts/launchers/`，双击 `run_m7_offline_check.cmd`。它生成包含28个时间点、80条事件的样例包，运行M7专项测试，输出 `.runtime/m7/offline-report.json`。
2. 验收成功后，双击 `scripts/launchers/run_m7_replay.cmd`。它读取最近报告中的样例，打开只读回放；也可把任意M7的 `session.json` 拖到这个脚本上。
3. 使用左侧播放/暂停、进度条、0.5/1/2/4倍速查看历史状态，切换七页。回放不会发送控制操作，历史配置只读且不写入本地配置。
4. 普通模拟界面的“诊断→导出离线回放包”可导出当前快照、同帧图像和当前历史事件，用于复现显示问题。此按钮导出一个时间点，不声称连续录屏；多时间点由验收生成器或 `save_case` 创建。
5. 关闭窗口会取消自己的模拟任务、停止采样/录制并回收线程。

当前M7工作目录：`C:\Users\49703\.codex\worktrees\m7-console\MapleTool`。原M5入口继续保留。

## 本轮补齐的代码

| 流程 | 离线实现 | 主要证据 |
|---|---|---|
| 数据接入边界 | src/ui/offline.py，M7版本化快照/图像/事件包 | 版本、类型、有限数值、时序、路径与图像预算校验；未知字段兼容 |
| 后端替换 | src/ui/replay.py，只读Backend | 播放、暂停、定位、倍速、到尾暂停/重新开始、事件重建 |
| 取消与异常 | src/ui/faults.py、controller.py、polling.py | 有界延迟、拒绝启动、准备超时取消、采样超时失效、关闭唤醒 |
| 地图和资源 | src/ui/resources.py、fixtures/resources-v1.json | 平台/斜坡/绳梯、路线引用、技能逻辑按键验证 |
| 配置存储 | config_store.py | 资源包专属目录、协作写锁、摘要冲突、备份与原子替换；回放配置只读 |
| M6显示与准入 | DemoBackend的模拟事件状态 | countdown/active/disconnected阻止重新启动；旧版仅发送 idle 不会恢复；自动恢复模拟按新的接口对齐计划补齐 |
| 图像与诊断 | 同帧PNG包、原录制/日志机制 | 相同frame_id新图像可刷新；空图不假称窗口缺失；损坏拓扑明确报错 |
| 一键验收 | src/ui/offline_check.py与新CMD | 生成包→重新解析→独立测试→JSON报告 |
| 桌面呈现 | src/ui/offline_qa.py | 100%/125%/150%原生Qt离线渲染；操作条可见、图标完整、长事件列表不卡住 |

## 离线资源与配置

先使用提供的资源样例验证：

```powershell
.\.venv\Scripts\python.exe -m src.ui.app --resources src/ui/fixtures/resources-v1.json
```

资源目录为JSON对象，`schema=mapletool-m7-resources`、`version=1`，包含：
- `maps`：每张图有title、topology、points主环和可选tower补环。topology有platforms（id/segments）和ropes。
- `skills`：每个技能有title、key；key引用left/right/up/down/jump/attack中的逻辑键。
- 地图路线点必须落在所引用的平台线段范围内；空主环、重复平台id、坏坐标和不存在的按键引用被拒绝。

资源JSON只读导入，运行配置按内容摘要隔离在 `.runtime/m7/profiles/<摘要>/config/local.yaml`，不会打开或写入正式 `config/local.yaml`。自定义资源只有拓扑时，感知页明确显示无图像，不拿内置几何场景冒充该地图截图。

## 离线包与限制

`session.json` 使用 `schema=mapletool-m7-offline`、`version=1`、`demo=true`，包含config、可选resources、records和events。records的at_ms从0严格递增；每个snapshot包含system/combat/perception/topology及可选frame。frame用包内相对PNG路径和同帧编号引用原图/标注。events按at_ms排列，并带Unix timestamp、kind和payload。

加载限制：清单16MiB、1–2000个快照、最多2000事件、最多1小时；单PNG16MiB、最多4M像素；图像及帧副本总预算128MiB。越界路径、非PNG、坏版本/类型/时序、跨帧标注均拒绝。此版只接受明确标记为演示的M7数据，不将原始生产数据强行认作已兼容。

导出在新目录生成图像，校验通过才将pending清单改为session.json；失败不覆盖旧包。包输出在 `.runtime/m7/cases/`，回放附加输出在 `.runtime/m7/replay/`。离线包目录由用户管理，不套用JPEG录制目录的自动清理规则。录制既有64MiB单次/512MiB目录预算与所有权清理仍有效。

配置写锁协调遵循M7约定的实例；外部编辑器仍需摘要复核，不能承诺任意外部写入的事务隔离。异常强制退出的 `local.write-lock` 或 `recordings/.active` 要在确认无活动任务后人工清理。

## 验收

前一版专项测试 **79 passed**，无跳过；compileall通过。一键报告记录实际命令输出和成功/失败，不把生成包成功当成测试成功。

```powershell
.\.venv\Scripts\python.exe -m src.ui.offline_check
.\.venv\Scripts\python.exe -m src.ui.app --validate-case <session.json完整路径>
.\.venv\Scripts\python.exe -m src.ui.offline_qa --scale 1
.\.venv\Scripts\python.exe -m src.ui.offline_qa --scale 1.25
.\.venv\Scripts\python.exe -m src.ui.offline_qa --scale 1.5
```

新增回归覆盖损坏包、读写隔离、资源引用、回放时间与事件、只读控件、M6未解除不能启动、超时撤销、慢采样唤醒，以及长事件列表布局在独立进程内有界完成。修复了事件滚动条反复改变viewport宽度造成的布局循环，并修复高DPI图标绘制边界。

截图在 `.runtime/m7/qa/offline-*.png`。这是Qt离线缩放验证，不替代真实显示器、游戏或管理员宿主测试。

## 剩余的线上工作

只保留依赖外部系统的接线和验证：M5/M6字段映射、真实取消/采样超时机制、正式资源格式转换、正式存储协作、宿主与输入控制生命周期、实机回归以及最后切换旧入口。当前代码不导入这些生产模块。

离线故障后端提供可唤醒且有界的调用；真实后端必须实现同等取消/超时保证。Python工作线程无法强制中断任意挂死的外部驱动，不能用本轮通过结果替代该项实机验证。

2026-10-12 需求修订：测谎结束后按原策略自动恢复是目标行为，M7 展示倒计时和本次取消入口。上述表格描述已交付旧版；新流程尚待实现，见 [接口对齐计划](superpowers/plans/2026-10-12-m7-interface-alignment.md)。


## 接口对齐版（2026-10-12）

当前验收：**110 passed**，compileall 通过；一键包包含 28 个快照、80 条事件。100%、125%、150% Qt 离屏截图检查通过，真实显示器/UAC/游戏尚未实测。

- 启动：双击本工作区 `scripts/launchers/run_m7_preview.cmd`。Windows 请求管理员权限；拒绝授权则不打开 UI。`scripts/launchers/run_m7_replay.cmd` 同样经管理员入口。`scripts/launchers/run_m7_offline_check.cmd` 和 `--validate-case` 不要求提权。未修改生产 `scripts/launchers/run_console.cmd`。
- M6：先选“正在巡逻”，在 M6 页面依次发送 ACTIVE、COOLDOWN、IDLE；可看到“测谎结束，X 秒后恢复战斗”。“本次不要自动恢复”只取消本轮。UI 不自行触发恢复；模拟后端持有调度。真实取消/倒计时能力未提供时禁用或显示未接入。
- 只有被测谎打断的运行会话会恢复。手动启动在进入 3 秒倒计时前取消待恢复，停止/急停/关闭控制也取消。F7 是真实 M6 的鼠标中断键说明，本离线版不安装全局热键。
- 模拟恢复与 m6:src/core.py 保持一致：IDLE 后 2 秒首次尝试，失败每秒重试；首次恢复时刻加 30 秒后若尝试仍失败则放弃。若采样延迟而条件已经就绪，该实现会先尝试成功；这不是 UI 的严格截止承诺。
- 地图页：全图/固定平台/多平台闭环，点平台、拖动排序、保存、载入、用路线模拟启动。默认演示图使用显式模拟有向边；自定义资源缺边时不声称可达。正式掉落寻路算法与耗时仍未接入。离线路线写 `.runtime/m7/patrol_routes/`，不写生产地图。
- 地图页可显式加载 map.json 或 Render 报告对应的 PNG，校验 scale=1、边界及图像大小；此操作只读取用户选择的素材。
- 总览增加 HP（未知不编造百分比）、管理员状态、停止原因、动作退出提示；M6 独立页显示恢复和鼠标状态。事件区消费战斗滚动事件并去重；没有会话标识/事件唯一标识时相同事件仍有不可区分的限制。
- M6 图形叠加需要适配器明确给出 M7 内部同帧绑定 `m7_anticheat_frame_id`，不是 M6 现有字段；缺绑定仅显示坐标，不叠到任意最新帧。
- 工具记录页保留导入、Render、拓扑、巡逻编辑器、审计和导航回归入口；生产工具及高级动作按钮禁用。支持显式选择 ≤1MiB 文本日志并导出到 M7。
- 配置新增只读分组与未接入开关。仅原有 M7 白名单可编辑，保存后重启生效。

本轮仅 M7 分支提交，不更新 main/m6/m5 分支，不导入或调用生产核心、桥接、输入和捕获。界面中的管理员状态来源于模拟快照，不代表已验证游戏输入权限。
