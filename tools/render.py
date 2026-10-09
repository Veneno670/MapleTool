"""Explicit offline reference Render entry; no game capture or keyboard input."""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke", action="store_true", help="打开 UI 后 500 ms 自动关闭，不启动任务")
    parser.add_argument("--preview", help="可选原生 PNG 初始预览")
    parser.add_argument("--preview-report", help="加载已有的完整原生 Render 报告")
    args = parser.parse_args(argv)
    from tools.render_tool.render_app import RenderApp
    from tools.render_tool.session import RenderSession
    session = RenderSession(ROOT)
    if args.preview_report:
        session.load_preview(args.preview_report)
    app = RenderApp(session, preview_path=args.preview)
    if args.smoke:
        app.root.after(500, app.close)
    try:
        app.run()
    finally:
        session.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
