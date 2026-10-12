"""可取消的启动流程；取消同时作用于后台请求和界面状态。"""
from concurrent.futures import ThreadPoolExecutor
import math
import time
from PySide6.QtCore import QObject, Signal


class SessionController(QObject):
    changed = Signal()

    def __init__(self, backend, clock=time.monotonic, prepare_timeout_s=5):
        super().__init__()
        self.backend, self.clock = backend, clock
        self.state, self.message = "idle", "等待模拟操作"
        self.deadline = 0.
        self._generation = 0
        self._future = None
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="M7Start")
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
        if getattr(self.backend, "read_only", False):
            self.message = "离线回放只读，请使用播放控件"
            self.changed.emit()
            return
        if self.state != "idle" or (self._future and not self._future.done()):
            return
        if not self._system().get("allowed"):
            self.message = "请先开启允许模拟控制"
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
            self.message = f"模拟启动倒计时 {max(0, math.ceil(remaining))} 秒 · 可随时取消"
            if remaining <= 0:
                system = self._system()
                if not all(system.get(k) for k in ("allowed", "window", "foreground", "navigation_ready")):
                    self.cancel_pending()
                    self.message = "启动取消：模拟窗口、前台或导航未就绪"
                else:
                    self.state = "preparing"
                    self.message = "准备模拟路线…"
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
                    raise RuntimeError("模拟启动未成功，请检查返回状态")
            except Exception as exc:
                if self.state == "preparing":
                    self.state, self.message = "idle", str(exc)
            else:
                if self.state == "preparing":
                    self.state, self.message = "running", "模拟会话运行中 · 未连接游戏"
        self.changed.emit()

    def cancel_pending(self):
        self.backend.cancel_start(self._generation)
        self._generation += 1
        if self.state != "closed":
            self.state = "idle"

    def stop(self):
        if self.state == "closed":
            return
        self.cancel_pending()
        self.backend.stop_combat()
        self.message = "模拟已停止"
        self.changed.emit()

    def emergency_stop(self):
        if self.state == "closed":
            return
        self.cancel_pending()
        self.backend.emergency_stop("控制台模拟急停")
        self.message = "已急停 · 模拟控制已关闭"
        self.changed.emit()

    def close(self):
        if self.state == "closed":
            return
        self.cancel_pending()
        self.backend.emergency_stop("关闭 M7 预览")
        self.state = "closed"
        self._pool.shutdown(wait=True, cancel_futures=True)
