# M6 测谎小游戏检测

`tracker/` 来自用户 liedetect_0930（identity-v6d，MANIFEST 来源提交 2686e9f）。相对原包的改动：

- `state_machine.py`：包内相对导入；新增 `dialog_poll_every` / `countdown_poll_every` 参数（默认 8/4 保持原行为，MapleTool 已按时间节流故传 1）；小游戏存活判定增加 `_check_dialog_chrome`（弹窗标题栏近白色占比 ≥0.5）。原石纹判据在废都砖墙背景上关闭后仍判存活（F162 帧），实录 44 段小游戏中标题栏占比 p5=0.938、关闭后 ≤0.16。
- 未复制 `window_capture.py`（依赖 mss，MapleTool 使用自己的 WGC 捕获）、`tools/`（网页端/离线端/鼠标接管）。
- 其余核心文件逐字节未改。

接线：`AntiCheatLoop` 独立线程从 `CaptureManager` 取最新帧（待机 5Hz、预告/小游戏 30Hz），
预告或小游戏出现即 `combat.stop_session`；回到待机 `resume_delay_s` 秒后按被打断时的 strategy
自动 `start_session`，未就绪每秒重试至 `resume_timeout_s`。用户手动启动/停止或急停会取消待恢复。
不会代替用户完成小游戏（不移动鼠标）。状态见 `/status` 的 `anticheat` 字段。
