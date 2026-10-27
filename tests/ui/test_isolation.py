import subprocess
import sys
import os
from pathlib import Path

import pytest


def test_paths_reject_escape(tmp_path):
    from src.ui.paths import PreviewPaths
    paths = PreviewPaths(tmp_path / "preview")
    for path in (Path("../outside"), tmp_path / "outside"):
        with pytest.raises(ValueError):
            paths.checked(path)
    assert paths.config_dir == tmp_path / "preview" / "config"


def test_link_escape_is_rejected(tmp_path):
    from src.ui.paths import PreviewPaths
    root, outside = tmp_path / "preview", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    try:
        (root / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        subprocess.run(["powershell", "-NoProfile", "-Command",
            "New-Item -ItemType Junction -Path $env:M7_TEST_LINK -Target $env:M7_TEST_TARGET | Out-Null"],
            env=dict(os.environ, M7_TEST_LINK=str(root / "link"), M7_TEST_TARGET=str(outside)),
            check=True, capture_output=True)
    try:
        with pytest.raises(ValueError):
            PreviewPaths(root).checked(root / "link" / "secret")
    finally:
        # Remove only the link, never recursively traverse its target.
        if os.name == "nt":
            os.rmdir(root / "link")
        else:
            (root / "link").unlink()


def test_entry_rejects_live():
    result = subprocess.run([sys.executable, "-m", "src.ui.app", "--live"],
                            capture_output=True, text=True)
    assert result.returncode == 2
    assert "--live" in result.stderr


def test_import_does_not_load_production():
    result = subprocess.run([sys.executable, "-c",
        "import src.ui.app, sys; assert not any(n.startswith('src.') and n != 'src.ui' and not n.startswith('src.ui.') for n in sys.modules)"],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
