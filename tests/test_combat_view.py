"""动态调度视野：合成几何验证，不作为实机证据。"""
import pytest

from src.common.config import load_config
from src.perception.projection import WorldProjection


def state(feet=(250, 410), position='visual', error=None, world=(0., 0.)):
    """人物识别快照片段；world 必须与该帧 pose 一致，view_rect 用它做投影锚点。"""
    usable = position != 'unusable'
    return dict(position=position, seen=position == 'visual',
                feet_screen=list(feet) if usable else None,
                feet_world=list(world) if usable else None,
                error_screen=list(error) if error is not None else ([0., 0.] if usable else None),
                body_box=None)


def test_view_projection_uses_same_frame_anchor_and_scale():
    from src.combat.view import view_rect
    cfg = load_config()
    p = dict(self=state(world=(-1900, 1566)), pose=dict(ok=True, x=-1900, feet_y=1566),
             screen_to_world=1.2)
    rect = view_rect(p, cfg)
    projection = WorldProjection((250, 410), (-1900, 1566), 1.2)
    assert (rect.x0, rect.y0) == projection.to_world((0, 0))
    assert (rect.x1, rect.y1) == projection.to_world((1366, 690))


@pytest.mark.parametrize('position', ['unusable', 'unknown'])
def test_view_unidentified_player_has_no_projection(position):
    from src.combat.view import view_rect
    p = dict(self=state(position=position), pose=dict(ok=True, x=0, feet_y=500))
    assert view_rect(p, load_config()) is None


def test_estimated_position_shrinks_view_by_screen_error():
    from src.combat.view import view_rect
    cfg = load_config()
    cfg['perception']['exclude'] = []
    exact = view_rect(dict(self=state(world=(0, 400)), pose=dict(ok=True, x=0, feet_y=400),
                           screen_to_world=1.), cfg)
    estimated = view_rect(dict(self=state(position='estimated', error=(10, 5), world=(0, 400)),
                               pose=dict(ok=True, x=0, feet_y=400), screen_to_world=1.), cfg)
    assert estimated.x0 == pytest.approx(exact.x0+10) and estimated.x1 == pytest.approx(exact.x1-10)
    assert estimated.y0 == pytest.approx(exact.y0+5) and estimated.y1 == pytest.approx(exact.y1-5)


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
    p = dict(self=state(feet=(0, 0), world=(0, 0)), pose=dict(ok=True, x=0, feet_y=0))
    rect = view_rect(p, cfg)
    assert visible_fraction(0, 200, 100, rect, cfg) == 0
    assert visible_fraction(0, 400, 100, rect, cfg) == pytest.approx(178/400)


def test_player_body_occlusion_is_not_negative_mob_evidence():
    from src.combat.view import view_rect, visible_fraction
    cfg=load_config()
    cfg['view']['margin_px']=0
    cfg['perception']['exclude']=[]
    s=state(feet=(500,400), world=(500,400)); s['body_box']=[480,345,40,55]
    p=dict(self=s, pose=dict(ok=True,x=500,feet_y=400))
    assert visible_fraction(400,600,400,view_rect(p,cfg),cfg)==pytest.approx(.8)

def test_view_projection_uses_recognition_world_not_pose_reading():
    """视野矩形必须用人物识别给出的世界坐标（06A §10.4）。

    P2 起遮挡估计的识别世界坐标可能与 Pose 读数不一致；用 Pose 会让视野与攻击投影不同源。
    """
    from src.combat.view import view_rect
    cfg = load_config()
    cfg['perception']['exclude'] = []
    p = dict(self=state(feet=(250, 410), world=(900, 1566)),
             pose=dict(ok=True, x=-1900, feet_y=1566), screen_to_world=1.2)
    rect = view_rect(p, cfg)
    projection = WorldProjection((250, 410), (900, 1566), 1.2)
    assert (rect.x0, rect.y0) == projection.to_world((0, 0))
    assert (rect.x1, rect.y1) == projection.to_world((1366, 690))
