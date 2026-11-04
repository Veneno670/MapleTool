"""Named profiles and immutable captures, shared by UI and startup config loading."""
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import uuid
import yaml

from src.common.profiles import atomic_write, character_name, merge, profile_path


class CharacterProfiles:
    def __init__(self,root):
        self.root=Path(root).resolve()
        self.directory=self.root/'config/characters'

    def path(self,name):
        return profile_path(self.root,name)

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

    def capture(self,name,image,nametag,*,name_text=None,feet=None,body=None,feature_polygon=None,feature_facing=None):
        """name_text：名牌截图内只含名字文字的框（相对名牌左上角）；字形只从这里提取，避开名牌装饰。"""
        import cv2
        import numpy as np
        name=character_name(name)
        if image.dtype!=np.uint8 or image.ndim!=3 or image.shape[2]!=3:raise ValueError('截图必须是 BGR uint8')
        def box(value):
            if len(value)!=4 or any(type(v) is not int for v in value):raise ValueError('截图框必须是整数坐标')
            x,y,w,h=value
            if min(x,y)<0 or min(w,h)<2 or x+w>image.shape[1] or y+h>image.shape[0]:raise ValueError('截图框超出游戏画面')
            return x,y,w,h
        n=box(nametag); whole=box(body) if body is not None else None
        text=None
        if name_text is not None:
            if len(name_text)!=4 or any(type(v) is not int for v in name_text):raise ValueError('名字文字框必须是整数坐标')
            tx,ty,tw,th=name_text
            if min(tx,ty)<0 or min(tw,th)<4 or tx+tw>n[2] or ty+th>n[3]:raise ValueError('名字文字框必须在名牌内')
            text=[tx,ty,tw,th]
        from src.player.standalone.templates import nametag_problem, feature_problem
        problem=nametag_problem(image[n[1]:n[1]+n[3],n[0]:n[0]+n[2]],text)
        if problem:raise ValueError(problem)
        feature_mask=None
        if feature_polygon is not None:
            from src.player.templates import polygon_mask
            if whole is None or feature_facing not in ('left','right'):
                raise ValueError('请先选择全身照片和角色朝向')
            feature_mask=polygon_mask(feature_polygon,whole[2],whole[3])
            fx,fy,fw,fh=cv2.boundingRect(feature_mask);wx,wy=whole[:2]
            problem=feature_problem(image[wy+fy:wy+fy+fh,wx+fx:wx+fx+fw],feature_mask[fy:fy+fh,fx:fx+fw])
            if problem:raise ValueError(problem)
        nc=(n[0]+n[2]/2,n[1]+n[3]/2)
        relative=Path('data/templates/players')/name/uuid.uuid4().hex
        directory=(self.root/relative).resolve()
        if not directory.is_relative_to(self.root/'data/templates/players'):raise ValueError('角色模板路径越界')
        directory.mkdir(parents=True)
        try:
            x,y,w,h=n; ok,pixels=cv2.imencode('.png',image[y:y+h,x:x+w])
            if not ok:raise ValueError('模板 PNG 编码失败')
            (directory/'nametag.png').write_bytes(pixels.tobytes())
            player={'name_text_box':text} if text else {}
            body_meta={}
            if whole is not None:
                # 帽子至名牌的整身外观：GrabCut 抠出角色前景作为掩码，名牌被遮挡时兜底识别
                from src.player.templates import foreground_mask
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
                  'client_size':[image.shape[1],image.shape[0]],'nametag_box':list(n),**player,**body_meta}
            (directory/'meta.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2),encoding='utf-8')
            # 偏移量只写进 meta.json：角色档案不再保存 perception.player 段（06A §5.1）
            return self.save(name,{'character':{'template_dir':relative.as_posix()}})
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
        self.save('林皇',{'character':{'template_dir':relative.as_posix()}})
