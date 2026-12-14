# M6 测谎小游戏检测

`tracker/` 已接入用户的 `liedetect_yolo`（yolo-identity-v2-cpu3，启动准入 baseline-v2.7），
替换原 OpenCV 版（guarded/scale/identity_v6 已删除）。只接入核心识别模块，不启动原包的 Web GUI、
独立截屏器（mss）或输入控制器（`tools/`）：

- `realtime_tracker.py` → `yolo_motion_tracker.YoloMotionTracker`：YOLO 候选框 + 相位配准背景残差
  + 运动排序（`models/identity_motion_v1.json`，纯 NumPy）选出真目标。
  YOLO 未匹配目标时继续使用现有轨迹预测，不切换到 OpenCV 跟踪；已移除回退接口及其专用诊断。
  启动目标捕获、弹窗识别和背景配准仍使用 OpenCV 图像处理。
- `yolo_tracker.py`：YOLO 推理（`models/lie_yolo11s.pt`），设备自动选 CUDA → Intel XPU → CPU；
  环境变量 `LIE_YOLO_DEVICE` / `LIE_YOLO_WEIGHTS` / `LIE_YOLO_IMGSZ` 可覆盖。
- `startup_*.py` / `yolo_startup_tracker.py`：预告窗与石盘的启动准入；对话框关闭由跟踪器判断。
- `baseline_tracker.py` / `dialog_detector.py`：供启动捕获使用；初始目标圆度门槛已调整以兼容尖刺形目标。
- `state_machine.py`：原包版本，仅改为包内相对导入（预告扫描自身按 5Hz 缓存，旧的
  `dialog_poll_every` / `countdown_poll_every` 参数已移除）。

依赖：`torch`、`torchvision`、`ultralytics`、`scipy`（见 requirements.txt）。

接线：`AntiCheatLoop` 独立线程从 `CaptureManager` 取最新帧（待机 5Hz、预告/小游戏最高 60Hz），
预告或小游戏出现即暂停会话（`combat.pause`，路线进度保留）；回到待机、通过弹窗关闭后等 `resume_delay_s`
继续同一会话（`control.py`）。用户手动启动/停止或急停会取消待恢复。
自动通关（`anticheat.auto_solve`）：`mouse.py` 的 MouseFollower 在小游戏 ACTIVE 期间把光标移到跟踪目标；
只在「允许控制」打开且游戏画面有效时移动，不按鼠标键；移动统一经 ESP32 硬件鼠标发送；
F7（`interrupt_key`）中断本轮，急停/关闭允许控制也会中断。状态见 `/status` 的 `anticheat` 字段。

鼠标滤波默认 `clean_follow`（`clean_follow.py`，12-03 新增 `human_habit` 真人手玩习惯层）：跟踪器坐标本身以 3~4Hz 来回摆、
还有零点几秒的跳开，先用常速度卡尔曼「清洗」（离预测 >60px 的点先不信，连续 3 帧落在同一新位置才认定换位置并滑过去，
否则当尖峰丢掉），再用带速度前馈的临界阻尼「跟随」接得连续；内部浮点、发送时取整，开局沿用下面 B 的滑行。
28 局离线：折返 0.78→0.07 次/秒、4Hz 以上抖动 47→13%、尖峰 2.1→0.94 次/秒，离图形 p50 +2px、p90 +6px。
「拿不准先不跟」（11-29，`unsure_*`）：检测线程每帧把跟踪器的 (候选分歧 px, 置信度) 随坐标交给 MouseFollower
（`YoloMotionTracker.uncertainty()`，只读）；候选分歧 >20px 或置信度 <0.5 时，远处的新坐标先不认（最多 0.5s）、
近处坐标少信、沿原路径滑行，跟踪器认错又跟回来时光标不跟过去。跟随记录每行多 `spread` / `conf`。
「倒计时静止保持」（11-29，`still_px` / `still_window_s`）：倒计时时图形原地旋转，坐标晃零点几像素会让取整在两个像素间来回翻；
清洗后的目标几乎不动（<15px/s）且光标离它 <3px 时完全冻住；目标离开 5px 或 >30px/s 立刻解冻（小幅挪动停稳后会再冻住）。
图形真的开始移动（持续 >30px/s 0.15s，或离开倒计时位置 15px）或本局开始满 4 秒后，本局不再冻结（只用于倒计时），
下一局 `begin_round(now)` 重新启用。滑行（开局挪到图形上、跳变、光标被纠正）期间不参与冻结。
小游戏结束的日志会写「坐标清洗：认定跳变 N 次、丢弃尖峰点 M 个、拿不准先不认 K 帧」。
参数见 `config/default.yaml` 的 `clean_*` / `follow_w` / `jump_*` / `unsure_*`。
验收通过前保留原方案：`mode: human_pursuit` 切回下面的 B。更早的 One Euro（`one_euro`）从未实机验证，11-29 已删除。

`human_pursuit` 使用用户提供的 `human_mouse.py` **Mode B**（本模块 `human_mouse.py`）：
OU 漂移、静止死区、非线性误差增益、三次 Bézier 插值和速度上限。每帧先把客户区目标换算为屏幕
坐标，结合实际光标位置计算下一点；不叠加旧 One Euro，以免重复滤波。进场使用原 B 的非阻塞逐帧
分支，并修正距目标不足 48px 时可能越过终点的问题。新一局、退出、失焦或超过 250ms 无更新时清理状态。
此移植只计算轨迹，由 MouseFollower 统一检查控制开关与中断后发送，不直接调用原文件的 SendInput。
`anticheat.mouse_smoothing.mode: human_pursuit` 启用 B（参数内置）；`enabled: false` 使用原始目标点。
轨迹日志仍记录客户区的 `target` / `smoothed` 和屏幕的 `screen` / `cursor`，可用于实机对比。

其余模块（11-27 整理后）：
- `control.py`：`LieDetectorControl`，ConsoleCore 的测谎编排 mixin（组装鼠标后端/滤波/平时挪鼠标、事件处理、暂停与恢复、通过弹窗）；
- `human_path.py`：拟人路径公式（Fitts 时长、minimum-jerk、Bézier 弯曲）与 `HumanMover`，平时挪鼠标和开局滑行共用；
- `idle_mouse.py`：`IdleMouse`，平时定时挪鼠标（与键盘方向/移动键互斥防“三只手”）、测谎预告就位、找不到光标时归位；
- `cursor_check.py`：`CursorCheck`，双机时在采集画面里核对光标并纠正记账（找光标本身在 `src/capture/cursor.py`）。

离线证据（`.runtime/m6/`）仍是旧版本记录，不代表 baseline-v2.6 的实机通过率；新算法需在游戏中确认。

对外接口（状态字段、事件、控制入口、配置及 UI 待做项）见 `docs/specs/M6_INTERFACE.md`。
