"""Balanced hat identity: a stale anchor must not veto a hat on the camera estimate."""
import numpy as np
import pytest

from src.player.standalone.vendor.feature_identity import FeatureIdentity

FRAME = np.zeros((768, 1366, 3), np.uint8)
AT = 100.


def context(world, at=AT):
    return dict(fresh=True, world=world, observed_at=at, frame_at=at, map_id='200010111',
                world_basis=('200010111', 1), world_screen_scale=1., steps=(16., 16.),
                camera_offset=(0., 0.), camera_valid=True, camera_quality=1., camera_epoch=0)


def identity():
    # Mirrors P18 at 17:25: name last read at world x=-80 / screen 698, then a
    # 176-unit walk left; the anchor's flow chain predicts 522, camera says 601.
    feature = FeatureIdentity(policy='balanced')
    feature.flow_factors = [1., 1.]
    feature.balanced_anchor = FeatureIdentity._sample((698., 422.), context((-80., -433.5), AT-5), AT-5)
    return feature


def prior(**overrides):
    return {**dict(anchored=True, estimated=True, conflicted=False, screen=(601.25, 422.13),
                   sigma=(7., 5.7), frame_at=AT, anchor_age=5., roi=(480, 300, 240, 220)), **overrides}


def hat(x, y=423., score=.97):
    return dict(feet=(x, y), score=score, bbox=(round(x)-24, round(y)-60, 34, 34), facing='left')


def evaluate(feature, candidates, camera):
    return feature.evaluate(candidates, FRAME, context((-256., -433.5)), AT, .85, prior=camera)


def test_hat_on_camera_estimate_is_not_an_identity_conflict():
    report = evaluate(identity(), [hat(597.)], prior())
    assert report['reason'] == 'feature_motion_conflict_camera_consistent'
    assert report['candidate'] is None and not report['confirmed']
    assert report['rejected_motion_candidates'] == 1


def test_consistent_hat_grants_no_anchor_refresh_or_pending_identity():
    feature = identity()
    anchor = feature.balanced_anchor
    evaluate(feature, [hat(597.)], prior())
    assert feature.balanced_anchor is anchor and feature.pending is None


@pytest.mark.parametrize('camera, candidates', [
    (prior(), [hat(640.)]),                                   # off the estimate
    (prior(), [hat(597.), hat(560.)]),                        # one rejected hat elsewhere
    (prior(conflicted=True), [hat(597.)]),                    # full-name contradiction
    (prior(estimated=False), [hat(597.)]),
    (prior(frame_at=AT-1), [hat(597.)]),                      # stale camera packet
    (prior(sigma=(40., 40.)), [hat(630.)]),                   # wide sigma still capped at 24px
])
def test_motion_conflict_still_blocks_without_camera_support(camera, candidates):
    report = evaluate(identity(), candidates, camera)
    assert report['reason'] == 'feature_yellow_motion_conflict'
    assert report['candidate'] is not None and not report['confirmed']
