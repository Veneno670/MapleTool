import json
from pathlib import Path
import cv2
import numpy as np
import pytest
import yaml
from src.common.config import load_config


def _self_perception():
    """人物识别配置段：直接沿用 default.yaml，避免测试里重写 50 多个阈值。"""
    import copy
    return copy.deepcopy(load_config()['perception'])


def base_root(tmp_path):
    root=tmp_path
    (root/'config').mkdir()
    (root/'config/default.yaml').write_text('character: {name: 林皇}\nphysics: {speed_percent: 100, jump_percent: 100}\n',encoding='utf-8')
    return root


def test_named_capture_profile_and_restart_are_isolated(tmp_path):
    from src.ui.character_profiles import CharacterProfiles
    root=base_root(tmp_path); store=CharacterProfiles(root)
    image=np.zeros((80,120,3),np.uint8)
    image[30:40,40:80]=[20,40,200]; image[45:55,30:90]=[180,40,20]
    store.capture('另一个角色',image,(40,30,40,10),(30,45,60,10),feet=(58,22))
    profile=store.read('另一个角色')
    directory=root/profile['character']['template_dir']
    assert np.array_equal(cv2.imdecode(np.frombuffer((directory/'nametag.png').read_bytes(),np.uint8),1),image[30:40,40:80])
    meta=json.loads((directory/'meta.json').read_text(encoding='utf-8'))
    # 偏移量只保存在 meta.json：角色档案不再写 perception.player 段
    assert meta['medal_offset']==[0.,15.]
    assert meta['feet_offset']==[-2.,-13.]
    assert 'perception' not in profile
    store.save('另一个角色',{'physics':{'speed_percent':120},'character':{'job':'测试职业'}})
    assert store.read('另一个角色')['character']['template_dir']==profile['character']['template_dir']
    (root/'config/local.yaml').write_text('character: {name: 另一个角色}\nunrelated: kept\n',encoding='utf-8')
    cfg=load_config(root/'config')
    assert cfg['physics']['walk_speed']==150 and cfg['unrelated']=='kept'
    assert cfg['character']['template_dir']!= 'data/templates/player'
    cfg['physics']['speed_percent']=999
    assert load_config(root/'config')['physics']['speed_percent']==120
    assert '林皇' not in store.list()


def test_invalid_capture_and_names_do_not_create_profile(tmp_path):
    from src.ui.character_profiles import CharacterProfiles
    store=CharacterProfiles(base_root(tmp_path)); image=np.zeros((40,60,3),np.uint8)
    for name in ('../other','CON','林皇.','bad/name'):
        with pytest.raises(ValueError):store.capture(name,image,(1,1,8,8),(1,15,8,8))
    with pytest.raises(ValueError):store.capture('角色',image,(55,1,20,8),(1,15,8,8))
    assert store.list()==[]


def test_missing_character_never_uses_shared_template(tmp_path):
    from src.ui.character_profiles import CharacterProfiles
    from src.perception.engine import PerceptionEngine
    root=base_root(tmp_path); legacy=root/'data/templates/player';legacy.mkdir(parents=True)
    cv2.imwrite(str(legacy/'nametag.png'),np.zeros((15,45,3),np.uint8))
    cfg={'character':{'name':'新角色'},'perception':_self_perception(),
         'skills':{'thunderbolt':{}},'combat':{}}
    engine=PerceptionEngine(root/'data/templates',[],cfg)
    assert not engine.self_tracker.ready
    assert 'nametag' in engine.self_tracker.missing
    assert not (root/'data/templates/players/新角色').exists()


def test_legacy_migration_checks_identity_and_preserves_original(tmp_path):
    from src.ui.character_profiles import CharacterProfiles
    root=base_root(tmp_path); legacy=root/'data/templates/player';legacy.mkdir(parents=True)
    for name in ('nametag','medal'):cv2.imwrite(str(legacy/(name+'.png')),np.zeros((10,20,3),np.uint8))
    (legacy/'meta.json').write_text(json.dumps({'nametag':'林皇','medal_offset':[0,18],'feet_offset':[-4,-14]}),encoding='utf-8')
    store=CharacterProfiles(root); store.migrate_legacy()
    assert store.read('林皇')['character']['template_dir'].startswith('data/templates/players/林皇/')
    assert (legacy/'nametag.png').is_file()
    assert store.list()==['林皇']


def test_runtime_template_resolution_uses_startup_snapshot_not_later_profile(tmp_path):
    from src.ui.character_profiles import CharacterProfiles
    from src.perception.engine import PerceptionEngine
    root=base_root(tmp_path);store=CharacterProfiles(root)
    profile=store.capture('林皇',np.full((40,80,3),20,np.uint8),(2,2,20,8),(2,20,24,8),feet=(12,0))
    original=root/profile['character']['template_dir']
    store.capture('林皇',np.full((40,80,3),200,np.uint8),(2,2,20,8),(2,20,24,8),feet=(12,0))
    cfg={**profile,'perception':_self_perception(),'skills':{'thunderbolt':{}},'combat':{}}
    engine=PerceptionEngine(root/'data/templates',[],cfg)
    assert engine.self_tracker.templates.nametag is not None
    # The first capture is retained and used by the already selected configuration.
    assert engine.self_tracker.templates.directory == (root/original).resolve()
    assert float(engine.self_tracker.templates.nametag.mean())==20
    assert original.exists()


