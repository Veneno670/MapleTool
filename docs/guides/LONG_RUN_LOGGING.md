# 长测日志记录与复盘指南

日志记录与容量管理默认启用（`diagnostics.enabled: true`），无需启动单独采集脚本。每次进程启动自动创建 `.runtime/run_logs/<日期-时间-p进程号>/`。

## 检查结论与记录方案

原有 `.runtime/logs/console.log` 每 20 MiB 轮转，只保留 5 个备份，且受
StorageManager 清理影响。战斗 JSONL 虽然保留事件，但没有连续的定位和人物识别结果；
性能数据仅在内存中保留最近 60 秒。仅扩大原日志上限无法支持识别器对照。

现在保留原日志供界面兼容，另按进程启动建立 `.runtime/run_logs/日期-时间-p进程号/`。
没有选择双识别器同时运行，以免额外计算影响待测识别器。没有默认录制全程视频，
因为这次记录以长测诊断为主。JSONL 通过有界队列交给独立线程写入，每 64 MiB
生成下一段，每秒刷新缓冲。记录目录受独立的日志总预算管理。

## 保存内容

- `manifest.json`：启动时间和时钟对应关系、实际识别器、有效配置、OpenCV 线程数、
  Python/OpenCV 版本、当前源码和角色模板 SHA-256。配置中的敏感键被遮盖。
- `console.log`：本进程 INFO 及以上 Python logging 输出，包含线程名称和异常栈；16 MiB 轮转，3 个备份。
- `stdio.log`：Python 标准输出/错误（包括 print），同样按 16 MiB 轮转、3 个备份；第三方原生库直接写 OS 句柄的输出不保证捕获。
- `faults.log`：Python faulthandler 支持的致命错误栈，正常情况下为空。
- `records-000001.jsonl` 等：每次实际完成的小地图定位、人物感知结果、所有 core.emit
  事件、每 5 秒健康与巡逻状态快照，以及正常关闭的 `run_end`。

逐帧结果含帧号、采集后端、采集时间、记录时间、帧龄、处理耗时、坐标、平台、
小地图匹配分数/保持/歧义、人物身份和位置来源/失败原因/内部诊断、按键与巡逻上下文。
不保存图像数组，也不会额外调用识别器。所谓“逐帧”是实际处理帧，不是所有显示器刷新帧。
健康记录保存巡逻策略、路线、当前目标、事件日志位置、恢复状态、统计、CPU、内存、线程/句柄数和磁盘剩余空间。
CPU 首次读数为基线，之后为相邻健康采样之间的进程占用。

## 实机测试与复盘

1. 正常退出并重新启动 MapleTool，确认启动日志中 ESP32 固件版本、采集卡、角色模板与怪物检测后端均正常。
2. 跑完巡逻后**正常关闭主程序**，让后台日志队列写完并输出收工按键统计与点按时长统计。
3. 保留完整 `.runtime/run_logs/<运行目录>` 与对应 `.runtime/combat/` 战斗事件文件。

### 综合巡检（推荐）

对照[实测验证标准](../reports/2026-11-25_实测验证标准.md)自动检查击杀、瞬移、按键、平时挪鼠标、视觉定位及拟人化专项指标：

```powershell
.\.venv\Scripts\python.exe scripts/diagnostics/review_run.py
# 指定某次运行目录：
.\.venv\Scripts\python.exe scripts/diagnostics/review_run.py '.runtime/run_logs/<运行目录>'
```

### 定位与感知汇总

对比单次或多次运行的定位比例、耗时 P95、最大帧龄与停止原因：

```powershell
.\.venv\Scripts\python.exe scripts/diagnostics/summarize_run.py '.runtime/run_logs/<运行目录A>' '.runtime/run_logs/<运行目录B>'
```

输出中 `clean_recording` 只表示 JSONL 记录链路完整、有正常结束标记且无写入丢帧/清理标记，不代表实机识别或巡逻零异常。

> 注：通过 `/status`（桥接启用时）可查看 `diagnostics` 与 `log_storage` 运行状态。

## 边界与保留

默认 `diagnostics.storage_limit_gb: 8`，合并管理 `.runtime/run_logs`、`logs`、`combat`。
`diagnostics.min_free_disk_gb: 5` 为磁盘预留，`cleanup_interval_s: 30` 为后台检查周期。
清理器启动时即检查，优先清理旧运行，之后清理共享日志备份与本轮最旧的已关闭分段。
战斗事件每 64 MiB 分段。当前 JSONL、当前战斗分段、配置档案和本轮受轮转限制的文本日志受保护。
本轮单次文本日志最多约 128 MiB（console 与 stdio 各 64 MiB），兼容 console 最多约 120 MiB。
总预算是周期清理目标，检查间隔内和受保护文件可能造成短时超额；空间压力持续时，暂停写入详细记录，
记录 `storage_dropped`，空间恢复后继续写入。健康记录和正常结束标记继续保留。
历史分段被清理后，`retention.json` 保存清理数量，汇总将标记记录不完整；旧运行被全部清理后目录会被移除。
文本日志轮转会丢弃较早文本，JSONL 的 clean_recording 不保证文本日志也完整。
截图/实验维持原 `runtime.storage_limit_gb: 5` 的独立预算，测谎录像另受自己的保留策略管理。
需要保留的对照实验应在测试完成后复制到日志目录之外归档，以免后续长测清理旧记录。
进程被强杀或断电可能损失队列与最近缓冲的记录，缺少 run_end 会在汇总中标记。
没有逐条 fsync，不保证断电持久化。INFO 以下的调试日志默认不保存。
普通事件截图仍遵循原有截图保留策略，不是全程录像；仅凭识别器自身输出无法判定所有误识别。
如遇“日志说正常但画面不对”，请记下时间点并保留对应截图/录像，用于人工判断。
