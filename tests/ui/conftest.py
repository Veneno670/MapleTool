import os
import sys
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pytest


@pytest.fixture(scope="session")
def app():
    from PySide6.QtWidgets import QApplication
    instance = QApplication.instance() or QApplication([])
    from src.ui.icons import load_fonts
    load_fonts()
    yield instance


@pytest.fixture
def paths(tmp_path):
    from src.ui.paths import PreviewPaths
    return PreviewPaths(tmp_path / "preview")
