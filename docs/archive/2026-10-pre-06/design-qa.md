# 当前验收状态：1280×800 布局与字体调整

> 历史归档（2026-10-20）：本文记录旧阶段实现，不作为当前代码规范或验收结论。当前说明见[现行依据](../../../README.md)。原位置：`design-qa.md`。 旧对照截图已保存在项目外的清理归档中。

> **真实接入检查补充（2026-10-14）：** 五页工作区已接真实宿主接口。检查 `.runtime/m7/live-integration-qa/` 的未连接、假后端连接、配置/高级设置、诊断、地图和工具截图；保持 1280×800。配置新增已授权的按角色截图入口与本地技能来源说明。诊断缺失 FPS 由 None 改为“—”，重新捕获并打开核对；日志目录已指向真实宿主目录。截图仅是注入数据的原生渲染，不能证明真实游戏连接或完整像素复刻。完整测试 1270 passed，最终错误提示细化后接入专项 73 passed；实机及整体视觉完全一致的验收仍未通过。

2026-10-14：按用户最新要求，主窗口默认客户区改为 **1280×800 逻辑像素**。Windows 标题栏不包含在客户区内。五页在默认尺寸下以 1:1 控件比例显示；1100×700 下整体缩放以保持主要操作可见。

继续使用 Product Design 的 image-to-code 和设计复核流程，参考图为 `docs/m7-design/approved-2026-10-14/`。最新尺寸与字体要求优先于参考图原始的 1487×1058 绝对坐标。

- 字体层级：标题 20/600，区域 18/600，模块 16/600，正文及输入 14/400，导航和按钮 14/500，辅助说明 12/400，状态 12/500；表格正文 14px。
- 地图路线恢复左画布、右路线设置、平台独立移除、折叠动作/防击落设置和单行离线工具栏。
- 配置保留角色/技能与测谎设置双栏，工具记录保留工具入口和独立详情页。
- 修复诊断日志横向滚动条；长内容省略显示，悬停查看全文。修复总览底部提示换行。

截图：`docs/m7-design/fidelity-rebuild-2026-10-14/1280x800/`，六张原生客户区截图（五页及记录详情）均已打开检查。诊断和记录截图明确使用 QA 注入数据，运行时无数据仍显示空状态。可用 `python -m m7.workspace_qa` 重现。并排对照保留双方原始尺寸并标注，不能用其直接声称像素级相同。

验证：`tests_m7/test_workspace.py` 12 项通过（4.73 秒）；覆盖默认尺寸、五页切换、默认无缩放、小窗口点击和弹出菜单、日志长文本无横滚、配置草稿保存/冲突及小数保留、路线功能。当前截图确认主要控件未裁切。

**本轮尺寸与布局检查通过；“与所选设计完全一致”的整体验收仍未通过。** 背景纹理、地图原始素材与设计图的画面比例、部分间距及原生控件细节仍有差异。真实后端、正式配置写入、实时游戏画面和真实显示器 DPI 尚未在本轮验证。功能测试通过不能替代这些验收。

---

# 历史验收记录（不代表当前五页还原度已通过）

> **2026-10-14 复核更正：当前五页还原度不通过。** 此前五页前端的 passed 判定已撤销。详见 [逐页审查与本轮截图](docs/M7_UI_FIDELITY_AUDIT.md)。历史功能测试结果不构成视觉验收。

# M7 Product Design 方案1：原生界面验收

final result: passed



## 对照依据与范围

用户选择最近一组展示结果中的第1张。源图：`docs/m7-design/source-option-1.png`（1586×992）。实现：原生PySide6客户区截图 `.runtime/m7/qa/overview-1280.png`（1280×800）。

源图等比例近似缩小至1280×800，原生Qt客户端保持1280×800、1倍像素密度；源图原比例与目标差异不足0.1%。非Web界面，没有CSS viewport或浏览器console。用户已指定延续PySide6，所以使用原生Qt渲染与控件操作测试，未创建网页替代桌面程序。

匹配状态：深色、待机、模拟许可开启、全部条件就绪、施法/估算击杀0、决策8.2ms。事件时间和消息由实际模拟初始化生成，未伪造固定的参考时间。

