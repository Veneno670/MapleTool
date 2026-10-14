import json
from pathlib import Path
import cv2
import numpy as np
import pytest
import yaml
from src.common.config import load_config


def base_root(tmp_path):
    root=tmp_path
    (root/'config').mkdir()
    (root/'config/default.yaml').write_text('character: {name: 林皇}\nphysics: {base_walk_speed: 100, base_jump_vy0: -100}\n',encoding='utf-8')
    return root


def test_named_capture_profile_and_restart_are_isolated(tmp_path):
    from m7.character_profiles import CharacterProfiles
    root=base_root(tmp_path); store=CharacterProfiles(root)
    image=np.zeros((80,120,3),np.uint8)
    image[30:40,40:80]=[20,40,200]; image[45:55,30:90]=[180,40,20]
    store.capture('另一个角色',image,(40,30,40,10),(30,45,60,10),feet=(58,22))
    profile=store.read('另一个角色')
    directory=root/profile['character']['template_dir']
    assert np.array_equal(cv2.imdecode(np.frombuffer((directory/'nametag.png').read_bytes(),np.uint8),1),image[30:40,40:80])
    assert profile['perception']['player']['medal_offset']==[0.,15.]
    assert profile['perception']['player']['feet_offset']==[-2.,-13.]
    store.save('另一个角色',{'physics':{'speed_percent':120},'character':{'job':'测试职业'}})
    assert store.read('另一个角色')['character']['template_dir']==profile['character']['template_dir']
    (root/'config/local.yaml').write_text('character: {name: 另一个角色}\nunrelated: kept\n',encoding='utf-8')
    cfg=load_config(root/'config')
    assert cfg['physics']['walk_speed']==120 and cfg['unrelated']=='kept'
    assert cfg['character']['template_dir']!= 'data/templates/player'
    cfg['physics']['speed_percent']=999
    assert load_config(root/'config')['physics']['speed_percent']==120
    assert '林皇' not in store.list()


def test_invalid_capture_and_names_do_not_create_profile(tmp_path):
    from m7.character_profiles import CharacterProfiles
    store=CharacterProfiles(base_root(tmp_path)); image=np.zeros((40,60,3),np.uint8)
    for name in ('../other','CON','林皇.','bad/name'):
        with pytest.raises(ValueError):store.capture(name,image,(1,1,8,8),(1,15,8,8))
    with pytest.raises(ValueError):store.capture('角色',image,(55,1,20,8),(1,15,8,8))
    assert store.list()==[]


def test_missing_character_never_uses_shared_template(tmp_path):
    from m7.character_profiles import CharacterProfiles
    from src.perception.engine import PerceptionEngine
    root=base_root(tmp_path); legacy=root/'data/templates/player';legacy.mkdir(parents=True)
    cv2.imwrite(str(legacy/'nametag.png'),np.zeros((15,45,3),np.uint8))
    cfg={'character':{'name':'新角色'},'perception':{},'skills':{'thunderbolt':{}},'combat':{}}
    engine=PerceptionEngine(root/'data/templates',[],cfg)
    assert 'nametag' in engine.player.missing
    assert not (root/'data/templates/players/新角色').exists()


def test_legacy_migration_checks_identity_and_preserves_original(tmp_path):
    from m7.character_profiles import CharacterProfiles
    root=base_root(tmp_path); legacy=root/'data/templates/player';legacy.mkdir(parents=True)
    for name in ('nametag','medal'):cv2.imwrite(str(legacy/(name+'.png')),np.zeros((10,20,3),np.uint8))
    (legacy/'meta.json').write_text(json.dumps({'nametag':'林皇','medal_offset':[0,18],'feet_offset':[-4,-14]}),encoding='utf-8')
    store=CharacterProfiles(root); store.migrate_legacy()
    assert store.read('林皇')['character']['template_dir'].startswith('data/templates/players/林皇/')
    assert (legacy/'nametag.png').is_file()
    assert store.list()==['林皇']


def test_runtime_template_resolution_uses_startup_snapshot_not_later_profile(tmp_path):
    from m7.character_profiles import CharacterProfiles
    from src.perception.engine import PerceptionEngine
    root=base_root(tmp_path);store=CharacterProfiles(root)
    profile=store.capture('林皇',np.full((40,80,3),20,np.uint8),(2,2,20,8),(2,20,24,8),feet=(12,0))
    original=root/profile['character']['template_dir']
    store.capture('林皇',np.full((40,80,3),200,np.uint8),(2,2,20,8),(2,20,24,8),feet=(12,0))
    cfg={**profile,'skills':{'thunderbolt':{}},'combat':{}}
    engine=PerceptionEngine(root/'data/templates',[],cfg)
    assert engine.player.parts
    # The first capture is retained and used by the already selected configuration.
    assert all(float(part.gray.mean())==20 for part in engine.player.parts)
    assert original.exists()


def test_ui_switches_character_settings_and_discard_restores_selected_profile(app,paths,tmp_path):
    from m7.character_profiles import CharacterProfiles
    from m7.live_config import LiveConfigStore
    from m7.workspace_settings import WorkspaceSettings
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
