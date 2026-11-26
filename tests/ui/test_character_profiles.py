import json
from pathlib import Path
import cv2
import numpy as np
import pytest
import yaml
from src.common.config import load_config
from tests.ui.fakes.templates import readable_capture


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
    from tests.ui.fakes.templates import _plate
    image=np.zeros((80,200,3),np.uint8); image[30:56,20:170]=_plate()
    store.capture('另一个角色',image,(20,30,150,26),name_text=(8,2,130,22),feet=(90,36))
    profile=store.read('另一个角色')
    directory=root/profile['character']['template_dir']
    assert np.array_equal(cv2.imdecode(np.frombuffer((directory/'nametag.png').read_bytes(),np.uint8),1),image[30:56,20:170])
    meta=json.loads((directory/'meta.json').read_text(encoding='utf-8'))
    # 偏移量只保存在 meta.json：角色档案不再写 perception.player 段
    assert meta['name_text_box']==[8,2,130,22] and 'medal_offset' not in meta
    assert not (directory/'medal.png').exists()
    assert meta['feet_offset']==[-5.,-7.]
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
        with pytest.raises(ValueError):store.capture(name,image,(1,1,8,8))
    with pytest.raises(ValueError):store.capture('角色',image,(55,1,20,8))
    with pytest.raises(ValueError,match='名字文字框'):store.capture('角色',image,(1,1,20,8),name_text=(10,0,12,8))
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
    assert engine.self_tracker.missing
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
    profile=readable_capture(store,shade=20)
    original=root/profile['character']['template_dir']
    readable_capture(store,shade=200)
    cfg={**profile,'perception':_self_perception(),'skills':{'thunderbolt':{}},'combat':{}}
    engine=PerceptionEngine(root/'data/templates',[],cfg)
    try:
        assert engine.self_tracker.ready, engine.self_tracker.missing
        # The first capture is retained and used by the already selected configuration.
        assert engine.self_tracker.directory.resolve() == original.resolve()
        assert original.exists()
    finally:
        engine.close()


def test_ui_switches_character_settings_and_discard_restores_selected_profile(app,paths,tmp_path):
    from src.ui.character_profiles import CharacterProfiles
    from src.ui.live_config import LiveConfigStore
    from src.ui.workspace.settings import WorkspaceSettings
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
    from src.ui.workspace.settings import WorkspaceSettings
    root = base_root(tmp_path)
    profiles = CharacterProfiles(root)
    readable_capture(profiles)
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
    root=base_root(tmp_path);store=CharacterProfiles(root)
    image=cv2.imread(str(ROOT/'tests/fixtures/m8-body-walk0.png'))
    # 名牌中心 (159.5,150.5)：名牌 49x15、整身 64x78 从帽子到名牌下沿
    profile=store.capture('林皇',image,(135,143,49,15),feet=(155,136),body=(127,65,64,93))
    directory=root/profile['character']['template_dir']
    assert (directory/'body.png').is_file() and (directory/'body_mask.png').is_file()
    meta=json.loads((directory/'meta.json').read_text(encoding='utf-8'))
    assert meta['body_box']==[127,65,64,93] and meta['body_offset']==[32.5,85.5]
    mask=cv2.imdecode(np.fromfile(str(directory/'body_mask.png'),np.uint8),cv2.IMREAD_GRAYSCALE)
    assert mask.shape==(93,64) and mask.any()


def test_capture_rejects_body_box_without_character(tmp_path):
    import numpy as np
    from src.ui.character_profiles import CharacterProfiles
    store=CharacterProfiles(base_root(tmp_path))
    from tests.ui.fakes.templates import _plate
    image=np.full((100,200,3),90,np.uint8); image[60:86,20:170]=_plate()
    with pytest.raises(ValueError,match='整身'):
        store.capture('林皇',image,(20,60,150,26),body=(0,0,40,50))


def test_capture_rejects_unreadable_nameplate_and_plain_hat(tmp_path):
    from src.ui.character_profiles import CharacterProfiles
    from src.common.config import ROOT
    from tests.ui.fakes.templates import _plate
    store=CharacterProfiles(base_root(tmp_path))
    image=np.full((100,200,3),90,np.uint8); image[60:86,20:170]=_plate()
    with pytest.raises(ValueError,match='48'):store.capture('林皇',image,(20,60,40,26))
    with pytest.raises(ValueError,match='字形'):store.capture('林皇',image,(20,60,150,26),name_text=(140,2,8,8))
    with pytest.raises(ValueError,match='太高'):store.capture('林皇',np.full((100,200,3),90,np.uint8),(0,0,100,60))
    real=cv2.imread(str(ROOT/'tests/fixtures/m8-body-walk0.png'))
    real[65:96,137:180]=(120,140,160)                  # 帽子区域抹成一块纯色
    with pytest.raises(ValueError,match='纹理'):
        store.capture('林皇',real,(135,143,49,15),feet=(155,136),body=(127,65,64,93),
                      feature_polygon=[(12,3),(50,3),(50,28),(12,28)],feature_facing='right')
    assert store.list()==[] and not (tmp_path/'data/templates/players').exists()