def test_ui_switches_character_settings_and_discard_restores_selected_profile(app,paths,tmp_path):
    from src.ui.character_profiles import CharacterProfiles
    from src.ui.live_config import LiveConfigStore
    from src.ui.workspace_settings import WorkspaceSettings
    root=base_root(tmp_path);profiles=CharacterProfiles(root)
    profiles.save('林皇',{'character':{'job':'法师（冰，雷）'},'physics':{'speed_percent':108}})
    profiles.save('另一个角色',{'character':{'job':'法师（冰，雷）'},'physics':{'speed_percent':125}})
    startup=load_config(root/'config')
    settings=WorkspaceSettings(paths,startup,store=LiveConfigStore(root,startup=startup))
    settings.character.setCurrentText('另一个角色');settings.select_character()
    assert settings.character.currentText()=='另一个角色' and settings.speed.value()==125
    assert settings.dirty and settings.startup['character']['name']=='林皇'
    settings.discard()
    assert settings.character.currentText()=='林皇' and settings.speed.value()==108 and not settings.dirty
    settings.close()


def test_focus_return_setting_saved_for_restart(app, paths, tmp_path):
    from src.ui.character_profiles import CharacterProfiles
    from src.ui.live_config import LiveConfigStore
    from src.ui.workspace_settings import WorkspaceSettings
    root = base_root(tmp_path)
    profiles = CharacterProfiles(root)
    profiles.capture('林皇', np.full((40,80,3),20,np.uint8),
                     (2,2,20,8),(2,20,24,8),feet=(12,0))
    startup = load_config(root/'config')
    settings = WorkspaceSettings(paths, startup, store=LiveConfigStore(root,startup=startup))
    assert not settings.focus_auto_return.isChecked()
    settings.enabled.setChecked(False)
    assert settings.focus_auto_return.isEnabled()
    settings.focus_auto_return.setChecked(True)
    settings.save()
    assert not settings.dirty and settings.restart_pending
    assert not startup.get('combat', {}).get('focus_auto_return', False)
    assert load_config(root/'config')['combat']['focus_auto_return'] is True
    settings.focus_auto_return.setChecked(False)
    settings.save()
    assert load_config(root/'config')['combat']['focus_auto_return'] is False
    settings.close()


def test_capture_saves_full_body_template_and_offset(tmp_path):
    import cv2, json
    from src.ui.character_profiles import CharacterProfiles
    from src.common.config import ROOT
    from src.player.tracker import SelfTracker
    root=base_root(tmp_path);store=CharacterProfiles(root)
    image=cv2.imread(str(ROOT/'tests/fixtures/m8-body-walk0.png'))
    # 名牌中心 (159.5,150.5)：名牌 45x15、整身 64x78 从帽子到名牌下沿
    profile=store.capture('林皇',image,(137,143,45,15),(107,161,106,15),feet=(155,136),body=(127,65,64,93))
    directory=root/profile['character']['template_dir']
    assert (directory/'body.png').is_file() and (directory/'body_mask.png').is_file()
    meta=json.loads((directory/'meta.json').read_text(encoding='utf-8'))
    assert meta['body_box']==[127,65,64,93] and meta['body_offset']==[32.5,85.5]
    tracker=SelfTracker(directory,load_config()['perception']['self_tracking'],1.)
    assert tracker.ready
    assert tracker.templates.body is not None and tracker.templates.body_mask is not None
    assert tracker.templates.body_offset==pytest.approx((32.5,85.5))


def test_capture_rejects_body_box_without_character(tmp_path):
    import numpy as np
    from src.ui.character_profiles import CharacterProfiles
    store=CharacterProfiles(base_root(tmp_path))
    with pytest.raises(ValueError,match='整身'):
        store.capture('林皇',np.full((60,80,3),90,np.uint8),(2,40,20,8),(2,50,24,8),body=(0,0,40,50))


def test_capture_dialog_walks_nametag_medal_body_feet(app, tmp_path):
    from src.ui.character_profiles import CharacterProfiles
    from src.ui.template_capture import TemplateCapture
    from src.common.config import ROOT
    image=cv2.imread(str(ROOT/'tests/fixtures/m8-body-walk0.png'))
    store=CharacterProfiles(base_root(tmp_path))
    dialog=TemplateCapture(None,store,'林皇',image)
    save=dialog.buttons.buttons()[0]
    dialog.selected((137,143,45,15)); dialog.selected((107,161,106,15))
    assert '整个人物' in dialog.prompt.text()
    dialog.selected((140,10,20,20))                    # 不含名牌的整身框被拒绝
    assert '包含名牌' in dialog.message.text() and len(dialog.boxes)==2
    dialog.selected((127,65,64,93)); assert dialog.view.point_mode
    dialog.selected((155.0,136.0)); assert not save.isEnabled()
    dialog.polygon.points=[(12,3),(50,3),(50,28),(12,28)]
    dialog.polygon.redraw();dialog.direction.setCurrentIndex(2)
    assert save.isEnabled()
    dialog.save()
    assert dialog.result()==dialog.DialogCode.Accepted
    directory=store.template_dir('林皇')
    meta=json.loads((directory/'meta.json').read_text(encoding='utf-8'))
    assert meta['feature']['facing']=='right'
    assert meta['feature']['polygon']==[[12,3],[50,3],[50,28],[12,28]]
    assert (directory/'feature_mask.png').is_file()
