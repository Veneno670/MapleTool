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
预告或小游戏出现即 `combat.stop_session`；回到待机 `resume_delay_s` 秒后按被打断时的 strategy
自动 `start_session`，未就绪每秒重试至 `resume_timeout_s`。用户手动启动/停止或急停会取消待恢复。
自动通关（`anticheat.auto_solve`）：`mouse.py` 移植原包 MouseFollower（SetCursorPos + 绝对坐标
mouse_event），小游戏 ACTIVE 期间把光标移到跟踪目标；只在「允许控制」打开且游戏前台时移动，不按鼠标键；
F7（`interrupt_key`）中断本轮，急停/关闭允许控制也会中断。状态见 `/status` 的 `anticheat` 字段。

离线证据（`.runtime/m6/`）仍是旧版本记录，不代表 baseline-v2.6 的实机通过率；新算法需在游戏中确认。

对外接口（状态字段、事件、控制入口、配置及 UI 待做项）见 `docs/specs/M6_INTERFACE.md`。
