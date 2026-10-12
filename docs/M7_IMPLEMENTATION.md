# M7 实施记录

基线 origin/main = 41305f3；独立分支 codex/m7-console。
工作目录 C:/Users/49703/.codex/worktrees/m7-console/MapleTool。
计划 docs/M7_PLAN.md，规格 docs/M7_SPEC.md。用户已授权完成后推送 main。
原始工作目录不修改，M5/M6未提交文件不纳入此分支。

## 决策与进度

- Ruling: 从origin/main而非m5-combat建立分支，避免合并携带M5未合并提交；代价是无法直接使用较新的M5实现，符合模拟后端边界。
- Ruling: 使用已存在依赖环境的本地.venv目录链接，不安装/升级共享依赖；发布脚本不包含本机绝对路径。
- Ruling: 按已批准隔离计划，仅运行M7测试，不运行M5/M6实机/高负载测试；不声称旧业务回归通过。
- Ruling: Windows下以本文持续记录进度与测试日志替代skill的shell bookkeeping脚本，避免额外修改共享Git忽略配置。
- Pre-flight: 步骤1路径供6/7使用；步骤2快照供3/4/5/7使用；步骤3取消契约供8验证。FrameView增设可选overlay_frame_id，以便拒绝不同帧叠加；配置只写独立目录；所有界面只依赖m7模块。

- Task 1: complete — isolation RED 4 failed → GREEN 4 passed; entry rejects live and production imports; path and link escape rejected.
- Correction Task 1: actual GREEN was 3 passed / 1 skipped (Windows symlink privilege unavailable); preceding 4-passed line was inaccurate. Junction-specific coverage will replace this skip.
- Task 2/3: complete — 7 missing-feature failures and 1 window integration failure observed; current suite 11 passed / 1 skipped. Slow pending starts cancelled at backend before shutdown; no real input.
- Task 4/5: complete — 4 missing-feature failures observed (frame contract test already covered existing implementation); initial map run exposed unowned QGraphicsScene collected by Qt/Python. Added explicit QObject parent/reference; suite 16 passed / 1 skipped. Same-frame pixels copied, hidden preview deferred, stale position hidden, invalid route index unknown.