def test_capture_dialog_walks_nametag_text_body_feet(app, tmp_path):
    from src.ui.character_profiles import CharacterProfiles
    from src.ui.template_capture import TemplateCapture
    from src.common.config import ROOT
    image=cv2.imread(str(ROOT/'tests/fixtures/m8-body-walk0.png'))
    store=CharacterProfiles(base_root(tmp_path))
    dialog=TemplateCapture(None,store,'林皇',image)
    save=dialog.buttons.buttons()[0]
    dialog.selected((135,143,49,15))
    assert '名字文字' in dialog.prompt.text() and dialog.text_view.isVisibleTo(dialog)
    dialog.selected((107,161,106,15))                  # 未框名字文字前不接受其他框
    assert dialog.body is None and '名字文字' in dialog.message.text()
    dialog.text_selected((3,3,2,2)); assert dialog.name_text is None   # 过小
    dialog.text_selected((10,2,28,11))
    assert '整个人物' in dialog.prompt.text() and not dialog.text_view.isVisibleTo(dialog)
    dialog.selected((140,10,20,20))                    # 不含名牌的整身框被拒绝
    assert '包含名牌' in dialog.message.text() and dialog.body is None
    dialog.selected((127,65,64,93)); assert dialog.view.point_mode
    dialog.selected((155.0,136.0)); assert not save.isEnabled()
    dialog.polygon.points=[(12,3),(50,3),(50,28),(12,28)]
    dialog.polygon.redraw();dialog.direction.setCurrentIndex(2)
    assert save.isEnabled()
    dialog.save()
    assert dialog.result()==dialog.DialogCode.Accepted
    directory=store.template_dir('林皇')
    meta=json.loads((directory/'meta.json').read_text(encoding='utf-8'))
    assert meta['feature']['facing']=='right' and meta['name_text_box']==[10,2,28,11]
    assert meta['feature']['polygon']==[[12,3],[50,3],[50,28],[12,28]]
    assert (directory/'feature_mask.png').is_file()


def test_capture_dialog_default_feet(app, tmp_path):
    from src.ui.character_profiles import CharacterProfiles
    from src.ui.template_capture import TemplateCapture
    from src.common.config import ROOT
    image=cv2.imread(str(ROOT/'tests/fixtures/m8-body-walk0.png'))
    store=CharacterProfiles(base_root(tmp_path))
    dialog=TemplateCapture(None,store,'林皇',image)
    dialog.use_default_feet(); assert dialog.feet is None          # 没框整身前不能用
    dialog.selected((135,143,49,15));dialog.text_selected((10,2,28,11))
    assert not dialog.default_feet.isVisibleTo(dialog)
    dialog.selected((127,65,64,93))
    assert dialog.default_feet.isVisibleTo(dialog)
    dialog.default_feet.click()
    assert dialog.feet==(135+10+14-2,143+2+11-20) and not dialog.default_feet.isVisibleTo(dialog)
    dialog.polygon.points=[(12,3),(50,3),(50,28),(12,28)]
    dialog.polygon.redraw();dialog.direction.setCurrentIndex(2);dialog.save()
    meta=json.loads((store.template_dir('林皇')/'meta.json').read_text(encoding='utf-8'))
    assert meta['feet_offset']==[10+14-2-24.5,2+11-20-7.5]


def test_motion_video_switch_saved_for_restart(app, paths, tmp_path):
    from src.common.motion_video import from_config
    from src.ui.character_profiles import CharacterProfiles
    from src.ui.live_config import LiveConfigStore
    from src.ui.workspace.settings import WorkspaceSettings
    root = base_root(tmp_path)
    readable_capture(CharacterProfiles(root))
    startup = load_config(root/'config')
    settings = WorkspaceSettings(paths, startup, store=LiveConfigStore(root, startup=startup))
    assert settings.isAncestorOf(settings.motion_video) and settings.motion_video.isChecked()
    settings.motion_video.setChecked(False)
    assert settings.section_dirty('config') and not settings.section_dirty('lie')
    settings.save_btn.click()
    assert not settings.dirty and settings.restart_pending
    cfg = load_config(root/'config')
    assert cfg['diagnostics']['motion_video']['enabled'] is False
    assert from_config(tmp_path/'runtime', cfg, None, dict) is None
    settings.motion_video.setChecked(True)
    settings.save()
    assert load_config(root/'config')['diagnostics']['motion_video']['enabled'] is True
    settings.close()


