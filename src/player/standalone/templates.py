"""Build a private, disposable template set; never rewrite the user's captures."""
import json
import math
from pathlib import Path
import tempfile

import cv2
import numpy as np

from .vendor.player_localizer import PlayerLocalizer
from .vendor.player_name_identity import NameplateIdentity
from .vendor.template_resolution import record_sources


def nametag_problem(plate, text_box=None):
    """Capture-time nameplate check (reference lab: glyphs must extract on save)."""
    h, w = plate.shape[:2]
    if w < 48 or h < 8:
        return f'名牌框 {w}×{h}px 太小：至少 48×8px，左右多框一些名牌底色'
    if h > 55 or w < h*2:
        return '名牌框太高：只框名牌那一条，不要带上勋章/称号、公会或人物身体'
    try:
        identity = NameplateIdentity(plate, text_box)
    except ValueError as exc:
        return str(exc)
    if identity.gray is None:
        return ('提取不到名字字形：确认名字清晰、没有被遮挡，'
                + ('名字文字框只框住名字文字' if text_box else '名牌框只含名字这一条'))
    return None


def feature_problem(patch, mask):
    """Capture-time hat check (reference lab): enough masked pixels and texture."""
    if int(np.count_nonzero(mask)) < 80:
        return '帽子圈选太小：至少需要 80 个有效像素'
    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    if float(cv2.meanStdDev(gray, mask=(mask > 0).astype(np.uint8))[1][0, 0]) < 4:
        return '圈选的部位没有足够纹理：不要只圈一块纯色，请圈清晰、稳定、较独特的帽子或人物特征'
    return None


