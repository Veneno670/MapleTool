"""独立配置持久化；仅白名单字段可改，外部修改冲突时不覆盖。"""
import copy
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import tempfile
import yaml


class ConfigValidationError(ValueError):
    pass


class ConfigConflictError(ValueError):
    pass


@dataclass(frozen=True)
class ConfigSnapshot:
    values: dict
    revision: str


MAPS = {"demo-map": "林间工地 · 演示地图", "demo-tower": "阶梯高塔 · 演示地图"}
SKILLS = {"thunderbolt": "雷电术", "arrow": "方向技能"}
LOGICAL_KEYS = ("left", "right", "up", "down", "jump", "attack")
KEYS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789") | {
    "LEFT", "RIGHT", "UP", "DOWN", "ALT", "CTRL", "SHIFT", "SPACE",
    *("F" + str(i) for i in range(1, 13))}
ALLOWED = {"bot.map_id", "combat.skill", "sweep.tower_trigger", "sweep.tower_every_laps",
           *("input.keys." + k for k in LOGICAL_KEYS)}


def defaults():
    return yaml.safe_load(Path(__file__).with_name("demo_config.yaml").read_text(encoding="utf-8"))


def revision(raw):
    return hashlib.sha256(raw).hexdigest()


def _merge(base, changes, prefix=""):
    if not isinstance(changes, dict):
        raise ConfigValidationError("修改项必须是对象")
    result = copy.deepcopy(base)
    for key, value in changes.items():
        path = prefix + str(key)
        if isinstance(value, dict):
            if not any(k.startswith(path + ".") for k in ALLOWED):
                raise ConfigValidationError("字段只读：" + path)
            result[key] = _merge(result.get(key, {}), value, path + ".")
        else:
            if path not in ALLOWED:
                raise ConfigValidationError("字段只读：" + path)
            result[key] = value
    return result


def validate(values, maps=None):
    try:
        if values["bot"]["map_id"] not in (MAPS if maps is None else maps):
            raise ConfigValidationError("地图不在演示资源清单内")
        skill = values["combat"]["skill"]
        if skill not in values["skills"]:
            raise ConfigValidationError("技能不存在")
        keys = values["input"]["keys"]
        selected = [keys[k] for k in LOGICAL_KEYS]
        if any(not isinstance(k, str) or k not in KEYS for k in selected):
            raise ConfigValidationError("按键不在支持清单内")
        if len(set(selected)) != len(selected):
            raise ConfigValidationError("模拟按键不可重复")
        if values["skills"][skill]["key"] not in keys:
            raise ConfigValidationError("技能引用的逻辑按键不存在")
        if values["skills"][skill].get("title") is not None and not isinstance(values["skills"][skill]["title"], str):
            raise ConfigValidationError("技能显示名称须为文本")
        if values["sweep"]["tower_trigger"] not in ("laps", "adaptive"):
            raise ConfigValidationError("补环方式无效")
        frequency = values["sweep"]["tower_every_laps"]
        if type(frequency) is not int or not 0 <= frequency <= 100:
            raise ConfigValidationError("补环圈数必须为0–100的整数")
    except (KeyError, TypeError) as exc:
        raise ConfigValidationError("配置缺少必要字段或类型错误") from exc


class PreviewConfigStore:
    def __init__(self, paths, resources=None, read_only_config=None):
        self.paths = paths
        self.resources = resources
        self.read_only_config = copy.deepcopy(read_only_config)
        self.map_titles = {k: v["title"] for k, v in resources["maps"].items()} if resources else MAPS
        self.skill_titles = {k: v["title"] for k, v in resources["skills"].items()} if resources else SKILLS

    def make_defaults(self):
        values = defaults()
        if self.resources:
            values["bot"]["map_id"] = next(iter(self.resources["maps"]))
            values["skills"] = copy.deepcopy(self.resources["skills"])
            values["combat"]["skill"] = next(iter(values["skills"]))
        return values

    @property
    def path(self):
        return self.paths.checked(self.paths.config_dir / "local.yaml")

    def load(self):
        if self.read_only_config is not None:
            return ConfigSnapshot(copy.deepcopy(self.read_only_config), "read-only-replay")
        path = self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            raw = yaml.safe_dump(self.make_defaults(), allow_unicode=True, sort_keys=False).encode("utf-8")
            try:
                with path.open("xb") as stream:
                    stream.write(raw)
            except FileExistsError:
                pass
        raw = path.read_bytes()
        if len(raw) > 1024 * 1024:
            raise ConfigValidationError("演示配置超过1MiB")
        try:
            values = yaml.safe_load(raw)
        except yaml.YAMLError as exc:
            raise ConfigValidationError("YAML格式错误，原文件已保留") from exc
        if not isinstance(values, dict):
            raise ConfigValidationError("配置顶层必须是对象")
        validate(values, self.map_titles)
        return ConfigSnapshot(copy.deepcopy(values), revision(raw))

    def save(self, changes, expected_revision):
        if self.read_only_config is not None:
            raise ConfigValidationError("回放配置只读")
        path = self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = self.paths.checked(path.with_suffix(".write-lock"))
        try:
            lock.mkdir()
        except FileExistsError as exc:
            raise ConfigConflictError("其他 M7 实例正在保存；异常退出残留须确认后清理") from exc
        try:
            return self._save_locked(changes, expected_revision)
        finally:
            lock.rmdir()

    def _save_locked(self, changes, expected_revision):
        snapshot = self.load()
        if snapshot.revision != expected_revision:
            raise ConfigConflictError("文件已被其他操作修改，请重新加载后再保存")
        values = _merge(snapshot.values, changes)
        validate(values, self.map_titles)
        payload = yaml.safe_dump(values, allow_unicode=True, sort_keys=False).encode("utf-8")
        path = self.path
        original = path.read_bytes()
        if revision(original) != expected_revision:
            raise ConfigConflictError("保存前检测到外部修改")
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as stream:
                temp = Path(stream.name)
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            backup = self.paths.checked(path.with_suffix(".yaml.bak"))
            backup.write_bytes(original)
            # 非协作进程仍存在检查到replace之间的竞争窗口，UI与说明明确这个限制。
            if revision(self.path.read_bytes()) != expected_revision:
                raise ConfigConflictError("写入期间检测到外部修改")
            os.replace(temp, self.path)
            temp = None
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
        return ConfigSnapshot(copy.deepcopy(values), revision(payload))
