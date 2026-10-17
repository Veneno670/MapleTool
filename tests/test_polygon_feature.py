import json
import cv2
import numpy as np
import pytest
from src.perception.feature import PolygonFeature, polygon_mask


def model(tmp_path, symmetric=False):
    rng=np.random.default_rng(42)
    image=rng.integers(20,230,(24,32,3),dtype=np.uint8)
    mask=polygon_mask([(2,2),(29,2),(24,21),(7,21)],32,24)
    cv2.imwrite(str(tmp_path/'feature.png'),image)
    cv2.imwrite(str(tmp_path/'feature_mask.png'),mask)
    (tmp_path/'meta.json').write_text(json.dumps({'feature':{'offset':[16,50],'facing':'right'}}))
    return PolygonFeature(tmp_path,{}),image,mask


def test_only_polygon_pixels_participate_in_matching(tmp_path):
    detector,image,mask=model(tmp_path)
    scene=np.full((120,160,3),250,np.uint8)
    crop=scene[20:44,60:92];crop[mask>0]=image[mask>0]
    found=detector.detect(scene,(70,65,82,75))
    assert found is not None and found.center==pytest.approx((76,70))
    assert found.facing=='right'


def test_mirror_resolves_opposite_facing(tmp_path):
    detector,image,mask=model(tmp_path)
    scene=np.full((120,160,3),250,np.uint8)
    scene[20:44,60:92]=cv2.flip(image,1)
    found=detector.detect(scene,(70,65,82,75))
    assert found is not None and found.facing=='left'


def test_two_separate_identical_hats_are_ambiguous(tmp_path):
    detector,image,mask=model(tmp_path)
    scene=np.full((120,180,3),250,np.uint8)
    scene[20:44,30:62]=image;scene[20:44,100:132]=image
    assert detector.detect(scene,(40,65,125,75)) is None


def test_intersecting_polygon_is_rejected():
    with pytest.raises(ValueError):polygon_mask([(1,1),(18,16),(2,18),(17,1)],20,20)
