import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from src.perception.player import PlayerDetector
from src.perception.feature import PolygonFeature, polygon_mask


def plate(colour, shape, rng):
    """真实姓名牌/称号：单一底色 + 白色文字笔画（保留 S/V 形状变化，不做整块噪声）。"""
    image = np.empty(shape+(3,), np.uint8)
    image[:, :] = colour
    text = rng.random(shape) < .3
    image[text] = (235, 235, 235)
    return image


def setup_scene(tmp_path, feature=False, symmetric=False):
    rng=np.random.default_rng(456)
    tag=plate((150,80,30),(16,36),rng)          # 深蓝底色名牌
    medal=plate((40,40,170),(12,60),rng)        # 棕红底色称号
    for name,img in [('nametag',tag),('medal',medal)]:cv2.imwrite(str(tmp_path/(name+'.png')),img)
    im=np.full((240,360,3),30,np.uint8)
    im[142:158,162:198]=tag
    im[166:178,150:210]=medal
    hat=rng.integers(30,230,(20,32,3),dtype=np.uint8)
    if symmetric:hat[:,16:]=hat[:,:16][:,::-1]
    im[90:110,164:196]=hat
    if feature:
        cv2.imwrite(str(tmp_path/'feature.png'),hat)
        cv2.imwrite(str(tmp_path/'feature_mask.png'),np.full((20,32),255,np.uint8))
        (tmp_path/'meta.json').write_text(json.dumps({'feature':{'offset':[16,60],'facing':'right'}}))
    cfg={'joint_identity':True,'medal_offset':[0,22],'search_budget_ms':0,'body':{'enabled':False}}
    return PlayerDetector(tmp_path,cfg),im


def test_public_medal_cannot_acquire_or_learn_identity(tmp_path):
    det,im=setup_scene(tmp_path);im[142:158,162:198]=30
    assert not det.detect(im,1,world=(0,0),world_trusted=True).found
    assert det._confirmed is None and det._verified is None


def test_full_nameplate_alone_acquires_when_medal_is_covered(tmp_path):
    """称号被遮挡（无帽子模板）：整牌姓名本身即可建立身份，不再因缺第二证据漏识别。"""
    det,im=setup_scene(tmp_path);im[166:178,150:210]=30
    v=det.detect(im,1)
    assert v.found and v.identity=='labels_confirmed'


def test_joint_labels_acquire_without_claiming_motion_verification(tmp_path):
    det,im=setup_scene(tmp_path)
    v=det.detect(im,1,world=(0,0),world_trusted=True)
    assert v.found and v.identity=='labels_confirmed'
    assert det.detect(im,1.1,world=(0,0),world_trusted=True).identity=='motion_consistent'


def test_wrong_name_colour_rejected_and_misaligned_medal_does_not_move_center(tmp_path):
    det,im=setup_scene(tmp_path)
    im[142:158,162:198]=255-im[142:158,162:198]
    assert not det.detect(im,1).found
    det,im=setup_scene(tmp_path)
    im[166:178,220:280]=im[166:178,150:210];im[166:178,150:210]=30
    # 称号挪走后仍按整牌姓名定位，中心只由姓名决定。
    v=det.detect(im,1)
    assert v.found and abs(v.nametag_center[0]-180)<=1


def test_covered_hat_does_not_block_acquiring_by_name(tmp_path):
    """帽子被技能光效盖住时仍然认出自己：帽子只用于遮挡跟踪，不是身份门槛。"""
    det,im=setup_scene(tmp_path,True);im[90:110,164:196]=20
    v=det.detect(im,1,world=(0,0),world_trusted=True)
    assert v.found and v.visual_facing is None


def test_hat_tracks_occlusion_but_cannot_renew_or_reacquire_identity(tmp_path):
    det,im=setup_scene(tmp_path,True)
    v=det.detect(im,1,world=(0,0),world_trusted=True)
    assert v.found and v.visual_facing=='right'
    hidden=im.copy();hidden[142:178,150:210]=30
    v=det.detect(hidden,1.1,world=(0,0),world_trusted=True)
    assert v.found and v.source=='feature'
    assert not det.detect(hidden,2,world=(0,0),world_trusted=True).found
    assert det._joint_at==1
    assert not PlayerDetector(tmp_path,det.cfg).detect(hidden,1,world=(0,0),world_trusted=True).found


