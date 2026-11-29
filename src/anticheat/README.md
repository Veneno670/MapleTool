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
只在「允许控制」打开且游戏前台时移动，不按鼠标键；移动经当前输入后端发送（Win32 或 ESP32）；
F7（`interrupt_key`）中断本轮，急停/关闭允许控制也会中断。状态见 `/status` 的 `anticheat` 字段。

鼠标滤波默认使用用户提供的 `human_mouse.py` **Mode B**（本模块 `human_mouse.py`）：
OU 漂移、静止死区、非线性误差增益、三次 Bézier 插值和速度上限。每帧先把客户区目标换算为屏幕
坐标，结合实际光标位置计算下一点；不叠加旧 One Euro，以免重复滤波。进场使用原 B 的非阻塞逐帧
分支，并修正距目标不足 48px 时可能越过终点的问题。新一局、退出、失焦或超过 250ms 无更新时清理状态。
此移植只计算轨迹，由 MouseFollower 统一检查控制开关与中断后发送，不直接调用原文件的 SendInput。
`anticheat.mouse_smoothing.mode: human_pursuit` 启用 B；`one_euro` 切回原 One Euro + PursuitFilter，
旧 `min_cutoff_hz` / `beta` / `deadzone_px` 等配置仅在该模式生效；`enabled: false` 使用原始目标点。
轨迹日志仍记录客户区的 `target` / `smoothed` 和屏幕的 `screen` / `cursor`，可用于实机对比。

其余模块（11-27 整理后）：
- `control.py`：`LieDetectorControl`，ConsoleCore 的测谎编排 mixin（组装鼠标后端/滤波/平时挪鼠标、事件处理、暂停与恢复、通过弹窗）；
- `human_path.py`：拟人路径公式（Fitts 时长、minimum-jerk、Bézier 弯曲）与 `HumanMover`，平时挪鼠标和开局滑行共用；
- `idle_mouse.py`：`IdleMouse`，平时定时挪鼠标（只在双机）、测谎预告就位、找不到光标时归位；
- `cursor_check.py`：`CursorCheck`，双机时在采集画面里核对光标并纠正记账（找光标本身在 `src/capture/cursor.py`）。

离线证据（`.runtime/m6/`）仍是旧版本记录，不代表 baseline-v2.6 的实机通过率；新算法需在游戏中确认。

对外接口（状态字段、事件、控制入口、配置及 UI 待做项）见 `docs/specs/M6_INTERFACE.md`。
