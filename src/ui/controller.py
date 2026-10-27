"""可取消的启动流程；取消同时作用于后台请求和界面状态。"""
from concurrent.futures import ThreadPoolExecutor
import math
import time
from PySide6.QtCore import QObject, Signal


class SessionController(QObject):
    changed = Signal()

    def __init__(self, backend, clock=time.monotonic, prepare_timeout_s=5, *, live=False):
        super().__init__()
        self.backend, self.clock = backend, clock
        self.live = live
        self.state, self.message = "idle", "等待模拟操作"
        if live: self.message = '等待巡逻操作'
        self.deadline = 0.
        self._generation = 0
        self._future = None
        from src.ui.background import DaemonExecutor
        self._pool = (DaemonExecutor if live else ThreadPoolExecutor)(max_workers=1, thread_name_prefix="M7Start")
        self.strategy = "sweep"
        self.latest = None
        self.prepare_timeout_s = prepare_timeout_s
        self.prepare_deadline = 0.

    def observe(self, snapshot):
        self.latest = snapshot
        if self.state not in ("closed", "countdown", "preparing"):
            self.state = "running" if snapshot.combat.get("running") else "idle"

    def _system(self):
        return self.latest.system if self.latest else self.backend.snapshot().system

    def request_start(self, strategy, route=None):
        if self.live and (self.latest is None or not self.latest.system.get('window')
                or not self.latest.system.get('navigation_ready')
                or self.latest.perception.get('stale',True)
                or (self.latest.system.get('anticheat') or {}).get('active')):
            self.message = '窗口、导航未就绪或正在测谎'
            self.changed.emit()
            return
        if getattr(self.backend, "read_only", False):
            self.message = "离线回放只读，请使用播放控件"
            self.changed.emit()
            return
        if self.state != "idle" or (self._future and not self._future.done()):
            return
        if not self._system().get("allowed"):
            self.message = "请先开启允许控制" if self.live else "请先开启允许模拟控制"
            self.changed.emit()
            return
        if self.latest and self.latest.combat.get("action_running"):
            self.message = "上个动作尚未退出"
            self.changed.emit()
            return
        try:
            result = self.backend.cancel_auto_resume()
            if result.get("cancelled") is not True:
                raise RuntimeError("未确认取消待恢复，请先处理本次恢复")
        except (AttributeError, NotImplementedError):
            if ((self._system().get("anticheat") or {}).get("resume") or {}).get("pending"):
                self.message = "待恢复时手动启动需要取消接口，当前未接入"
                self.changed.emit()
                return
        except Exception as exc:
            self.message = "无法启动：" + str(exc)
            self.changed.emit()
            return
        self._generation += 1
        self.strategy = strategy
        self.route = route
        self.deadline = self.clock() + 3
        self.state = "countdown"
        self.tick()

    def tick(self):
        if self.state == "closed":
            return
        if self.state == "countdown":
            remaining = self.deadline - self.clock()
            self.message = f"{'巡逻' if self.live else '模拟'}启动倒计时 {max(0, math.ceil(remaining))} 秒 · 可随时取消"
            if remaining <= 0:
                system = self._system()
                required = ('allowed','window','navigation_ready') if self.live else ('allowed','window','foreground','navigation_ready')
                if (not all(system.get(k) for k in required)
                        or (system.get('anticheat') or {}).get('active')
                        or (self.live and (self.latest is None or self.latest.perception.get('stale',True)))):
                    self.cancel_pending()
                    self.message = "启动取消：窗口、导航或测谎状态未就绪" if self.live else "启动取消：模拟窗口、前台或导航未就绪"
                else:
                    self.state = "preparing"
                    self.message = "准备巡逻路线…" if self.live else "准备模拟路线…"
                    self.prepare_deadline = self.clock() + self.prepare_timeout_s
                    self._future = self._pool.submit(
                        self.backend.start_combat, self.strategy, self._generation,
                        **({"route": self.route} if self.route is not None else {}))
        if self.state == "preparing" and self.clock() >= self.prepare_deadline:
            self.cancel_pending()
            self.backend.stop_combat()
            self.message = "启动准备超时，已取消；请检查诊断"
        if self._future and self._future.done():
            future, self._future = self._future, None
            try:
                result = future.result()
                if not isinstance(result, dict) or result.get("running") is not True:
                    raise RuntimeError(str(result.get('stop_reason') or '巡逻启动未成功') if self.live and isinstance(result,dict) else "模拟启动未成功，请检查返回状态")
            except Exception as exc:
                if self.state == "preparing":
                    self.state, self.message = "idle", str(exc)
            else:
                if self.state == "preparing":
                    self.state, self.message = "running", "巡逻运行中" if self.live else "模拟会话运行中 · 未连接游戏"
        self.changed.emit()

    def cancel_pending(self):
        self.backend.cancel_start(self._generation)
        self._generation += 1
        if self.state != "closed":
            self.state = "idle"

    def stop(self):
        if self.state == "closed":
            return
        self.backend.stop_combat()
        self.cancel_pending()
        self.message = "巡逻已停止" if self.live else "模拟已停止"
        self.changed.emit()

    def emergency_stop(self, reason=None):
        if self.state == "closed":
            return
        # Record the actual stop before cancelling the start request. Cancelling
        # a request can also stop its running session with start_cancelled.
        self.backend.emergency_stop(reason or ("主界面急停" if self.live else "控制台模拟急停"))
        self.cancel_pending()
        if self.live: self.backend.set_allowed(False)
        self.message = "已急停 · 控制已关闭" if self.live else "已急停 · 模拟控制已关闭"
        self.changed.emit()

    def close(self):
        if self.state == "closed":
            return
        self.state = "closed"
        import logging
        for operation in (lambda:self.backend.emergency_stop("关闭 MAPLETOOL" if self.live else "关闭 M7 预览"),self.cancel_pending):
            try:operation()
            except Exception:logging.exception('关闭时取消或急停失败，宿主将继续回收核心')
        self._pool.shutdown(wait=not self.live, cancel_futures=True)