class TemplateBridge:
    def __init__(self, directory):
        self.temporary = tempfile.TemporaryDirectory(prefix='mapletool-standalone-')
        self.path = Path(self.temporary.name)
        self.source = Path(directory)
        try:
            self._convert()
        except Exception:
            self.close()
            raise

    def _read(self, name, flags=cv2.IMREAD_COLOR):
        path = self.source/name
        if not path.is_file():
            return None
        data = path.read_bytes()
        if not data:
            return None
        try:
            return cv2.imdecode(np.frombuffer(data, np.uint8), flags)
        except cv2.error as exc:
            raise ValueError(f'角色模板 {name} 无法解码，请重新截取') from exc

    def _write(self, name, image):
        ok, encoded = cv2.imencode('.png', image)
        if not ok:
            raise ValueError('人物模板转换失败')
        (self.path/name).write_bytes(encoded.tobytes())

    def _convert(self):
        metadata = self.source/'meta.json'
        if not metadata.is_file():
            raise ValueError('缺少角色标定 meta.json，请截取角色模板')
        self.meta = json.loads(metadata.read_text(encoding='utf-8'))
        if not isinstance(self.meta, dict):
            raise ValueError('角色标定格式无效，请重新截取角色模板')
        name = self._read('nametag.png')
        if name is None:
            raise ValueError('缺少名牌截图，请截取角色模板')
        feet = self.meta.get('feet_offset')
        if (not isinstance(feet, list) or len(feet) != 2
                or any(isinstance(v, bool) or not isinstance(v, (float, int)) or not math.isfinite(v) for v in feet)):
            raise ValueError('缺少有效脚底标定，请重新截取角色模板')
        self.name_to_feet = (float(feet[0]), name.shape[0]/2+float(feet[1]))
        self.nametag_shape = name.shape[:2]
        text = self.meta.get('name_text_box')
        if text is not None:
            if (not isinstance(text, list) or len(text) != 4
                    or any(isinstance(v, bool) or not isinstance(v, int) for v in text)
                    or min(text[:2]) < 0 or min(text[2:]) < 4
                    or text[0]+text[2] > name.shape[1] or text[1]+text[3] > name.shape[0]):
                raise ValueError('名字文字框无效，请重新截取角色模板')
            text = tuple(text)
        self.name_text_box = text
        self._write('player_nametag.png', name)
        body = self._read('body.png')
        feature = self._read('feature.png')
        mask = self._read('feature_mask.png', cv2.IMREAD_GRAYSCALE)
        spec = self.meta.get('feature')
        if body is not None and feature is not None and mask is not None and spec:
            if not isinstance(spec, dict) or mask.shape != feature.shape[:2] or spec.get('facing') not in ('left', 'right'):
                raise ValueError('外观特征标定不完整，请重新截取角色模板')
            name_in_body = self.meta.get('body_offset')
            if (not isinstance(name_in_body, list) or len(name_in_body) != 2
                    or any(isinstance(v, bool) or not isinstance(v, (float, int)) or not math.isfinite(v) for v in name_in_body)):
                raise ValueError('缺少全身与名牌的标定关系')
            px, py = name_in_body[0]+feet[0], name_in_body[1]+feet[1]
            box = spec.get('box')
            if (not isinstance(box, list) or len(box) != 4
                    or any(isinstance(v, bool) or not isinstance(v, int) for v in box)):
                raise ValueError('外观特征框无效，请重新截取角色模板')
            fx, fy, fw, fh = box
            if not (0 < round(py) <= body.shape[0] and 0 < px < body.shape[1]
                    and min(fx, fy) >= 0 and min(fw, fh) > 0
                    and fx+fw <= body.shape[1] and fy+fh <= py
                    and feature.shape[:2] == (fh, fw)):
                raise ValueError('全身或帽子框与脚底不一致，请重新标定')
            # Native body references use bottom-centre feet; crop symmetrically.
            radius = min(px, body.shape[1]-px)
            x0, x1 = round(px-radius), round(px+radius)
            if x1 <= x0:
                raise ValueError('脚底标定超出全身模板，请重新标定')
            self._write('player_body.png', body[:round(py), x0:x1])
            right, left = (feature, cv2.flip(feature, 1)) if spec['facing'] == 'right' else (cv2.flip(feature, 1), feature)
            mr, ml = (mask, cv2.flip(mask, 1)) if spec['facing'] == 'right' else (cv2.flip(mask, 1), mask)
            for title, image in (('right', right), ('left', left)):
                self._write('player_feature_'+title+'.png', image)
            for title, image in (('right', mr), ('left', ml)):
                self._write('player_feature_mask_'+title+'.png', image)
            profile = dict(char_w=x1-x0, char_h=round(py), feature_w=fw, feature_h=fh,
                           offset_from_feet_y=py-fy-fh,
                           offset_from_center_x=(fx+fw/2-px)*(1 if spec['facing'] == 'right' else -1))
            (self.path/'player_profile.json').write_text(json.dumps(profile), encoding='utf-8')
        # Record original resolution so resizing never accumulates between frames.
        record_sources(self.path, [p.name for p in self.path.glob('*.png')], self.meta.get('client_size'), rule='height')

    def close(self):
        self.temporary.cleanup()


class CalibratedLocalizer(PlayerLocalizer):
    def __init__(self, bridge, **kwargs):
        self.bridge = bridge
        super().__init__(bridge.path, **kwargs)

    def _load_player_templates(self):
        super()._load_player_templates()
        scale = self._template_sources.scale('player_nametag.png', getattr(self, '_template_frame_shape', None))
        dx, dy = self.bridge.name_to_feet
        # The package assumes feet at nameplate top-centre. Honour the existing
        # UI's explicit feet calibration in every name-part vote and glyph scan.
        self.player_parts = [(name, bgr, gray, ox-dx*scale, oy+dy*scale)
                             for name, bgr, gray, ox, oy in self.player_parts]
        box = self.bridge.name_text_box
        if box is not None:
            # Glyph identity only from the user-marked text, never plate decoration.
            plate = self._template_sources.read('player_nametag.png', getattr(self, '_template_frame_shape', None))
            if plate is not None:
                (h0, w0), (h, w) = self.bridge.nametag_shape, plate.shape[:2]
                sx, sy = w/w0, h/h0
                self.nameplate_identity = NameplateIdentity(
                    plate, (box[0]*sx, box[1]*sy, box[2]*sx, box[3]*sy))
