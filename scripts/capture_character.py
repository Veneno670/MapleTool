"""Open the normal template wizard against one fresh raw frame from the running host."""
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def main():
    import cv2
    import numpy as np
    from PySide6.QtWidgets import QApplication
    from scripts.bridge import call
    from src.ui.character_profiles import CharacterProfiles
    from src.ui.template_capture import TemplateCapture
    from src.ui.icons import load_fonts
    from src.common.config import load_config
    code,raw,_=call('GET','/combat/status',timeout=5)
    state=json.loads(raw)
    if code!=200 or state.get('running') or state.get('action_running'):
        raise RuntimeError('请先停止巡逻及移动动作')
    code,raw,_=call('GET','/frame',timeout=5)
    if code!=200:raise RuntimeError('无法取得游戏截图')
    image=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR)
    if image is None:raise RuntimeError('游戏截图无效')
    app=QApplication.instance() or QApplication([]);load_fonts()
    cfg=load_config();dialog=TemplateCapture(None,CharacterProfiles(ROOT),cfg['character']['name'],image)
    dialog.show();dialog.raise_();dialog.activateWindow()
    result=dialog.exec()
    print('saved' if result else 'cancelled',flush=True)
    return 0 if result else 1


if __name__=='__main__':raise SystemExit(main())