def test_hat_tracking_accepts_untrusted_position_inside_gate(tmp_path):
    """小地图不可信（黄点有歧义）但位置门控内仍跟帽子；画面外或门控外的帽子不接受。"""
    det,im=setup_scene(tmp_path,True);det.detect(im,1,world=(0,0),world_trusted=True)
    im[142:178,150:210]=30
    view=det.detect(im,1.1,world=(0,0),world_trusted=False)
    assert view.found and view.source=='feature'
    # 帽子挪到门控范围外（世界坐标不变，允许位移只有余量级）必须拒绝。
    moved=np.full_like(im,30);moved[90:110,20:52]=im[90:110,164:196]
    assert not det.detect(moved,1.2,world=(0,0),world_trusted=False).found


def test_symmetric_hat_does_not_invent_facing(tmp_path):
    det,im=setup_scene(tmp_path,True,True)
    v=det.detect(im,1)
    assert v.found and v.visual_facing is None


def test_partial_nameplate_pieces_cannot_acquire_identity(tmp_path):
    """只有上/下重叠小块（无整牌）凑出的簇不建立身份：避免同色他人的局部误合。"""
    import src.perception.player as P
    det,im=setup_scene(tmp_path)
    parts={p.name:p for p in det.parts}
    votes=[P._Vote(parts['nametag.row0_0'],(180,150),.95,1.0),
           P._Vote(parts['nametag.row1_0'],(180,150),.95,1.0),
           P._Vote(parts['medal.full'],(180,172),.95,1.0)]
    assert det._consensus(votes,(180,120),400.) is None


def test_name_and_hat_acquire_when_medal_is_occluded(tmp_path):
    """称号被特效遮住时，整牌姓名 + 帽子仍可建立身份（减少漏识别）。"""
    det,im=setup_scene(tmp_path,True)
    im[166:178,150:210]=30
    v=det.detect(im,1,world=(0,0),world_trusted=True)
    assert v.found and v.source=='nametag' and v.identity in ('labels_confirmed','motion_consistent')


def test_far_candidate_needs_two_consecutive_frames(tmp_path):
    """单帧跳到 150px 外的候选不算自己；同一位置连续两帧才接受（design/02 §3.4）。"""
    det,im=setup_scene(tmp_path,True)
    assert det.detect(im,1,world=(0,0)).found
    other=np.full_like(im,30)
    for y0,y1,x0,x1 in ((142,158,162,198),(166,178,150,210),(90,110,164,196)):
        other[y0:y1,x0+150:x1+150]=im[y0:y1,x0:x1]
    first=det.detect(other,1.1,world=(0,0))
    assert not (first.found and first.source=='nametag')
    second=det.detect(other,1.2,world=(0,0))
    assert second.found and second.source=='nametag' and second.nametag_center[0]>250


def test_wide_search_never_runs_at_native_full_frame(monkeypatch, tmp_path):
    """全屏只做半分辨率粗检；整帧原生尺度扫描是 98ms/帧 的主要来源。"""
    det,im=setup_scene(tmp_path,True)
    det.cfg['roi_half_size']=[80,60]
    empty=np.full_like(im,30)          # 先让中心区域失败，逼出全屏阶段
    shapes=[]
    real=cv2.matchTemplate
    def spy(image,template,*args,**kwargs):
        shapes.append(image.shape[:2])
        return real(image,template,*args,**kwargs)
    monkeypatch.setattr(cv2,'matchTemplate',spy)
    det.detect(empty,1)
    h,w=im.shape[:2]
    assert shapes and (h,w) not in shapes
    assert (h//2, w//2) in shapes


def test_polygon_mask_excludes_background_and_rejects_bad_selection():
    mask=polygon_mask([(2,2),(18,2),(10,18)],20,20)
    assert mask[10,10] and not mask[18,2]
    for pts in ([],[(1,1),(2,2)],[(1,1),(2,2),(3,3)],[(0,0),(20,0),(0,20)]):
        with pytest.raises(ValueError):polygon_mask(pts,20,20)