完整同输入并排证据：`.runtime/m7/qa/compare-final.png`，左为源图，右为实现（合计2560×800）。已实际打开并审阅，未只凭源码或分离图片作结论。
局部同输入证据：`compare-header.png`、`compare-checks.png`、`compare-controls.png`。重点检查标题/字体、四条条件、常驻按钮和图标。

## 问题与修复历史

| 轮次 | 发现 | 修复与复查 |
|---|---|---|
| 初次 | P1：滚动内容默认白色，主内容失去对比 | 为Qt滚动区和内容指定深色；compare-initial.png → compare-final.png |
| 初次 | P2：第四条条件被裁切，标题副文案意外换行 | 缩减内容间距，标题副文案保持单行；后来将区块间距调整为16px以恢复视觉节奏；四条在1280×800完整可见 |
| 小窗口/长文本 | P2：最近事件触发横向滚动，长中文和事件类型高度不足 | 按viewport宽度换行、禁止横滚；继承主题字体后计算行高；overview-1000.png复查，消息完整到摘要省略号，完整内容可通过tooltip/诊断查看 |
| 完成复查 | 无剩余P0/P1/P2 | 在最终完整及局部并排输入中复核；五页、错误与空状态检查完成 |

初次证据：`.runtime/m7/qa/compare-initial.png`。最终证据可运行 `python -m m7.qa_capture` 重生成。最小窗口的内容可纵向滚动，底部操作条始终显示；这属于桌面最小尺寸设计，不按手机布局处理。

## 五项必检结果

- 字体与排版：系统Microsoft YaHei UI，34px会话标题、25px指标、19px区块、14px正文。offscreen显式加载微软雅黑，中文无缺字。原生字体渲染与参考位图抗锯齿存在预期差异，层级保持。小窗口长消息按实际字体计算行高。
- 布局节奏：保留左侧导航、会话标题、三项内联指标、双配置块、四条检查、右侧状态和底部常驻操作。Qt布局加入底部结果提示和演示场景选择，形成必要的原生差异；不遮住开始/停止/急停。1280与1600无需总览滚动，1000宽内容可滚动。
- 颜色：深蓝底、浅色文字、青绿就绪/开始、红色急停，选中导航青绿；边框和分隔线保持低对比。焦点边框可见，状态同时有文字，不仅依赖颜色。
- 素材与图标：参考总览没有照片、头像或插画；标准UI图标使用固定版本Tabler本地SVG与MIT许可证，不用emoji或自造SVG替代。源图中的窗框按钮交由原生操作系统标题栏，不在客户端伪造。其他页的几何场景和地图是坐标测试数据绘图，不是参考设计中的装饰素材。
- 文案：保留“会话待机”“运行配置”“启动条件检查”“最近状态”和明确的模拟/未连接标识。配置块点击进入真实编辑页；不画不可用的下拉箭头。说明真实服务未接入，估算统计不改称精确击杀。

## 功能与其他状态

专项测试51项通过：五页切换及急停、倒计时/取消、配置保存重开、慢采样/事件洪水/退出、截图录制与诊断。原生Qt测试和截图捕获无未处理异常。未做浏览器测试，因为交付不是网页。

已检查截图：五页1280×800和1600×1000；`no_window-page1.png`、`stale-page1.png`、`map-empty.png`、`map-tower.png`、`config-error.png`、`m6-long-message.png`、`overview-1000.png`。独立预览可以点击配置保存、导出事件和录制，结果写入M7路径。

P3后续：可针对Windows不同DPI提高图标像素密度并验证系统字体缩放；参考与原生控件箭头、checkbox外观不要求位图级一致。实机游戏与真实M6状态未验证，属于接入阶段而非设计QA证据。

## 完成清单

- [x] 源图与实现同输入、同状态归一化比较。
- [x] 完整布局和局部字体/条件/操作区复查。
- [x] P1/P2修复后重新捕获并复核。
- [x] 五页、多尺寸、长文案、错误、空状态及模拟M6。
- [x] 记录原生平台差异、未测试DPI与未接入范围。

## 后续离线版增量验收

保留方案1的主布局，新增只读回放侧栏与诊断导出。回放明确显示“历史状态”，模拟开始/停止/急停和M6注入禁用；禁用按钮灰显。离线资源页面使用实际导入的名称和拓扑，无图像时不冒充真实地图。

