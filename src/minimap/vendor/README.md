# 小地图识别（参考实现）

来源为用户提供的 `player_localization_standalone_withguide.zip`，`SOURCE.json` 记录压缩包与原文件 SHA256。

- `tracker.py`（`MinimapTracker`）、`minimap_canvas.py`：outlined 黄点与小地图边框识别、当前帧地图原画匹配卷轴偏移。
  由 `src/minimap/standalone.py`（`StandaloneMinimap`）包装成 `MinimapResult`，`src/world/localizer.py` 用它定位。
- `src/minimap/others.py`（`StandaloneOthers`）：红/橙点（他人、队友）检测，只用于排除别人。
- 名字读取（原 `player_name_identity.py`）已移到 `src/player/tracking/nameplate_identity.py`。

`src/minimap/tracker.py` 的 `MinimapTracker` 是另一套实现，只用于地图识别（`MapIdentifier`），不参与定位。

2026-11-18：同一压缩包里的旧人物识别器（`StandaloneSelfTracker`、`PlayerLocalizer`、帽子身份、镜头先验等）已删，
人物识别只剩 `src/player/tracking`。这里原来在 `src/player/standalone/`。