def test_hardware_input_switch_saved_to_local_config(app, paths, tmp_path):
    from src.ui.character_profiles import CharacterProfiles
    from src.ui.live_config import LiveConfigStore
    from src.ui.workspace.settings import WorkspaceSettings
    root = base_root(tmp_path)
    readable_capture(CharacterProfiles(root))
    startup = load_config(root/'config')
    settings = WorkspaceSettings(paths, startup, store=LiveConfigStore(root, startup=startup))
    assert settings.isAncestorOf(settings.hardware_input) and not settings.hardware_input.isChecked()
    settings.hardware_input.setChecked(True)
    assert settings.section_dirty('config') and not settings.section_dirty('lie')
    settings.save_btn.click()
    assert not settings.dirty and settings.restart_pending
    assert load_config(root/'config')['input']['backend'] == 'esp32'
    local = yaml.safe_load((root/'config/local.yaml').read_text(encoding='utf-8'))
    assert local['input']['backend'] == 'esp32'
    settings.hardware_input.setChecked(False)
    settings.save()
    assert load_config(root/'config')['input']['backend'] == 'sendinput'
    settings.close()


def test_app_icon_loads_with_small_and_large_sizes(app):
    from src.ui.icons import use_app_icon
    use_app_icon(app)
    sizes = {size.width() for size in app.windowIcon().availableSizes()}
    assert {16, 32, 256} <= sizes


def test_teleport_key_and_switch_saved_per_character(app, paths, tmp_path):
    from src.ui.character_profiles import CharacterProfiles
    from src.ui.live_config import LiveConfigStore
    from src.ui.workspace.settings import WorkspaceSettings
    root = base_root(tmp_path)
    profiles = CharacterProfiles(root)
    readable_capture(profiles)
    startup = load_config(root/'config')
    settings = WorkspaceSettings(paths, startup, store=LiveConfigStore(root, startup=startup))
    assert settings.isAncestorOf(settings.teleport) and settings.isAncestorOf(settings.teleport_enabled)
    assert settings.teleport.isEnabled() and not settings.teleport_enabled.isChecked()
    # 打开开关却没填按键：拒绝保存
    settings.teleport_enabled.setChecked(True)
    settings.save()
    assert '快速移动按键' in settings.message.text() and settings.dirty
    # 和攻击键重复：拒绝
    settings.teleport.setText('A')
    settings.save()
    assert '重复' in settings.message.text()
    settings.teleport.setText('space')
    settings.save_btn.click()
    assert not settings.dirty and settings.restart_pending
    cfg = load_config(root/'config')
    assert cfg['input']['keys']['teleport'] == 'SPACE' and cfg['motion']['teleport'] == 1
    # 关掉并清空按键：角色配置里删掉瞬移键，开关写 0
    settings.teleport_enabled.setChecked(False)
    settings.teleport.setText('')
    settings.save()
    profile = profiles.read('林皇')
    assert 'teleport' not in profile['input']['keys'] and profile['motion']['teleport'] == 0
    settings.close()


def test_teleport_only_for_mage_second_jobs(app, paths, tmp_path):
    from src.ui.character_profiles import CharacterProfiles
    from src.ui.live_config import LiveConfigStore
    from src.ui.workspace.settings import WorkspaceSettings, has_teleport
    assert has_teleport('巫师（冰，雷）') and has_teleport('主教') and has_teleport('法师（火，毒）')
    assert not has_teleport('魔法师') and not has_teleport('猎人') and not has_teleport('')
    root = base_root(tmp_path)
    readable_capture(CharacterProfiles(root))
    startup = load_config(root/'config')
    settings = WorkspaceSettings(paths, startup, store=LiveConfigStore(root, startup=startup))
    settings.teleport.setText('SPACE'); settings.teleport_enabled.setChecked(True)
    settings.job.addItem('猎人'); settings.job.setCurrentText('猎人')
    assert not settings.teleport.isEnabled() and not settings.teleport_enabled.isEnabled()
    assert not settings.teleport_enabled.isChecked() and settings.values()['teleport_enabled'] is False
    assert '法师系' in settings.teleport.toolTip() and settings.teleport.placeholderText() == '当前职业没有'
    settings.close()
