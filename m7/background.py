"""Bounded daemon workers for live reads/planning which Python cannot interrupt.

Shutdown abandons running calls, cancels queued work and never installs an
interpreter-exit join. Callers must invalidate late publications; production
start cancellation remains enforced atomically by CombatLoop.
"""
from concurrent.futures import Future
from queue import Queue,Empty,Full
import threading


class DaemonExecutor:
    def __init__(self,*,max_workers=1,thread_name_prefix='M7Background'):
        self.queue=Queue(maxsize=16);self.lock=threading.Lock();self.closed=False
        self.threads=[]
        for index in range(max_workers):
            worker=threading.Thread(target=self.run,name=f'{thread_name_prefix}-{index}',daemon=True)
            worker.start();self.threads.append(worker)

    def run(self):
        while True:
            job=self.queue.get()
            if job is None:return
            future,fn,args,kwargs=job
            if not future.set_running_or_notify_cancel():continue
            try:future.set_result(fn(*args,**kwargs))
            except BaseException as exc:future.set_exception(exc)

    def submit(self,fn,*args,**kwargs):
        with self.lock:
            if self.closed:raise RuntimeError('后台任务池已关闭')
            future=Future()
            try:self.queue.put_nowait((future,fn,args,kwargs))
            except Full:raise RuntimeError('后台任务队列已满') from None
            return future

    def shutdown(self,*,wait=False,cancel_futures=True):
        with self.lock:
            if self.closed:return
            self.closed=True
            if cancel_futures:
                while True:
                    try:job=self.queue.get_nowait()
                    except Empty:break
                    if job is not None:job[0].cancel()
            for _ in self.threads:self.queue.put_nowait(None)
        if wait:
            for worker in self.threads:worker.join()