新增证据：.runtime/m7/qa/offline-replay-0-1.png、offline-replay-4-1.png、offline-resources-2-1.png、offline-resources-3-1.25.png和offline-replay-0-1.5.png。逻辑窗口1280×800；125%为1600×1000像素，150%为1920×1200像素。已实际打开检查，三个比例的常驻操作条均在可见区域。

增量修复：P1长事件列表反复布局造成CPU持续占用，固定滚动条预留宽度后复跑三个比例成功；P2高DPI SVG被裁切，显式逻辑坐标绘制边界后重新捕获125%/150%确认图标完整。原方案对照仍使用compare-final.png同输入并排图；纯回放文案/控件是新增只读模式，不假定源图已有该状态。79项功能测试通过。

本轮离线渲染不代表Windows真实多显示器切换或游戏测试。增量final result: passed。


## 2026-10-12 接口对齐版复核

沿用方案 1 的原生 Qt 风格，新增 M6 与工具记录页面。100%/125%/150% 离屏截图已生成，检查 M6 倒计时/取消、工具占位、地图编辑和总览。修复总览恢复提示错误插入横向布局导致独立窄列的问题，现为左侧内容中的提示条；底部急停持续可见。自动测试 110 项通过。截图目录 `.runtime/m7/qa/offline-resume-*` 与 `offline-resources-*`。真实 UAC 和游戏控制未实测。

## 2026-10-12 高清巡逻编辑器 QA

Source visual truth: `C:/Users/49703/.codex/generated_images/01a12f72-e9fb-7f60-a8af-b8845dc2843f/exec-f4bee1ec-ccfa-42a0-aeda-3ab08544fc77.png`。
Implementation screenshot: `C:/Users/49703/.codex/worktrees/m7-console/MapleTool/.runtime/m7/qa/render/selection.png`。

源图与 Qt 客户区均 1586×992 像素；Qt 逻辑 viewport 1586×992，devicePixelRatio=1。不是浏览器页面，无 CSS viewport。比较不含系统窗框，使用同一三平台选择、尚未生成的状态；不做密度缩放。真实地图编号/坐标与示意图不同，此内容差异在下文明确记录。

Full-view comparison evidence: `.runtime/m7/qa/render/comparison-final.png`（3172×992，同图左右并排，已打开检查）。
Focused comparison evidence: `.runtime/m7/qa/render/inspector-comparison-final.png`（802×910，右栏与底部动作区，同图并排，已打开检查）。另外打开检查 `generated.png`、`action.png`、`compact.png`（1080×720）、`single.png`。

### Findings and comparison history

1. 初版 `comparison.png` / `inspector-comparison.png`：P2 标题折行、模式说明挤窄；字号过小、平台信息缺少视觉分组、选中范围过亮。修复为标题不折行、字号 16px、右栏卡片分组、较低透明度的完整地板高亮，并加入真实编号/访问序号。
2. `comparison-v2.png` / `inspector-comparison-v2.png`：P2 离线徽章折行；逐段动作小数过长出现水平滚动条；端点文字重叠。修复徽章宽度、动作 X 显示到 0.1px（保存保持原数值）、动作列表换行与禁用水平滚动、仅首选平台/悬停平台显示端点文字。横向画布滚动条统一深色，补充 Tabler 保存/打开/循环图标。
3. 最终 `comparison-final.png` / `inspector-comparison-final.png`：上述问题已修复。紧凑态复查发现缩放后的右端点文字偏移使用旧比例；每次 fit/zoom 后重绘文字锚点，重新捕获 `compact.png` 确认 x=1700 完整可见。整体和局部均重新打开检查，无剩余 P0/P1/P2。

### Required fidelity surfaces

