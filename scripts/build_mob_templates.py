"""命令行入口：实现已移到 src.mapimport.mob_templates。

python scripts/build_mob_templates.py --source <Bundle目录> --mob-id <怪物ID> [--map-id <地图ID>]
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.mapimport.mob_templates import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
