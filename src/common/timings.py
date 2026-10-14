"""Bounded monotonic 60-second phase measurements; never summed across pipelines."""
from collections import defaultdict, deque
import math
import threading
import time

class Timings:
    def __init__(self,clock=time.perf_counter):
        self.clock=clock; self.lock=threading.Lock(); self.samples=defaultdict(lambda:deque(maxlen=6000))
    def add(self,name,milliseconds):
        if not math.isfinite(milliseconds) or milliseconds<0:return
        now=self.clock()
        with self.lock:
            values=self.samples[name]; values.append((now,float(milliseconds)))
            while values and values[0][0]<now-60: values.popleft()
    def summary(self):
        now=self.clock(); result={}
        with self.lock:
            for name,values in self.samples.items():
                while values and values[0][0]<now-60:values.popleft()
                if not values:continue
                ordered=sorted(v for _,v in values)
                result[name]={'latest':round(values[-1][1],3),'mean':round(sum(ordered)/len(ordered),3),
                              'p95':round(ordered[math.ceil(len(ordered)*.95)-1],3),'count':len(ordered)}
        return result
