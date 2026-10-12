"""All standalone entries select identity-v6d, independently of environment."""
from .identity_tracker_v6 import CausalShapeTracker as IdentityTracker
from .baseline_tracker import TrackerConfig, TrackResult

def CausalShapeTracker(config=None, *, name=None):
    if name not in (None, 'identity-v6d'):
        raise ValueError('This package contains identity-v6d only')
    return IdentityTracker(config)
