# M7 实施记录

> 历史归档（2026-10-20）：本文记录旧阶段实现，不作为当前代码规范或验收结论。当前说明见[现行依据](../../../../README.md)。原位置：`docs/M7_IMPLEMENTATION.md`。

基线 origin/main = 41305f3；独立分支 codex/m7-console。
工作目录 C:/Users/49703/.codex/worktrees/m7-console/MapleTool。
计划 docs/M7_PLAN.md，规格 docs/archive/2026-10-m7-preview/M7_SPEC.md。用户已授权完成后推送 main。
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

- Task 6: complete — 12 configuration tests passed, including whitelist, unknown-field preservation, revision conflicts, replacement failure and restart semantics.
- Task 7: complete — diagnostic/recording tests passed; later review added JSON export, exclusive directory lease and ownership-checked completed-session pruning.
- Product Design: user selected first displayed visual. Native PySide6 preserved per project requirements; no web template or real backend introduced. Local Tabler SVG icons vendored with license.
- Task 8: complete — integrated journey, emergency on five pages, slow sampler/event flood/record-close, synthetic versioned route fixture, Windows junction escape test. Initial new regression exposed missing poller invalidation; fixed. Another regression exposed negative start result reported as success; fixed.
- Final verification: 51 passed, 0 skipped; compileall passed. Offline Qt capture generated five pages at1280×800/1600×1000 and minimum1000×680 plus empty/stale/error/long-message/M6 states. design-qa.md final result passed after white-scroll background, clipped readiness and long-event-height fixes.
- Self-review: no production imports/network/control bridge; protected paths absent from task diff. Original m5-combat checkout and M6 changes remain outside this branch. Remote origin/main still41305f3 at final pre-push fetch.
- Limitations: synthetic fixture is not captured M5 evidence; native DPI variants and real game integration unverified; config final-check/replace race documented; backend operations must be bounded.
- Delivery: independent launcher and usage/report/integration docs. User authorization permits publishing branch and fast-forwarding remote main; this is code delivery only, not changing the production launcher.

## 后续离线增量

用户授权先完成不依赖M5/M6接口的离线流程。已完成版本化会话包与资源包、只读ReplayBackend及独立入口、播放/暂停/定位/倍速、历史配置只读、资源目录专属配置、协作保存锁、模拟M6准入、启动与采样超时、可取消故障后端、一键验收报告。

最终79项测试通过；13个快照、43条事件的样例重新解析通过。Qt 100%/125%/150%离线渲染通过。该轮发现并修复事件列表滚动条viewport振荡导致布局循环，并增加带进程超时的回归；高DPI SVG改为显式逻辑绘制边界。真实接口、真实挂死驱动、线上实测与入口切换继续延期。


2026-10-12 接口对齐版：七页离线 UI、测谎自动恢复倒计时/本次取消、巡逻编辑、系统状态、工具占位及管理员启动入口已实现。110 项测试通过；28 个快照、80 条事件；三种缩放离屏验收通过。仅提交 M7 分支，真实后端仍未接入。最新操作与限制见 [M7_OFFLINE.md](../../2026-10-m7-preview/M7_OFFLINE.md)。