- Fonts/typography：微软雅黑 UI，系统字体加载；标题 34px、章节 25/19px、正文 16px。标题与徽章不折行；实际动作列表小数长度受控，紧凑布局无操作文本截断。生成示意图的字体以原生系统字体近似，不追求生成文字的位图形状。
- Spacing/layout rhythm：地图主区、右栏、常驻底部生成/保存/启动布局保留；最大 380px 右栏、20px 外边距。为新增逐段动作预览，右栏采用“平台/动作”标签页；保存/生成固定底部，最小 1080×720 时仍可见。
- Colors/tokens：深蓝底、薄蓝边界、薄荷选中/主操作、琥珀动作线、灰色未接入控件。MapleTool 的 Tool 薄荷色；平台高亮降低透明度避免遮蔽原素材，文字增加深底以保证可读。
- Image quality/asset fidelity：真实 `scene.png` 4670×2123 原素材、等比显示，不用代码重画地图。设计图是示意地图，实际全图更宽，因此 fit 状态有纵向留白；不裁掉真实 P50 的全宽。实际 P39/P27 与示意图不同，全部按真实地板链编号/坡面显示，属于正确数据替换。按钮图标使用现有 Tabler MIT 系列、同一固定提交的 SVG；不手绘替代素材。
- Copy/content：明确“离线编辑”“拓扑通过”“末段闭环”“掉落回归待实测”“预计每圈”；完整范围与巡逻端点留距分开说明。生成之前保存禁用，生成成功才启用；启动始终显示未接入。

有意交互调整：真实 Qt 列表原生拖动排序、双击定位，移除/清空使用列表下方按钮；循环顺序显示实际平台编号，替代示意的圆形序号。完整地图 fit/拖动/缩放替代源图中的装饰性缩略导航；新增动作页以支持当前用户要求。以上不阻碍整平台选择或路线预览。

### Implementation checklist / functional evidence

- [x] 空选择、三平台选择、生成成功、单平台、逐段定位、紧凑布局已捕获。
- [x] 真实 P50 范围/坡面、终点步行计价、末段不可达、排序失效、迟到结果丢弃、草稿隔离与源地图不写缓存有自动验证。
- [x] 123 项 M7 测试通过；最新原生截图工具运行无未处理异常。无需浏览器控制台检查，因为交付是 PySide6。
- [x] 真实 UAC、游戏实测与新编辑器在 125%/150% 的系统缩放仍未验证；既有主控制台高 DPI 验收不能替代这项。

P3 follow-up polish：可追加真实地图视口缩略导航、键盘选平台及动作预览动画；静态跨平台连线仍只是端点示意。

final result: passed

## 单平台精简增量 QA（2026-10-12）

本轮是对现有代码目标的局部修改，依据用户“多平台非常完美，单平台很多用不到”的反馈。保留已确认的多平台视觉与交互，单平台移除排序、访问顺序和跨平台校验，自动预览取代额外生成操作；平台内闭合验证和存储契约不变。

Source visual truth: `C:/Users/49703/.codex/worktrees/m7-console/MapleTool/.runtime/m7/qa/render/single-before.png`（修改前现有 UI 基线，结合本次明确修改范围）。Implementation screenshot: 同目录 `single.png`。viewport、源图和实现均为 Qt 客户区 1586×992，DPR=1；不是网页，无 CSS 尺寸。状态均为单平台 P50 已生成、未保存，源图/实现都显示 4570px、67.1 秒。未经密度缩放。

完整并排比较：`single-comparison-final.png`（3172×992）；局部并排比较：`single-sidebar-comparison-final.png`（812×910）。均已在同一图片输入中打开检查。另检查 `single-compact.png`、`single-details.png`、`single-details-compact.png`、`single-empty.png`。多平台 `multi-before.png` 与新 `selection.png` 经 RGB 逐像素比较差异边界为 None，证明原布局保持。

Findings / comparison history：

1. 初版精简完整比较 `single-comparison.png` / `single-sidebar-comparison.png` 已显示新摘要替代列表；紧凑态复查发现 P2 卡片留距文本被压掉。随后设两行最小高度并加可滚动的单平台详情区，保证文本完整。
2. 紧凑态再次复查发现 P2 默认面板稍高、“查看详情”按钮底部被裁切。卡片间距降为 8px、面板间距 12px，预计时间的参数说明移入工具提示；默认不展开详情，1080×720 时卡片、留距、详情按钮均完整显示。展开后自动滚动到两段动作，保存/启动保持常驻。
3. 最终完整及局部并排比较、紧凑态、空选择和展开详情重新打开检查：无剩余 P0/P1/P2。初版紧凑截图已被最终截图覆盖，早期问题依据当时工具图像检查记录；最终复核证据为上述独立 final 比较图与状态截图。

