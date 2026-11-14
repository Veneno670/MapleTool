"""写日志不能阻塞调用线程：11-15 测谎结束时 AntiCheatLoop 在 log.warning 里卡了 7.4s。"""
import subprocess
import sys

_CODE = r'''
import logging, sys, threading, time
from pathlib import Path
from src.common import logging_setup as s

s.setup_logging(Path(sys.argv[1]), config={'diagnostics': {'min_free_disk_gb': 0}})
release = threading.Event()
entered = threading.Event()

class Blocking(logging.Handler):
    """模拟被系统挂起的文件写入 / 被快速编辑选中的控制台。"""
    def emit(self, record):
        entered.set()
        release.wait(30)

s._writer.add_handler(Blocking(), 0)
elapsed = {}

def anticheat():
    log = logging.getLogger('src.anticheat.detector')
    start = time.perf_counter()
    for i in range(200):
        log.warning('[M6] 测谎状态 ACTIVE -> COOLDOWN %d', i)
        print('stdio-line', i, flush=True)
    try:
        raise RuntimeError('boom')
    except RuntimeError:
        log.exception('带异常栈')
    elapsed['s'] = time.perf_counter() - start

t = threading.Thread(target=anticheat, name='AntiCheatLoop')
t.start(); t.join(5)
assert entered.wait(5), '阻塞处理器没有被调用'
assert not t.is_alive(), '测谎线程被日志卡住'
assert elapsed['s'] < 0.5, elapsed
release.set()
logging.shutdown()
run = next((Path(sys.argv[1]) / 'run_logs').iterdir())
text = (run / 'console.log').read_text(encoding='utf-8')
assert '[AntiCheatLoop] src.anticheat.detector: [M6] 测谎状态 ACTIVE -> COOLDOWN 199' in text, text[-500:]
assert 'Traceback' in text and 'RuntimeError: boom' in text
assert 'stdio-line 199' in (run / 'stdio.log').read_text(encoding='utf-8')
assert 'stdio-line' not in text
print('OK', file=sys.__stdout__)
'''

_FULL = r'''
import logging, sys, threading, time
from pathlib import Path
from src.common import logging_setup as s

s.setup_logging(Path(sys.argv[1]), config={'diagnostics': {'min_free_disk_gb': 0}})
release = threading.Event()

class Blocking(logging.Handler):
    def emit(self, record):
        release.wait(30)

s._writer.add_handler(Blocking(), 0)
start = time.perf_counter()
for i in range(s.QUEUE_LIMIT + 500):
    logging.warning('flood %d', i)
assert time.perf_counter() - start < 5
assert s.writer_status()['dropped'] > 0
release.set()
print('OK', file=sys.__stdout__)
'''


def _run(code, tmp_path):
    return subprocess.run([sys.executable, '-c', code, str(tmp_path)], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=60)


def test_blocked_handler_does_not_block_logging_thread(tmp_path):
    result = _run(_CODE, tmp_path)
    assert result.returncode == 0, result.stderr
    assert 'OK' in result.stdout


def test_full_queue_drops_instead_of_waiting(tmp_path):
    result = _run(_FULL, tmp_path)
    assert result.returncode == 0, result.stderr
    assert 'OK' in result.stdout


def test_exit_does_not_hang_when_writer_is_stuck(tmp_path):
    # 写出线程卡死时，退出只等 STOP_TIMEOUT_S，不能把进程拖住
    code = r'''
import logging, sys, threading
from pathlib import Path
from src.common import logging_setup as s
s.setup_logging(Path(sys.argv[1]), config={'diagnostics': {'min_free_disk_gb': 0}})
class Stuck(logging.Handler):
    def emit(self, record):
        threading.Event().wait()
s._writer.add_handler(Stuck(), 0)
logging.warning('stuck')
'''
    result = _run(code, tmp_path)
    assert result.returncode == 0, result.stderr
