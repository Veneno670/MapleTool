# Bundle 解析与高清地图重构工具

此目录整合用户提供的 `maple-bundle-parser` 2.1.0。它属于离线工具链，不在启动时读取游戏、不连接输入，也不修改 Bundle 源文件。

从项目根目录运行：

```powershell
python -m tools.bundle_parser.maple_bundle inspect --source '<Bundle目录>' --output '<独立输出目录>'
python -m tools.bundle_parser.maple_bundle extract --source '<Bundle目录>' --output '<独立输出目录>'
python -m tools.bundle_parser.render_map --source '<Bundle目录>' --output '<独立地图目录>' --map-id 107000200 --scale 1
python -m tools.bundle_parser.render_map --source '<Bundle目录>' --output '<独立地图目录>' --map-id 104040000 --maprender --scale 1
python tools/render.py
```

验证器位于 `verification/`。输出目录必须位于 Bundle 源目录之外；每次运行都会创建新的时间戳目录，不覆盖旧结果。当前工具直接使用 Bundle 提取数据，独立运行；旧小地图、导航与 A* 功能代码已移除。

`extract` 默认解析 `json_*.bundle`，其中 Canvas 节点只保存为 `{"$type": "canvas"}` 元数据。实际像素位于 `spritesheet_*.bundle`。`render_map` 会联查 WZSS 图集和纹理页，并额外输出 `<map-id>.minimap.png`；来源、Canvas 尺寸和世界范围写入 `render-report.json` 的 `minimap` 字段。

`--maprender` 默认组合原生背景/地砖/物件及黄色原始Foothold和梯绳。怪物本体、名字牌、世界X/Y、编号、小地图插图均为显式可选项。例图对应当前客户端地图 **104040000／射手训练场Ⅰ**；名字和等级读取当前客户端String/实体info，不抄录其他版本截图。怪物脚点只使用原始 `life.cy`，且必须与其登记 `life.fh` 在 `life.x` 的表面吻合；原始生成Y、实体ID、方向、精灵origin与资源路径仍保存在报告中。

`--show-life` 显示静态怪物/NPC本体；`--show-names` 同时启用本体和等级／名称名字牌；`--show-coordinates` 显示平台／梯绳世界X/Y；`--show-minimap` 显示Canvas插图。名字牌采用16px白字深色底，相邻文字确定性错开并用引线指向原始位置。`--monster-details` 同时启用本体、名字牌和原始实体ID、世界X/Y；`--hide-coordinates` 保留为旧命令的显式关闭开关，与 `--show-coordinates` 互斥。X/Y使用源世界坐标，负值保留，不使用图片左上角偏移后的像素值。

双击`tools/启动地图Render.cmd`，或运行 `python tools/render.py` 打开 Tkinter 渲染工具。选择源Bundle目录、地图和独立输出目录，勾选需要的可选内容，再生成图。预览支持适合窗口、100%原生像素、滚轮缩放和拖动；取消或关闭窗口只终止工具自己的离线子进程。完整图位于新的时间戳目录，缩小预览不会替代完整图。

渲染结果保存在本次独立输出目录，Render UI 校验原生 PNG 与报告后直接预览。不再向小地图 UI 发布背景，也不加载游戏定位或路线模块。

隐藏实体默认省略；`--show-hidden-life` 可显式查看，名字仍遵守 `hideName`。`--show-ids` 可显示原线和梯绳ID。黄色叠加包括原始墙线和宽度1的短线，只表示提取的碰撞数据，不证明这些线在正式站立微图中可用，也不生成新A*连接。实体采用独立静态展示层；它的layer排序只影响实体之间，不宣称与客户端场景层完全等价。

同一运行目录输出：

- `<map-id>.png`：组合图；有缺失、无效几何或可见标签无法排布时文件名带 `.partial`，退出码为2，报告保留具体原因。
- `<map-id>.clean.png`：不含实体/标注的原生完整场景。
- `<map-id>.life.png`：原生透明实体本体层。
- `<map-id>.annotations.png`：原生透明名字牌层，保留信息文字、原始实体身份与脚点报告。
- `<map-id>.geometry.png`：原生透明黄色几何层及世界X/Y标注。
- `<map-id>.minimap.png`：原始Canvas，始终保留真实解码尺寸。
- `<map-id>.preview.png`：缩小预览；原尺寸图保留完整像素。
- `<map-id>.layout.json`、`render-report.json`、`sprites/`：布局、来源/哈希/缺失与实体/几何记录、使用的原始精灵。

`--scale 2–4` 仅最近邻放大组合图；世界范围、纯场景和透明层保持原生尺寸。Canvas插图不隐含缩放，小输出如发生裁切会记录 `clipped` 和可见Canvas尺寸。静态背景使用地图中心的固定参考相机并按 rx/ry 视差换算，跟随镜头的宽天空图横向平铺；`--no-backgrounds` 不画背景、底下铺马赛克格（编辑器导入和 import_map 默认使用，因为视差背景在静态图里位置因图而异）；同图层先画物件再画地砖；本工具没有游戏截图、实时怪物位置、输入或路线执行。

验证生成结果：

```powershell
python -m tools.bundle_parser.verification.verify_render '<运行目录>' --source '<Bundle目录>' --check-source-pixels --report '<新验证报告.json>'
```

v5报告记录显式图层选择、未选择内容的可选缺失及派生层哈希；验证器核对原生尺寸、重画原始几何与标注、支撑脚点来源和最终主图叠层，并可从源Bundle重读地图、怪物名称／等级／资源身份及逐像素比对导出精灵。文字重画需要一致的现有系统字体；换字体会明确像素不符。旧v2/v3/v4报告保持可验证。上述核对不等于整张地图与运行客户端逐像素一致。


## 后续安装

本轮按用户要求仅保留工具代码与 `tools/requirements-render.txt`，不新建虚拟环境。当前启动脚本通过 Windows Python Launcher 运行 `py -3 tools/render.py`；重新安装工具依赖使用 `py -3 -m pip install -r tools/requirements-render.txt`，或在后续新环境中安装同一依赖清单。工具依赖 UnityPy、Pillow 及其传递依赖。
