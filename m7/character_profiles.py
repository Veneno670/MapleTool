"""Named profiles and immutable captures, shared by UI and startup config loading."""
import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import tempfile
import uuid
import yaml


def character_name(value):
    if not isinstance(value,str) or not 1<=len(value.strip())<=32:
        raise ValueError('角色名称须为1–32个字符')
    value=value.strip()
    reserved={'CON','PRN','AUX','NUL',*(f'COM{i}' for i in range(1,10)),*(f'LPT{i}' for i in range(1,10))}
    if (any(c in value for c in '<>:"/\\|?*') or any(ord(c)<32 for c in value)
            or value.endswith(('.', ' ')) or value.split('.')[0].upper() in reserved):
        raise ValueError('角色名称包含无效文件名字符')
    return value


def merge(base,extra):
    result=copy.deepcopy(base)
    for key,value in extra.items():
        result[key]=merge(result.get(key,{}) if isinstance(result.get(key),dict) else {},value) if isinstance(value,dict) else copy.deepcopy(value)
    return result


def atomic_write(path,payload):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    temporary=None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
            temporary=Path(f.name); f.write(payload); f.flush(); os.fsync(f.fileno())
        os.replace(temporary,path)
    finally:
        if temporary and temporary.exists():temporary.unlink()


class CharacterProfiles:
    def __init__(self,root):
        self.root=Path(root).resolve()
        self.directory=self.root/'config/characters'

    def path(self,name):
        path=(self.directory/(character_name(name)+'.yaml')).resolve()
        if not path.is_relative_to(self.directory.resolve()):raise ValueError('角色配置路径越界')
        return path

    def list(self):
        return sorted(p.stem for p in self.directory.glob('*.yaml') if p.is_file())

    def read(self,name):
        path=self.path(name)
        if not path.exists():return {}
        result=yaml.safe_load(path.read_text(encoding='utf-8')) or {}
        if not isinstance(result,dict):raise ValueError('角色配置必须是对象')
        return result

    def save(self,name,changes):
        from PySide6.QtCore import QLockFile
        name=character_name(name)
        self.directory.parent.mkdir(parents=True,exist_ok=True)
        lock=QLockFile(str(self.root/'config/local.yaml')+'.lock')
        if not lock.tryLock(0):raise ValueError('配置正被保存，请稍后重试')
        try:
            value=merge(self.read(name),changes)
            value.setdefault('character',{})['name']=name
            atomic_write(self.path(name),yaml.safe_dump(value,allow_unicode=True,sort_keys=False).encode('utf-8'))
            return value
        finally:lock.unlock()

    def template_dir(self,name):
        profile=self.read(name)
        relative=profile.get('character',{}).get('template_dir')
        expected=self.root/'data/templates/players'/character_name(name)
        path=(self.root/relative).resolve() if relative else expected
        if not path.is_relative_to(expected.resolve()):raise ValueError('角色模板路径越界')
        return path

    def capture(self,name,image,nametag,medal,*,feet=None,body=None,feature_polygon=None,feature_facing=None):
        import cv2
        import numpy as np
        name=character_name(name)
        if image.dtype!=np.uint8 or image.ndim!=3 or image.shape[2]!=3:raise ValueError('截图必须是 BGR uint8')
        def box(value):
            if len(value)!=4 or any(type(v) is not int for v in value):raise ValueError('截图框必须是整数坐标')
            x,y,w,h=value
            if min(x,y)<0 or min(w,h)<2 or x+w>image.shape[1] or y+h>image.shape[0]:raise ValueError('截图框超出游戏画面')
            return x,y,w,h
        n=box(nametag); m=box(medal); whole=box(body) if body is not None else None
        feature_mask=None
        if feature_polygon is not None:
            from src.perception.feature import polygon_mask
            if whole is None or feature_facing not in ('left','right'):
                raise ValueError('请先选择全身照片和角色朝向')
            feature_mask=polygon_mask(feature_polygon,whole[2],whole[3])
        nc=(n[0]+n[2]/2,n[1]+n[3]/2); mc=(m[0]+m[2]/2,m[1]+m[3]/2)
        relative=Path('data/templates/players')/name/uuid.uuid4().hex
        directory=(self.root/relative).resolve()
        if not directory.is_relative_to(self.root/'data/templates/players'):raise ValueError('角色模板路径越界')
        directory.mkdir(parents=True)
        try:
            for title,b in (('nametag',n),('medal',m)):
                x,y,w,h=b; ok,pixels=cv2.imencode('.png',image[y:y+h,x:x+w])
                if not ok:raise ValueError('模板 PNG 编码失败')
                (directory/(title+'.png')).write_bytes(pixels.tobytes())
            offset=[mc[0]-nc[0],mc[1]-nc[1]]
            player={'medal_offset':offset}
            body_meta={}
            if whole is not None:
                # 帽子至名牌的整身外观：GrabCut 抠出角色前景作为掩码，名牌/勋章被遮挡时兜底识别
                from src.perception.body import foreground_mask
                x,y,w,h=whole
                mask=foreground_mask(image,whole)
                if np.count_nonzero(mask)<mask.size*0.1:raise ValueError('整身框内未分离出角色，请框选帽子到名牌的整个人物')
                for title,pixels in (('body',image[y:y+h,x:x+w]),('body_mask',mask)):
                    ok,encoded=cv2.imencode('.png',pixels)
                    if not ok:raise ValueError('模板 PNG 编码失败')
                    (directory/(title+'.png')).write_bytes(encoded.tobytes())
                body_meta={'body_box':list(whole),'body_offset':[nc[0]-x,nc[1]-y]}
                if feature_mask is not None:
                    fx,fy,fw,fh=cv2.boundingRect(feature_mask)
                    crop=image[y+fy:y+fy+fh,x+fx:x+fx+fw]
                    for title,pixels in (('feature',crop),('feature_mask',feature_mask[fy:fy+fh,fx:fx+fw])):
                        ok,encoded=cv2.imencode('.png',pixels)
                        if not ok:raise ValueError('帽子模板 PNG 编码失败')
                        (directory/(title+'.png')).write_bytes(encoded.tobytes())
                    body_meta['feature']={'polygon':[[float(a),float(b)] for a,b in feature_polygon],
                                          'box':[fx,fy,fw,fh], 'offset':[nc[0]-x-fx,nc[1]-y-fy],
                                          'facing':feature_facing,'coordinate_space':'body_native_pixels'}
                    player['joint_identity']=True
            if feet is not None:
                if len(feet)!=2 or any(not isinstance(v,(int,float)) or not np.isfinite(v) for v in feet):raise ValueError('脚底坐标无效')
                player['feet_offset']=[feet[0]-nc[0],feet[1]-nc[1]]
            meta={'character':name,'captured_at':datetime.now(timezone.utc).isoformat(),
                  'client_size':[image.shape[1],image.shape[0]],'nametag_box':list(n),'medal_box':list(m),**player,**body_meta}
            (directory/'meta.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2),encoding='utf-8')
            return self.save(name,{'character':{'template_dir':relative.as_posix()},'perception':{'player':player}})
        except Exception:
            # This directory was created by this call and is not published yet.
            if not directory.resolve().is_relative_to(self.root/'data/templates/players'):raise ValueError('模板清理路径越界')
            shutil.rmtree(directory)
            raise

    def migrate_legacy(self):
        legacy=self.root/'data/templates/player'
        if self.read('林皇').get('character',{}).get('template_dir'):return
        if not all((legacy/name).is_file() for name in ('meta.json','nametag.png','medal.png')):return
        meta=json.loads((legacy/'meta.json').read_text(encoding='utf-8'))
        if meta.get('nametag')!='林皇':return
        relative=Path('data/templates/players/林皇')/uuid.uuid4().hex
        directory=self.root/relative;directory.mkdir(parents=True)
        for name in ('meta.json','nametag.png','medal.png'):shutil.copy2(legacy/name,directory/name)
        self.save('林皇',{'character':{'template_dir':relative.as_posix()},
                         'perception':{'player':{k:meta[k] for k in ('medal_offset','feet_offset') if k in meta}}})