Required fidelity surfaces：

- 字体：沿用微软雅黑 UI 与既有 16px 正文、28px 平台编号、19px 预计时间；摘要层级突出平台，正文范围不截断。
- 布局：标题/名称后只放摘要卡、时间、待实测提示与折叠详情；底部保存改为“保存平台”。长详情仅在展开时滚动；1586×992 与 1080×720 的默认态无需滚动。
- 色彩：沿用深蓝背景、薄荷平台编号/保存按钮、灰色未接入入口；没有新增视觉主题。
- 图像：沿用真实高清地图、完整 P50 地板链和端点；仅单平台取消访问序号，未替换素材或裁剪地图。多平台像素输出保持。
- 文案：单平台改为“巡逻平台”“预设名称”“往返范围”“预计往返”；不出现 P50→P50、排序提示或末段闭环标签。预计值工具提示说明默认物理估算且不含战斗停留；掉落回归继续待实测。

Implementation checklist：自动预览、替换平台、改名、保存、从多平台状态读取单平台草稿、清除选择均通过行为测试；后台结果失效规则仍有效。全套 124 项通过，后续最终专项 14 项通过，原生截图运行无未处理异常。真实游戏、UAC 弹窗和新面板高 DPI 尚未实测，未新增接线。

final result: passed

## 路线方向标注增量 QA（2026-10-12）

本轮依据用户“看不清哪个是去、哪个是回”的反馈，为单平台往返增加分轨、箭头、颜色和文字标注，同时为多平台逐段路线增加行进箭头。范围仅限 M7 预览显示，不修改寻路结果、世界坐标、耗时、保存数据或主程序。

Source visual truth：`.runtime/m7/qa/render/single-direction-before.png`（本轮修改前 UI）。Implementation screenshot：同目录 `single.png`，均为单平台 P50 已生成、1586×992 Qt 客户区、DPR=1。完整并排 `direction-comparison.png`（3172×992）与路线局部并排 `direction-route-comparison.png`（2300×245）已打开检查；没有浏览器或 CSS 尺寸转换。

Required fidelity surfaces：沿用微软雅黑、既有深蓝底与真实高清地图；橙色实线在上方表示“1 · 去程 →”，蓝色虚线在下方表示“2 · ← 回程”，颜色之外还有线型和文字区分。箭头按路线切线绘制，随坡面改变方向，大小按屏幕比例保持；详情同步标注阶段和起止 X。完整 P50 范围仍保留，平台标题上移避免与去程标签碰撞。

Findings / fixes：多平台同一路段的对向箭头重叠，已用上下各 8 屏幕像素的显示偏移分开；单平台上下各 11 屏幕像素。最终 `generated.png`、`single.png`、`single-compact.png`（1080×720）、`single-zoom.png`（1.5 倍视图缩放）和 `single-details-compact.png` 均已打开检查，去回方向可辨，详情文字及常驻保存按钮完整，无剩余 P0/P1/P2。跨平台连线仍是动作端点示意。

Implementation checklist：14 项路线专项测试通过，Python 编译与 diff 检查通过，原生截图运行无未处理异常。缩放验证为画布缩放，不代替 Windows 高 DPI 实测；游戏控制保持未接入。

final result: passed

## M7 主界面与高清编辑器衔接 QA（2026-10-12）

范围：已确认的原生 M7 界面与高清编辑器基础上增加地图页入口、保存返回、待用路线显示和继续编辑，不重新设计地图。用户仅授权步骤 1；路线统一管理和正式接线仍待后续步骤。

Source visual truth：`C:/Users/49703/.codex/worktrees/m7-console/MapleTool/.runtime/m7/qa/map-host-before.png` 与同目录 `render/single-host-before.png`（修改前现有界面）。Implementation screenshots：同目录 `handoff/host-current.png`、`handoff/editor-single.png`。主界面源图/实现均 1280×800；高清编辑器均 1586×992，Qt 客户区、DPR=1，无 CSS/浏览器密度转换。

