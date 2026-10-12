# M6 测谎小游戏检测

`tracker/` 来自用户 liedetect_0930（identity-v6d，MANIFEST 来源提交 2686e9f）。相对原包的改动：

- `state_machine.py`：包内相对导入；新增 `dialog_poll_every` / `countdown_poll_every` 参数（默认 8/4 保持原行为，MapleTool 已按时间节流故传 1）；小游戏存活判定增加 `_check_dialog_chrome`（弹窗标题栏近白色占比 ≥0.5）。原石纹判据在废都砖墙背景上关闭后仍判存活（F162 帧），实录 44 段小游戏中标题栏占比 p5=0.938、关闭后 ≤0.16。
- 未复制 `window_capture.py`（依赖 mss，MapleTool 使用自己的 WGC 捕获）、`tools/`（网页端/离线端/鼠标接管）。
- 其余核心文件逐字节未改。

接线：`AntiCheatLoop` 独立线程从 `CaptureManager` 取最新帧（待机 5Hz、预告/小游戏最高 60Hz），
预告或小游戏出现即 `combat.stop_session`；回到待机 `resume_delay_s` 秒后按被打断时的 strategy
自动 `start_session`，未就绪每秒重试至 `resume_timeout_s`。用户手动启动/停止或急停会取消待恢复。
自动通关（`anticheat.auto_solve`）：`mouse.py` 移植原包 MouseFollower（SetCursorPos + 绝对坐标
mouse_event），小游戏 ACTIVE 期间把光标移到跟踪目标；只在「允许控制」打开且游戏前台时移动，不按鼠标键；
F7（`interrupt_key`）中断本轮，急停/关闭允许控制也会中断。状态见 `/status` 的 `anticheat` 字段。

离线证据（`.runtime/m6/`）：44 段实录中，录像里旧方案控制的绿色游戏光标与 v6d 目标距离
中位 14.2px、≤30px 78.6%、>60px 8.8%（14909 帧）。这是两个估计间的一致性，不是通过率；
实机通过/失败需在游戏中确认。

对外接口（状态字段、事件、控制入口、配置及 UI 待做项）见 `docs/M6_INTERFACE.md`。
