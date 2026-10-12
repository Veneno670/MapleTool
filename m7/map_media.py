"""显式选择的离线 map.json / Render 报告图片，只读加载。"""
import json
import math
from pathlib import Path
from PySide6.QtGui import QImageReader, QPixmap


def load_scene(path, *, image_only=False):
    path=Path(path).resolve()
    if path.stat().st_size > 1024*1024: raise ValueError("地图说明文件过大")
    report=json.loads(path.read_text(encoding="utf-8"))
    scene=report.get("scene",report)
    if not isinstance(scene,dict): raise ValueError("地图说明错误")
    bounds=scene.get("world_bounds")
    if not isinstance(bounds,list) or len(bounds)!=4 or not all(type(n) in (int,float) and math.isfinite(n) for n in bounds): raise ValueError("缺少有效世界边界")
    if scene.get("scale",1)!=1: raise ValueError("只支持 scale=1 的素材")
    source=scene.get("file") or (scene.get("clean_scene") or {}).get("output") or scene.get("output")
    if not isinstance(source,str): raise ValueError("缺少图片路径")
    image=(path.parent/source).resolve()
    if image.suffix.lower()!='.png' or image.stat().st_size>32*2**20: raise ValueError("仅支持最多 32MiB 的 PNG")
    reader=QImageReader(str(image)); size=reader.size()
    if size.width()<=0 or size.height()<=0 or size.width()*size.height()>32*2**20: raise ValueError("图像尺寸无效或过大")
    if bounds[2]-bounds[0]!=size.width() or bounds[3]-bounds[1]!=size.height(): raise ValueError("世界边界与图像尺寸不匹配")
    decoded=reader.read()
    if decoded.isNull(): raise ValueError("图像无法解码")
    return (decoded if image_only else QPixmap.fromImage(decoded)), (bounds[0],bounds[1])
