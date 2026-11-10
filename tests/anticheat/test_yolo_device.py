from src.anticheat import device

BOTH = {'cpu': (True, ''), 'cuda': (True, 'GeForce GTX 1050'), 'xpu': (True, 'Intel Arc')}
INTEL_ONLY = {'cpu': (True, ''), 'cuda': (False, '没有检测到英伟达显卡'), 'xpu': (True, 'Intel Arc')}
NONE = {'cpu': (True, ''), 'cuda': (False, 'x'), 'xpu': (False, 'y')}


def test_auto_leaves_the_tracker_to_choose_and_never_probes():
    env = {'LIE_YOLO_DEVICE': 'keep'}

    def probe():
        raise AssertionError('自动时不应该探测（探测要导入 torch）')
    assert device.select('auto', probe_fn=probe, environ=env) == ('auto', '')
    assert env == {'LIE_YOLO_DEVICE': 'keep'}


def test_manual_nvidia_sets_the_tracker_device():
    env = {}
    assert device.select('cuda', probe_fn=lambda: BOTH, environ=env) == ('cuda', '')
    assert env['LIE_YOLO_DEVICE'] == 'cuda:0'
    assert device.select('xpu', probe_fn=lambda: BOTH, environ=env)[0] == 'xpu' and env['LIE_YOLO_DEVICE'] == 'xpu'
    assert device.select('cpu', probe_fn=lambda: NONE, environ=env)[0] == 'cpu' and env['LIE_YOLO_DEVICE'] == 'cpu'


def test_unavailable_device_falls_back_instead_of_breaking_the_lie_detector():
    env = {'LIE_YOLO_DEVICE': 'cuda:0'}
    chosen, message = device.select('cuda', probe_fn=lambda: INTEL_ONLY, environ=env)
    assert chosen == 'xpu' and '英伟达' in message and '不可用' in message
    assert 'LIE_YOLO_DEVICE' not in env          # 退回自动：交给跟踪器按自己的顺序选
    assert device.select('xpu', probe_fn=lambda: NONE, environ={})[0] == 'cpu'


def test_auto_choice_matches_the_tracker_order():
    assert device.auto_choice(BOTH) == 'cuda'
    assert device.auto_choice(INTEL_ONLY) == 'xpu'
    assert device.auto_choice(NONE) == 'cpu'
