"""把启动时加载的常驻对象移出垃圾回收的扫描范围。

整代回收要扫一遍所有受管对象，期间所有线程都停着。torch、ultralytics、界面库导入后常驻约 40 万个对象，
一次整代回收约 130ms（11-10 离线实测）；实机巡逻时至少每 12 秒一次，表现为识别 / 定位 / 决策偶发一次
约 140ms 的卡顿。冻结后这些对象不再参与回收，整代回收只看运行中新产生的对象。
"""
import gc
import logging
import time

log = logging.getLogger(__name__)
_frozen = False     # 本进程是否由正式宿主冻结过；不看 gc.get_freeze_count()，别的库也可能冻结过少量对象


def freeze_long_lived(reason=''):
    """先回收一次（清掉当前的循环垃圾，免得被一起冻住），再冻结存活对象；返回已冻结的对象总数。

    可以重复调用：之后新建的常驻对象（换图后的模板、首次测谎载入的模型）下次调用时一并冻结。
    只影响循环垃圾回收，引用计数照常释放。
    """
    global _frozen
    started = time.perf_counter()
    gc.collect()
    gc.freeze()
    _frozen = True
    count = gc.get_freeze_count()
    log.info('垃圾回收：已冻结 %d 个常驻对象（%s，用时 %.0f ms）', count, reason or '未注明',
             (time.perf_counter()-started)*1000)
    return count


def refreeze(reason=''):
    """只在启动时已经冻结过的进程里补冻（正式宿主）；测试和脚本没冻结过，这里什么都不做。"""
    if _frozen:
        return freeze_long_lived(reason)
    return 0
