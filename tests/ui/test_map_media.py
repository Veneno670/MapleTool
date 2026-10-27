import json
import pytest
from PySide6.QtGui import QImage
from src.ui.map_media import load_scene


def test_world_image_and_render_scale(app,tmp_path):
    image=QImage(20,10,QImage.Format.Format_RGB32); image.fill(0); image.save(str(tmp_path/"scene.png"))
    p=tmp_path/"map.json"; p.write_text(json.dumps({"scene":{"file":"scene.png","world_bounds":[-10,-5,10,5]}}))
    pix, origin=load_scene(p)
    assert origin == (-10,-5)
    assert pix.width()==20
    p.write_text(json.dumps({"output":"scene.png","world_bounds":[-10,-5,10,5],"scale":2}))
    with pytest.raises(ValueError): load_scene(p)