Full-view comparison：`handoff/host-comparison.png`（2560×800）、`handoff/editor-comparison.png`（3172×992），均已作为合并图片打开。Focused comparison：`host-comparison-focus.png`（2100×158）、`editor-comparison-focus.png`（832×292），检查地图入口、标签和保存/返回控件。新增待用路线是新交互状态，不与原模拟地图冒充同态比较；素材、平台范围和方向线复用已确认的高清画布。新增状态截图 `host-empty.png`、`host-single.png`、`host-multi.png` 与各自紧凑版本已捕获复核。

Findings / comparison history：

1. [P2，已修复] 首次缩至 1000×680，高清地图仍沿用大窗口比例，P50 被裁掉（`host-multi-compact-first.png`）。新增窗口尺寸变化后的延迟适应窗口；第一次修复证据 `compact-fix-comparison.png`、`compact-fit-intermediate.png` 保留。
2. [P2，已修复] 完整 fit 后紧凑视图平台标签发生重叠。仅主界面缩略预览启用屏幕文字避让，独立编辑器默认不变。当前会话地图也增加 resize 后 fit，避免新增标签栏使紧凑窗口显示不完整。最终 `compact-final-comparison.png`（2000×680）、`compact-final-focus.png`（1508×218）已打开与初版同态比较；`host-current-compact.png` 再次打开，地图完整、入口和常驻停止/急停均可见。
3. 最终检查 `editor-single-compact.png`（1080×720）、`host-single-compact.png`、`host-multi-compact.png`（1000×680）：返回/保存不截断，待用名称、顺序及估时完整，无剩余 P0/P1/P2。

Required fidelity surfaces：

- Fonts/typography：沿用微软雅黑 UI；主界面 14px 正文、25px 标题、19px 已选名称，编辑器原层级不变。地图文字仍 12pt，紧凑画布标签避让保证可读。
- Spacing/layout：七页侧栏、常驻操作条、地图工具和模拟路线编辑保持；仅地图页增加两个视图，占用约 36px。编辑器的返回按钮与读取草稿同排，保存改为“保存并返回”，不挤占紧凑标题栏。
- Colors/tokens：复用深蓝底、薄荷主操作/选中、既有灰色禁用与红色急停；标签页使用既有配色，没有新主题。
- Image/asset fidelity：原 scene.png、完整平台坡面、方向标记和现有 Tabler 图标复用；主界面以整图缩略显示，允许滚轮缩放。没有重画素材或把演示人物叠到真实地图上。
- Copy/content：区分“当前会话”和“高清离线路线”，显示“已选路线”、地图、模式、顺序、预计耗时；明确“待用草稿 / 未接入”，不将静态预览或模拟运行描述为真实执行。

Implementation checklist：完整离线回归 129 项通过；最后的紧凑显示修正后衔接/地图/路线专项 21 项通过，compileall 通过。单/多平台保存返回、同一子窗口复用、恢复选择再预览、取消保留、写入失败、签名不一致、后台快照不覆盖高清选择、只读/运行禁用和关闭回收均验证；原生 QA 工具无未处理异常。管理员入口保持，截图不提权；真实 UAC、显示器高 DPI 和游戏仍未实测。

final result: passed

## 高清路线管理 QA（步骤 2，2026-10-13）

Source visual truth：`C:/Users/49703/.codex/worktrees/m7-console/MapleTool/.runtime/m7/qa/handoff/host-library-before.png` 与 `editor-library-before.png`（步骤 1 已确认界面）。Implementation：同目录 `host-single.png`、`editor-single.png`。主界面均 1280×800，编辑器均 1586×992，Qt 客户区、DPR=1，不涉及 CSS；同为 P50 往返、67.1 秒状态。

同目录相邻 `library/host-comparison.png`（2560×800）与 `editor-comparison.png`（3172×992）已作为合并图打开；聚焦对比 `host-focus.png`（2080×222）、`editor-focus.png`（832×227）已打开，检查列表/按钮和编辑器载入区。额外状态：`library/restored.png`、`name-conflict.png`、`invalid-compact.png`、`deleted.png` 均已打开检查。主界面 1000×680 和编辑器 1080×720 的最终紧凑图来自 `handoff/host-single-compact.png`、`editor-single-compact.png`。

