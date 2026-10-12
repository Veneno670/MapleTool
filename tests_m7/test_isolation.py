import subprocess
import sys
from pathlib import Path

import pytest


def test_paths_reject_escape(tmp_path):
    from m7.paths import PreviewPaths
    paths = PreviewPaths(tmp_path / "preview")
    for path in (Path("../outside"), tmp_path / "outside"):
        with pytest.raises(ValueError):
            paths.checked(path)
    assert paths.config_dir == tmp_path / "preview" / "config"


def test_link_escape_is_rejected(tmp_path):
    from m7.paths import PreviewPaths
    root, outside = tmp_path / "preview", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    try:
        (root / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks unavailable")
    with pytest.raises(ValueError):
        PreviewPaths(root).checked(root / "link" / "secret")


def test_entry_rejects_live():
    result = subprocess.run([sys.executable, "-m", "m7.app", "--live"],
                            capture_output=True, text=True)
    assert result.returncode == 2
    assert "--live" in result.stderr


def test_import_does_not_load_production():
    result = subprocess.run([sys.executable, "-c",
        "import m7.app, sys; assert not any(n == 'src' or n.startswith('src.') for n in sys.modules)"],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr

