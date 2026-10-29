"""命令行入口：实现已移到 src.mapimport.importer。

python scripts/import_map.py 103010000 [--source <Bundle目录>] [--no-render]
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.mapimport.importer import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