Findings：没有剩余 P0/P1/P2 视觉问题。功能测试初次发现 Qt findData 对两个值相同但对象不同的 Python tuple 无法匹配，导致恢复后下拉框未选中；最小复现确认根因后改为逐项值比较，重启恢复测试和最终截图确认已修复。这是功能问题，不冒充视觉迭代。新增路线操作行占用约 50px，地图按剩余空间 fit，属于本步功能需要的有意布局变化；完整 P50 范围和去/回标记仍可见。

Required fidelity surfaces：

- 字体：沿用微软雅黑 UI 和既有 14px 正文、25px 标题、19px 选中名称；列表/按钮不换行，完整名称在摘要中显示。
- 布局：主界面在状态提示与摘要之间新增一行列表及四个动作；编辑器用“已保存路线 + 载入”替代按名称盲读，返回/保存位置保留。紧凑态常驻停止/急停可见，地图不被裁断。
- 色彩：深蓝、薄荷主操作、灰色禁用等原有 tokens 保留。失效通过文字、状态项和隐藏过期图共同表达，不只依赖颜色。
- 素材：原高清地图及同一画布复用，没有替换素材或改变平台坐标；紧凑视图按整图等比缩放，箭头及标签保持屏幕可读大小。
- 文案：列表区分待校验/已选/失效；载入失败、名称冲突、来源缺失均明确提示；删除说明保留副本，未声称有撤销按钮；真实巡逻仍显示未接入。

Implementation checklist：完整 139 项测试通过，最后的过期源文件生成防护后专项 10 项通过；compileall、diff-check 与原生截图执行无未处理异常。验证重启恢复、重算旧动作、同名拒绝、外部修改/删除冲突、写锁、归档失败回滚、失效隐藏和重新编辑修复。验证范围为离线 Qt；真实显示器 DPI、UAC 和游戏实测仍不在本步范围。

final result: passed


## 2026-10-13 Typography, spacing and default viewport

Product Design audit: see docs/M7_UI_AUDIT.md for the eight-step review and screenshot evidence. Before captures were taken in this run; comparisons 1–8 and focus crops 1–4 live in .runtime/m7/qa/typography/. Full-screen and focused comparisons were inspected.

Findings fixed: oversized 34px editor title; inconsistent action gaps; undersized clear-text hit area; mixed font families/point units on the map. Fonts: actual Segoe UI Latin and Microsoft YaHei UI Chinese glyph runs verified. Typography: 28/24/18px headings, 14–15px body, 16px map captions. Spacing: 8px action gaps, 9px vertical button padding, existing 42/50px primary controls preserved. Colors: original tokens retained. Images: original map assets and coordinates retained. Copy: content and offline/disabled states retained; canvas hint given flexible width.

User-selected default: both windows 1280 × 800 logical pixels. Latest editor evidence: .runtime/m7/qa/render/single.png and generated.png. Old 1586px multi-platform reference is not treated as a same-viewport comparison after this requirement; compact comparisons remain 1080 × 720. Main captures cover all seven pages at 1000/1280/1600 widths. Small viewports use existing scroll regions.

Verification: 139 tests passed; after final padding/default-viewport/hint refinement, 9 app/handoff tests passed and native captures rerun. No actual high-DPI display, screen-reader or online-game validation claimed.

final result: passed


## 2026-10-13 User-provided typography specification

Source: docs/m7-design/typography-spec.png, supplied by the user. This replaces the earlier 28/24/18px heading recommendation. Both default windows remain 1280 × 800 logical pixels. Full specification and eight-step inspection: docs/specs/M7_TYPOGRAPHY.md.

Fonts: actual Segoe UI Latin and Microsoft YaHei UI Chinese glyph runs verified. Actual Qt sizes/weights: page 20/600, region 18/600, module 16/600, body 14/400, navigation and buttons 14/500, inputs 14/400, helpers 12/400, badges 12/500. Native table/list body uses 14px. The editor no longer overrides body size. Map captions use 14px screen-size text. QLabel fixed line spacing is implemented through Qt rich text, with escaped source text and original text getters; body 21px, headings 26–28px, helper/status 18px.

