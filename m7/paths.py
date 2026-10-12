"""所有预览输出集中在独立根目录。"""
from pathlib import Path


class PreviewPaths:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def checked(self, path: Path) -> Path:
        path = Path(path)
        resolved = (path if path.is_absolute() else self.root / path).resolve()
        if not resolved.is_relative_to(self.root):
            raise ValueError("输出路径超出 M7 目录")
        return resolved

    @property
    def config_dir(self):
        return self.checked(Path("config"))

    @property
    def shots_dir(self):
        return self.checked(Path("shots"))

    @property
    def recordings_dir(self):
        return self.checked(Path("recordings"))

    @property
    def logs_dir(self):
        return self.checked(Path("logs"))

