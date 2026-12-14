"""Local overrides only. Saving never mutates the running configuration."""
import copy
import hashlib
import os
from pathlib import Path
import tempfile
import yaml
from PySide6.QtCore import QLockFile
from src.common.profiles import character_name, atomic_write
from src.ui.character_profiles import CharacterProfiles

FIELD_PATHS = {
    'motion_video': ('diagnostics', 'motion_video', 'enabled'),
    'character': ('character', 'name'), 'job': ('character', 'job'),
    'skill': ('combat', 'skill'), 'attack': ('input', 'keys', 'attack'),
    'jump': ('input', 'keys', 'jump'), 'speed': ('physics', 'speed_percent'),
    'power': ('physics', 'jump_percent'), 'enabled': ('anticheat', 'enabled'),
    'solve': ('anticheat', 'auto_solve'), 'resume': ('anticheat', 'auto_resume'),
    'delay': ('anticheat', 'resume_delay_s'),
    'record_video': ('anticheat', 'record_video'), 'alert_sound': ('anticheat', 'alert_sound_enabled'),
    'sound_path': ('anticheat', 'alert_sound_path'),
    'sound_device': ('anticheat', 'alert_sound_device'),
}


class LiveConfigStore:
    def __init__(self, root, *, startup=None):
        self.root = Path(root)
        self.path = self.root / 'config/local.yaml'
        self.revision = self.digest(self.read())
        revisions = (startup or {}).get('_source_revisions', {})
        self.revision = revisions.get('local', self.revision)
        self.profiles = CharacterProfiles(self.root)
        self.profile_revisions = {}
        for name in self.profiles.list():
            self.observe_profile(name)
        name = (startup or {}).get('character', {}).get('name')
        if name and 'profile' in revisions:
            self.profile_revisions[name] = revisions['profile']

    def observe_profile(self, name):
        path = self.profiles.path(name)
        self.profile_revisions[name] = self.digest(path.read_bytes() if path.exists() else b'')
        return self.profiles.read(name)

    def read(self):
        return self.path.read_bytes() if self.path.exists() else b''

    @staticmethod
    def digest(raw):
        return hashlib.sha256(raw).hexdigest()

    def save_machine(self, values):
        """只改 local.yaml 里跟随这台电脑的项（性能档位、显卡选择）：{('performance','tier'): 3, …}。
        不碰角色配置，也不要求角色模板就绪；与 save 共用同一把锁和同一个版本号。"""
        lock = QLockFile(str(self.path) + '.lock')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not lock.tryLock(0):
            raise ValueError('配置正被另一个程序保存，请稍后重试')
        try:
            original = self.read()
            if self.digest(original) != self.revision:
                raise ValueError('正式配置已被外部修改，请重启后重新编辑')
            data = yaml.safe_load(original.decode('utf-8')) or {}
            if not isinstance(data, dict):
                raise ValueError('local.yaml 顶层必须是对象')
            for path, value in values.items():
                node = data
                for part in path[:-1]:
                    if part not in node:
                        node[part] = {}
                    if not isinstance(node[part], dict):
                        raise ValueError('配置分组类型错误：' + part)
                    node = node[part]
                node[path[-1]] = copy.deepcopy(value)
            payload = yaml.safe_dump(data, allow_unicode=True, sort_keys=False).encode('utf-8')
            if original:
                self.path.with_suffix('.yaml.bak').write_bytes(original)
            atomic_write(self.path, payload)
            self.revision = self.digest(payload)
        finally:
            lock.unlock()

    def save(self, values, previous):
        name = character_name(values['character'])
        directory = self.profiles.template_dir(name)
        if not (directory / 'nametag.png').is_file():
            raise ValueError('该角色缺少名牌截图，请先截取角色模板')
        import json
        import cv2
        import numpy as np
        from src.player.templates import nametag_problem
        plate = cv2.imdecode(np.frombuffer((directory / 'nametag.png').read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        meta_path = directory / 'meta.json'
        try:
            box = json.loads(meta_path.read_text(encoding='utf-8')).get('name_text_box') if meta_path.is_file() else None
        except (OSError, ValueError, AttributeError):
            box = None
        problem = nametag_problem(plate, tuple(box) if isinstance(box, list) else None) if plate is not None else '名牌截图无法读取'
        if problem:
            raise ValueError('人物识别模板不可用：' + problem + '，请重新截取角色模板')
        from src.player.tracking.tracker import SelfTracker
        tracker = SelfTracker(directory, {}, 1., [])
        try:
            if not tracker.ready:
                raise ValueError('人物识别模板不可用：' + '；'.join(tracker.missing))
        finally:
            tracker.close()
        profile_path = self.profiles.path(name)
        original_profile = profile_path.read_bytes() if profile_path.exists() else b''
        if name not in self.profile_revisions:
            self.profile_revisions[name] = self.digest(original_profile)
        lock = QLockFile(str(self.path) + '.lock')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not lock.tryLock(0):
            raise ValueError('配置正被另一个程序保存，请稍后重试')
        temporary = None
        try:
            original = self.read()
            if self.digest(original) != self.revision:
                raise ValueError('正式配置已被外部修改，请重启后重新编辑')
            data = yaml.safe_load(original.decode('utf-8')) or {}
            if not isinstance(data, dict):
                raise ValueError('local.yaml 顶层必须是对象')
            if self.digest(original_profile) != self.profile_revisions[name]:
                raise ValueError('角色配置已被外部修改，请重新选择角色')
            profile = self.profiles.read(name)
            # Clean legacy single-PC field if present in an older character yaml
            if isinstance(profile.get('combat'), dict):
                profile['combat'].pop('focus_auto_return', None)
            for key, path in FIELD_PATHS.items():
                if key not in values and key in ('record_video', 'alert_sound', 'sound_path', 'sound_device', 'motion_video'):
                    continue
                node = profile
                for part in path[:-1]:
                    if part not in node:
                        node[part] = {}
                    if not isinstance(node[part], dict):
                        raise ValueError('配置分组类型错误：' + part)
                    node = node[part]
                node[path[-1]] = copy.deepcopy(values[key])
            if 'teleport' in values:
                keys = profile.setdefault('input', {}).setdefault('keys', {})
                if not isinstance(keys, dict):
                    raise ValueError('配置分组类型错误：keys')
                if values['teleport']:
                    keys['teleport'] = values['teleport']
                else:
                    keys.pop('teleport', None)
                motion = profile.setdefault('motion', {})
                if not isinstance(motion, dict):
                    raise ValueError('配置分组类型错误：motion')
                motion['teleport'] = 1 if values.get('teleport_enabled') and values['teleport'] else 0
            from src.ui.skill_catalog import SkillCatalog
            from src.common.skills import wz_runtime_skill
            skill = SkillCatalog(self.root).skill(values['skill'])
            if skill:
                if skill['job'] != values['job']:
                    raise ValueError('职业技能来源不匹配')
                profile.setdefault('skills', {})[values['skill']] = wz_runtime_skill(skill)
            elif values['skill'] != 'thunderbolt':
                raise ValueError('职业技能来源不匹配')
            if not isinstance(data.get('character', {}), dict):
                raise ValueError('character 必须是对象')
            data.setdefault('character', {})['name'] = name
            payload = yaml.safe_dump(data, allow_unicode=True, sort_keys=False).encode('utf-8')
            profile_payload = yaml.safe_dump(profile, allow_unicode=True, sort_keys=False).encode('utf-8')
            if original:
                self.path.with_suffix('.yaml.bak').write_bytes(original)
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as f:
                temporary = Path(f.name)
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            if self.digest(self.read()) != self.revision:
                raise ValueError('保存期间配置被外部修改')
            if self.digest(profile_path.read_bytes() if profile_path.exists() else b'') != self.profile_revisions[name]:
                raise ValueError('保存期间角色配置被外部修改')
            if original_profile:
                profile_path.with_suffix('.yaml.bak').write_bytes(original_profile)
            atomic_write(profile_path, profile_payload)
            try:
                os.replace(temporary, self.path)
            except Exception:
                if original_profile:
                    atomic_write(profile_path, original_profile)
                else:
                    profile_path.unlink(missing_ok=True)
                raise
            self.revision = self.digest(payload)
            self.profile_revisions[name] = self.digest(profile_payload)
        finally:
            if temporary and temporary.exists():
                temporary.unlink()
            lock.unlock()
