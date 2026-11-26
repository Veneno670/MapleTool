"""从运行日志标定名牌到脚底的偏移（feet_offset），确认后写回角色模板。

用法（在仓库根目录）：
    .venv\\Scripts\\python.exe -m scripts.diagnostics.calibrate_feet            # 只看报告
    .venv\\Scripts\\python.exe -m scripts.diagnostics.calibrate_feet --apply    # 判定通过的轴写回 meta.json

默认用 config 里当前角色的模板，扫最近 20 次运行日志里用这份模板跑的那些。
数据要求：有 scene.png 的地图；停稳贴地读到名字/勋章行（标 y），爬过绳子或梯子（标 x）。
重截模板后正常跑 10 分钟左右、中间爬一次绳子，就够了。写回后要重启工具才生效。
"""
import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.player.feet_calibration import apply, calibrate, format_report  # noqa: E402


def template_meta(character):
    from src.common.config import load_config
    from src.ui.character_profiles import CharacterProfiles
    name = character or load_config()['character']['name']
    return CharacterProfiles(ROOT).template_dir(name)/'meta.json'


def main(argv=None):
    sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('runs', nargs='*', help='指定运行日志目录；不给就扫 .runtime/run_logs 最近的')
    parser.add_argument('--character', help='角色名，默认取配置里的当前角色')
    parser.add_argument('--meta', help='直接指定模板的 meta.json')
    parser.add_argument('--recent', type=int, default=20, help='不指定运行时扫最近多少次（默认 20）')
    parser.add_argument('--apply', action='store_true', help='把判定通过的轴写回 meta.json（自动备份）')
    parser.add_argument('--axis', choices=('x', 'y'), action='append', help='只写某一轴，可重复')
    args = parser.parse_args(argv)

    meta = Path(args.meta) if args.meta else template_meta(args.character)
    if not meta.is_file():
        print(f'找不到模板：{meta}')
        return 2
    runs = [Path(r) for r in args.runs] or sorted(
        (p for p in (ROOT/'.runtime/run_logs').iterdir() if p.is_dir()), key=lambda p: p.name)[-args.recent:]
    report = calibrate(meta, runs, ROOT/'data/maps')
    print(format_report(report))
    if not args.apply:
        if any(r.ok and r.correction for r in report.axes.values()):
            print('\n确认没问题就加 --apply 写回（会先备份 meta.json），写回后重启工具生效。')
        return 0
    written = apply(report, tuple(args.axis or ('x', 'y')))
    if written is None:
        print('\n没有需要写回的修正。')
    else:
        new, backup = written
        print(f'\n已写回 feet_offset = [{new[0]:+.1f}, {new[1]:+.1f}]，原文件备份在 {backup.name}。重启工具后生效。')
        print('注意：meta.json 变了，勋章行和外貌的学习结果会作废，下次启动读到名字后自动重学。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
