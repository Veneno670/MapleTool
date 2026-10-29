"""独立入口，不导入生产核心或自动连接任何游戏。"""
import argparse
import sys
from pathlib import Path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="M7 独立控制台 · 仅模拟预览")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true", help="使用模拟数据")
    mode.add_argument("--replay", type=Path, help="只读回放M7离线session.json")
    mode.add_argument("--replay-latest", action="store_true", help="回放最近一次离线验收生成的会话")
    mode.add_argument("--validate-case", type=Path, help="校验离线包后退出，不打开界面")
    mode.add_argument("--resources", type=Path, help="用离线地图/技能资源包建立独立演示配置")
    mode.add_argument("--patrol-editor", action="store_true", help="离线高清巡逻路线编辑器")
    parser.add_argument("--map", type=Path, help="高清编辑器只读加载的 map.json")
    args = parser.parse_args(argv)
    backend = None
    resources = None
    try:
        if args.replay_latest:
            import json
            output = Path(__file__).resolve().parents[2] / ".runtime/m7"
            report = json.loads((output / "offline-report.json").read_text(encoding="utf-8"))
            args.replay = Path(report["case"]).resolve()
            if not args.replay.is_relative_to(output.resolve()):
                raise ValueError("最近验收包超出M7目录，请重新运行离线验收")
        if args.validate_case:
            from src.ui.offline import load_case
            data = load_case(args.validate_case)
            print(f"OK: version={data['version']} snapshots={len(data['records'])}")
            return 0
        if args.replay:
            from src.ui.replay import ReplayBackend
            backend = ReplayBackend(args.replay)
        if args.resources:
            from src.ui.resources import load_resources
            resources = load_resources(args.resources)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    from src.ui.launcher import admin, launch
    if not admin():
        return launch(list(argv) if argv is not None else sys.argv[1:])
    from PySide6.QtWidgets import QApplication
    from src.ui.icons import load_fonts
    from src.ui.paths import PreviewPaths
    from src.ui.window import M7Window
    app = QApplication.instance() or QApplication(sys.argv[:1])
    load_fonts()
    paths = PreviewPaths(Path(__file__).resolve().parents[2] / ".runtime" / "m7")
    if resources:
        import hashlib
        import json
        identity = hashlib.sha256(json.dumps(resources, sort_keys=True).encode()).hexdigest()[:16]
        paths = PreviewPaths(paths.checked(paths.root / "profiles" / identity))
    elif args.replay:
        paths = PreviewPaths(paths.checked(paths.root / "replay"))
    # 正式路线写入控制台读取的目录；--demo/--replay 等纯预览模式仍写 M7 目录。
    data_root = None if (args.demo or args.replay or args.replay_latest) else Path(__file__).resolve().parents[2] / "data" / "maps"
    if args.patrol_editor:
        from src.ui.render_editor import RenderEditor
        window = RenderEditor(paths, args.map, data_root=data_root)
    elif not (args.demo or args.replay or args.resources):
        from src.ui.workspace import WorkspaceWindow
        window = WorkspaceWindow(paths, map_path=args.map, data_root=data_root)
    else:
        window = M7Window(backend, paths, resources, render_map=args.map, data_root=data_root)
    window.show()
    try:
        return app.exec()
    finally:
        window.close()


if __name__ == "__main__":
    raise SystemExit(main())
