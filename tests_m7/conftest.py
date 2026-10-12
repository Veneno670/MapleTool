import os
import sys
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from PySide6.QtWidgets import QApplication


@pytest.fixture(scope="session")
def app():
    instance = QApplication.instance() or QApplication([])
    from m7.icons import load_fonts
    load_fonts()
    yield instance


@pytest.fixture
def paths(tmp_path):
    from m7.paths import PreviewPaths
    return PreviewPaths(tmp_path / "preview")
