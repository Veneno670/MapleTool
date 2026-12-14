# 2026-11-27 代码结构整理（双机之后）

双机（11-18 ~ 11-27）新增和删除了不少代码，这次主要是结构整理（拆大文件、合并重复、删无用的引用，不改运行逻辑），另外按用户决定删了测谎旧的「停止后重启」模式（改了运行逻辑，见最后一节）。
拆分部分全部是原样搬移（方法体逐字不变），日志名保持原来的 logger（`src.core`、`src.motion.controller`），复盘脚本按日志名筛选不受影响。

## 拆分超过 800 行的文件

| 原文件（行数） | 现在 | 拆出去的 |
|---|---|---|
| `src/core.py`（1154） | 757 | `src/anticheat/control.py`：`LieDetectorControl` mixin（测谎鼠标/滤波/平时挪鼠标的组装、测谎事件、暂停与恢复、通过弹窗）；`src/world/vision_loop.py`：`VisionLoop` |
| `src/motion/controller.py`（1327） | 318 | `base.py`（MotionParams、EdgeResult、MotionAborted、常量）、`jump.py`（JumpMixin）、`climb.py`（ClimbMixin）、`teleport.py`（TeleportMixin） |
| `src/ui/render/editor.py`（1125） | 816 | `canvas.py`：`RenderCanvas` |
| `src/combat/patrol/route.py`（942） | 353（路线文件、校验、解析、列出） | `platform_plan.py`（RouteError、点选命中、单平台端点/站点/吃花/合并台阶）、`multi_plan.py`（多平台方向规划） |
| `src/combat/sweep/route.py`（840） | 384（运行时 SweepRoute） | `plan.py`（计划生成、覆盖率与成本评估） |

`src/combat/sweep/cache.py` 的「规划代码变化即失效」列表随之改为 `sweep/route.py`、`sweep/plan.py`、`patrol/platform_plan.py` 等，
第一次运行会重新生成一次扫荡计划缓存。拓扑签名只看 `src/topology/builder.py`、`model.py`，这次没动，已保存路线不受影响。

没拆的：`src/minimap/vendor/tracker.py`、`src/anticheat/tracker/baseline_tracker.py`（参考原版移植，有意保持原样）。

## 双机新增代码的重复与归属

- `idle_mouse.py` 和 `human_mouse.py` 各写了一份 Fitts 时长、minimum-jerk、Bézier 弯曲：合并到 `src/anticheat/human_path.py`（`HumanMover` 也搬过去），随机数取用顺序不变；
- `CursorCheck` 从 `idle_mouse.py` 搬到 `src/anticheat/cursor_check.py`；
- `Esp32Mouse` 从 `src/input/esp32_hid.py` 搬到 `src/input/esp32_mouse.py`；ESP32 鼠标点击与 Win32 共用 `click()` 的时序（只换按键这一步）；
- `scripts/diagnostics/mouse_recover_test.py` 自写的中文路径存图换成 `src.common.images.save_png`；
- 删掉无用 import（`performance_panel.py` 的 `divider`、`esp32_hid.py` 搬走鼠标后剩下的 4 个）。

## 检查过、没问题的

- 函数级：`src` 里没有完全无人引用的函数（剩下的是 Qt 回调重写和测试用的只读属性）；
- 已删功能（key_audit、SendInput 实验、UnifiedMonitor、mob_eval、旧人物识别器）在代码、配置、脚本里没有残留引用；
- `config/default.yaml` 所有键都有代码读取；
- 根目录的 `torchinductor_Liu`（空的 torch 缓存目录）已删。

## 删掉测谎旧的「停止后重启」模式（用户 11-27 决定）

`anticheat.pause_session: false` 时测谎会结束会话、回到待机后按原 strategy/route 重新开会话（路线重新规划、统计清零，
也没有 11-11 的「预告后保持暂停」保护）。默认早已是暂停模式，这次整条路径删掉：

- `src/anticheat/control.py`：只剩暂停模式；删 `_stop_for_lie_detector`、重启重试，`_resume_pending/_strategy/_route/_deadline/_cancel_event` 字段；
  `resume_status()` 的 strategy/route 改为读被暂停的会话；
- `src/combat/control/session.py`：删只给重启用的 `start_resume_session`、`cancel_resume_start` 和 `start_session` 的 `cancel_event` 参数；
- 配置删 `pause_session`、`pause_until_confirmed`、`resume_timeout_s`；`auto_resume: false` 现在表示测谎结束后结束会话；
- 测试：`test_lie_detector.py` 原来默认测旧逻辑的用例改成测暂停模式，删 3 个只测旧逻辑的用例（重试超时、`pause_until_confirmed: false`、重启准备期间取消），
  新增「暂停期间会话已结束 → 报告恢复失败」。全量 1906 项通过、2 项跳过。
- 改了运行逻辑，需要实机跑一两局测谎确认（有预告 / 无预告各一局最好）。

## 有意保留的

- 等实测结论的开关：`mouse_smoothing.mode: human_pursuit`（11-29 默认改为 clean_follow，B 方案保留到验收通过）、ESP32 固件 2（绝对坐标）。（`anticheat.precise_pacing` 已于 11-29 实测后删掉原节奏分支和开关；`one_euro` 从未实机验证，11-29 删除）

## 11-28 补充（P18 一小时实测后）

- **光标核对：** 两帧里光标位置对不上（正被挪动）时不纠正，但现在会标为可疑，下一次挪鼠标前先核对
  （23:45 那次记的位置偏了 247px，到 F9 继续后才改对）。
- **动作结果分三类记：** 每条 `action_result` 加 `outcome`：`done` 完成 / `interrupted` 主动中断 / `failed` 真失败；
  `session_stop` 加 `actions` 三类计数，复盘脚本多一行「动作结果：完成 / 主动中断 / 真失败」。`ok` 不变，巡逻逻辑不受影响。
  11-27 那场主会话里 `ok: false` 共 382 次，其中 374 次是追到怪停步出手、停步施法、改换目标这类主动中断，
  真失败 7 次（5 次被撞飞时派了走路、2 次掉下台阶），都在 0.6 秒内自己恢复，移动逻辑不用改。
