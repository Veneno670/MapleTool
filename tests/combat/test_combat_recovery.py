"""人物识别不可用时的处理：不停止、不盲动，只把线索交给统一脱困（06B §9.3、§9.4）。

旧的遮挡横移恢复与 5 秒断流停止已整体删除；
本文件保留原测试意图（识别失效时到底发生了什么），断言改为新契约。
"""
from types import SimpleNamespace

from src.combat.loop import CombatLoop
from tests.combat.test_combat import perception
from tests.combat.test_combat_integration import sweep_loop


def recovery_loop(tmp_path, x=100., platform=1, rope=None, pose_t=1.2):
    _, core = sweep_loop(tmp_path)
    core.motion.get_pose = lambda: SimpleNamespace(ok=True, t=pose_t, x=x, feet_y=100.,
                                                   raw_y=60., platform_id=platform, rope_id=rope)
    calls = []
    core.motion.walk_to_x = lambda x, **k: calls.append((x, k)) or True
    loop = CombatLoop(core, core.map_doc)
    loop.start_session(True, strategy='sweep')
    loop.ground.update(SimpleNamespace(ok=True, t=.8, x=x, feet_y=100., raw_y=60.,
                                      platform_id=platform, rope_id=rope), .8)
    core.snapshot = perception([], ts=1.2)
    core.snapshot['stale'] = True
    core.snapshot['self'] = {'position': 'unusable', 'seen': False, 'reason': 'no_strong_evidence'}
    return loop, core, calls


def record_inputs(loop):
    """记录脱困模块收到的每拍输入，用于断言“线索确实交给了脱困”。"""
    seen = []
    original = loop.recovery.observe
    loop.recovery.observe = lambda inputs: (seen.append(inputs), original(inputs))[1]
    return seen


def test_occluded_player_walk_is_not_started(tmp_path):
    loop, core, calls = recovery_loop(tmp_path)
    try:
        loop.tick(1.2)
        assert loop.worker is None and not calls
        assert core.driver.downs == []
        assert loop.running and not loop.stop_reason
    finally:
        loop.stop_session()


def test_occlusion_never_stops_the_session(tmp_path):
    loop, core, calls = recovery_loop(tmp_path)
    seen = record_inputs(loop)
    try:
        for k in range(1, 20):
            loop.tick(1.2 + k)
        assert loop.running and not loop.stop_reason
        assert not calls and core.driver.downs == []
        assert seen and seen[-1].frame_fresh is False
    finally:
        loop.stop_session()


def test_stale_pose_and_unknown_platform_do_not_dispatch(tmp_path):
    for kwargs in ({'pose_t': .1}, {'rope': 1}, {'platform': None}, {'platform': 999}):
        loop, core, calls = recovery_loop(tmp_path, **kwargs)
        try:
            loop.tick(1.2)
            assert loop.worker is None and not calls and not core.driver.downs
            assert loop.running
        finally:
            loop.stop_session()


def test_valid_player_does_not_start_any_recovery(tmp_path):
    loop, core, calls = recovery_loop(tmp_path)
    try:
        core.snapshot['stale'] = False
        loop.tick(1.2)
        # 全地图巡逻在有效帧上照常派发巡逻行走；要验证的是没有任何脱困接管。
        assert loop.recovery.state == 'idle'
        assert loop.worker is None or loop._owner == 'sweep'
        assert loop.running
    finally:
        loop.stop_session()


def test_fresh_frames_without_player_evidence_are_processed_normally(tmp_path):
    """新帧是否有效只看帧新鲜度与定位；人物识别结果不再是停止或闸门条件（06B §9.3）。"""
    loop, core, calls = recovery_loop(tmp_path)
    sweep_ticks = []
    loop.strategy = 'sweep'
    core.snapshot['stale'] = False
    loop._sweep_tick = lambda *args: sweep_ticks.append(args)
    try:
        loop.tick(1.2)
        assert sweep_ticks, '识别不可用不得阻止正常调度'
        assert loop.running and not calls
        for k in range(1, 12):
            loop.tick(1.2 + k)
        assert loop.running and not loop.stop_reason
        assert not core.driver.downs
    finally:
        loop.stop_session()


def test_frame_fresh_ignores_localization_and_pose_lost_is_separate(tmp_path):
    """06B §3.2：frame_fresh 只看快照本身，定位是否可用由 nav_pose 表达。

    混在一起的后果是：小地图定位丢失会在 5 秒时被当成 frame_stale（感知断流），
    而它应该是 8 秒时的 pose_lost；两类线索的处理阶梯完全不同（06B §5.1）。
    """
    loop, core, calls = recovery_loop(tmp_path)
    seen = record_inputs(loop)
    try:
        # 帧新鲜但定位不可用：属于 pose_lost 的范畴，不是断流
        core.snapshot['stale'] = False
        core.snapshot['timestamp'] = 1.2
        core.snapshot['pose']['ok'] = False
        loop.tick(1.2)
        assert seen[-1].frame_fresh is True
        assert loop.running and not calls and core.driver.downs == []
        # 真正的断流（stale）才是 frame_stale 的判据
        core.snapshot['stale'] = True
        core.snapshot['pose']['ok'] = True
        core.snapshot['timestamp'] = 3.2
        loop.tick(3.2)
        assert seen[-1].frame_fresh is False
        # 时间戳超过 stale_s 同样算断流
        core.snapshot['stale'] = False
        core.snapshot['timestamp'] = 5.0
        loop.tick(8.0)
        assert seen[-1].frame_fresh is False
        # 抓图错误也不是新鲜帧
        core.snapshot['timestamp'] = 8.0
        core.snapshot['error'] = 'capture failed'
        loop.tick(8.1)
        assert seen[-1].frame_fresh is False
        assert loop.running
    finally:
        loop.stop_session()
