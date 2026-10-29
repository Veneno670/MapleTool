from scripts.experiments.exp_skill_box import sampling_summary


def test_sampling_uses_saved_frames_instead_of_requested_rate():
    slow = sampling_summary({"fps_requested": 30, "frames": [{"t": 1}, {"t": 1.4}, {"t": 1.8}]})
    assert slow["saved_fps"] == 2.5 and not slow["at_least_20fps"]
    stopped = sampling_summary({"fps_requested": 30, "frames": [{"t": 1}, {"t": 1}]})
    assert not stopped["at_least_20fps"]
