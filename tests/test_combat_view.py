"""动态调度视野：合成几何验证，不作为实机证据。"""
import pytest

from src.common.config import load_config
from src.perception.projection import WorldProjection


def test_view_projection_uses_same_frame_anchor_and_scale():
    from src.combat.view import view_rect
    cfg = load_config()
    p = dict(player=dict(found=True, feet=[250, 410]),
             pose=dict(ok=True, x=-1900, feet_y=1566), screen_to_world=1.2)
    rect = view_rect(p, cfg)
    projection = WorldProjection((250, 410), (-1900, 1566), 1.2)
    assert (rect.x0, rect.y0) == projection.to_world((0, 0))
    assert (rect.x1, rect.y1) == projection.to_world((1366, 690))


@pytest.mark.parametrize('field,value', [('found', False), ('feet', None)])
def test_view_unidentified_player_has_no_projection(field, value):
    from src.combat.view import view_rect
    p = dict(player=dict(found=True, feet=[250, 410]), pose=dict(ok=True, x=0, feet_y=500))
    p['player'][field] = value
    assert view_rect(p, load_config()) is None


def test_visible_fraction_margin_and_sloped_surface():
    from src.combat.view import ViewRect, visible_fraction
    cfg = load_config()
    rect = ViewRect(0, 100, 0, 100)
    assert visible_fraction(0, 100, 50, rect, cfg) == pytest.approx(.8)
    assert visible_fraction(10, 90, lambda x: x, rect, cfg) == 1
    assert visible_fraction(10, 90, 95, rect, cfg) == 0


def test_ui_blind_area_does_not_count_as_observed():
    from src.combat.view import view_rect, visible_fraction
    cfg = load_config()
    cfg['view']['margin_px'] = 0
    p = dict(player=dict(found=True, feet=[0, 0]), pose=dict(ok=True, x=0, feet_y=0))
    rect = view_rect(p, cfg)
    assert visible_fraction(0, 200, 100, rect, cfg) == 0
    assert visible_fraction(0, 400, 100, rect, cfg) == pytest.approx(178/400)


def test_player_body_occlusion_is_not_negative_mob_evidence():
    from src.combat.view import view_rect, visible_fraction
    cfg=load_config()
    cfg['view']['margin_px']=0
    cfg['perception']['exclude']=[]
    p=dict(player=dict(found=True,feet=[500,400],body_box=[480,345,40,55]),
           pose=dict(ok=True,x=500,feet_y=400))
    assert visible_fraction(400,600,400,view_rect(p,cfg),cfg)==pytest.approx(.8)