Spacing/layout: action gaps and click areas preserved; full and focused same-viewport comparisons inspected in .runtime/m7/qa/type-spec/: overview-comparison, single-comparison, overview-focus, single-focus. Other six pages inspected in remaining-pages with original captures retained. 1280 × 800 is primary; 1000 × 680 main and 1080 × 720 editor are compatibility checks.

Colors: existing theme tokens retained. Images: original map assets retained, scaled proportionally. Copy: offline states, names, coordinates and route directions retained. Native captures cover single/multi/actions and save-return handoff. No visual P0/P1/P2 issue found within this typography scope.

Verification: 141 tests passed in 76.69s; includes literal markup safety, dynamic updates, newline preservation and fixed-line-height coverage. Native screenshot scripts, compileall and diff-check passed. Real display DPI, screen-reader and online control remain outside this offline check.

final result: passed


## 2026-10-13 Offline route demonstration functional increment

User deferred further beautification; this increment retains existing typography, colors, icon assets, action spacing and default 1280 × 800 dimensions. Added shared playback controls and a screen-size position/direction data marker. Main and editor show the same plan time, action number, source/target and direction. Map shrinks vertically to make room for two playback rows; it remains proportional, zoomable and pannable. At 1000 × 680 the main map is small, while controls remain reachable; 1280 × 800 remains the primary design viewport. This is a functional acceptance, not a new visual style approval.

Captured and inspected .runtime/m7/qa/demo/: editor-single-playing, editor-multi-compact, host-multi-playing, host-multi-compact, host-transition, host-single-complete and host-invalid. Native QA covers empty/playing/paused/complete/invalid single and multi plans at primary and compact sizes. Typography tokens follow the provided spec; spacing is 8px between actions; colors and original map assets retained; copy consistently distinguishes offline animation and schematic movement from real patrol.

Functional verification: full 151 tests passed, then 15 demo/handoff tests passed after final list-selection sync; compileall and diff-check passed. Marker is reused within an action, recreated after canvas redraw; invalidation removes marker and disables controls. Backend and saved files remain unchanged by playback. Source polling, hide/close and stop/reset lifecycle covered. No game-input or real trajectory validation claimed.

final result: passed (offline demonstration scope)


## 2026-10-14 Approved five-page native workspace

Scope: implement the approved screen structure in PySide6 before the real host is connected. Sources: `docs/m7-design/approved-2026-10-14/`, with written overrides in `docs/specs/M7_UI_APPROVED.md` (five navigation items, MAPLETOOL branding, overview-only controls). This is a native adaptation using existing typography/icons, not a pixel-identical reproduction of the generated mockups.

Evidence: `.runtime/m7/workspace-qa/` contains six source/implementation comparison sheets, full captures at 1440×1024 and compact captures at 1180×780. Inspected combined reference and native captures, plus full compact captures. Overview compared disconnected; map compared at 103010000 with P39/P50/P38 and generated route; settings compared same role/skill and enabled options; tools compared landing and selected-record states. Diagnostics and record screenshots use explicitly injected QA events, never startup data. Performance values remain missing until measured by the future host.

Inspection covered navigation and hierarchy, fonts, spacing, colors, image proportions, copy/data semantics, control interaction, and compact layout. Reused Segoe UI/Microsoft YaHei, Tabler icons and original map renderer. Kept readable native body sizing; source mock numeric samples are not runtime evidence. Removed /M7 and separate M6/perception entries according to the written requirements.

Fixed during inspection: header badge/status wrapping; unstyled delay spinner; ambiguous checkbox state; misplaced embedded editor header spacer; compressed map inspector controls; elided record trigger timestamps. Compact map inspector, configuration, record details and tables now scroll instead of losing controls/content. Tool tile supports mouse, keyboard and its explicit open action. Empty data, connection unavailable and draft-only save are stated visibly.

P3 follow-up: generated reference uses pill switches and more decorative separators; native implementation retains standard accessible checkboxes and existing editor tabs. Real-frame connection, production configuration, timing aggregation and persistent records are tracked implementation work, not claimed complete in this visual check. No game-control, real display DPI or screen-reader acceptance claimed.

Validation: complete regression 1229 passed (198.48 s); after final scroll/table refinements, 16 relevant workspace/editor/app tests passed. Compileall and diff-check passed.

final result: failed (five-page fidelity; prior pass revoked by audit)
