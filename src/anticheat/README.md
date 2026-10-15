# M6 测谎小游戏检测

`tracker/` 已接入用户手动更新的 `C:\Users\49703\Desktop\liedetect_1013_2`（baseline-v2.6）。
主程序只接入核心识别模块，不启动原包的 Web GUI、独立截屏器或输入控制器：

- `baseline_tracker.py`：baseline-v2.6 因果单帧追踪与旋转引导全局复锁。
- `guarded_tracker.py` / `realtime_tracker.py`：单帧闪光隔离、检查点回放和创新跳变保护。
- `state_machine.py`：改为包内相对导入；保留 MapleTool 的 `dialog_poll_every` /
  `countdown_poll_every` 参数（主程序按时间节流时设为 1），并保留弹窗标题栏二次校验。
- `optical_flow_worker.py`：随核心包接入，供后续实验使用；当前主流程不直接启用。
- 未复制 `window_capture.py`（依赖 mss，MapleTool 使用自己的 WGC 捕获）和 `tools/`
  （网页端/离线端/独立输入控制）。

接线：`AntiCheatLoop` 独立线程从 `CaptureManager` 取最新帧（待机 5Hz、预告/小游戏最高 60Hz），
预告或小游戏出现即 `combat.stop_session`；回到待机 `resume_delay_s` 秒后按被打断时的 strategy
自动 `start_session`，未就绪每秒重试至 `resume_timeout_s`。用户手动启动/停止或急停会取消待恢复。
自动通关（`anticheat.auto_solve`）：`mouse.py` 移植原包 MouseFollower（SetCursorPos + 绝对坐标
mouse_event），小游戏 ACTIVE 期间把光标移到跟踪目标；只在「允许控制」打开且游戏前台时移动，不按鼠标键；
F7（`interrupt_key`）中断本轮，急停/关闭允许控制也会中断。状态见 `/status` 的 `anticheat` 字段。

离线证据（`.runtime/m6/`）仍是旧版本记录，不代表 baseline-v2.6 的实机通过率；新算法需在游戏中确认。

对外接口（状态字段、事件、控制入口、配置及 UI 待做项）见 `docs/M6_INTERFACE.md`。
