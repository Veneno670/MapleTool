"""Validated guarded real-time tracker entry; original implementation is baseline_tracker.

Promoted with single-frame disturbance protection, checkpoint rollback, and flash quarantine.
"""
from .guarded_tracker import CausalShapeTracker, TrackerConfig, TrackResult

__all__ = ['CausalShapeTracker', 'TrackerConfig', 'TrackResult']
