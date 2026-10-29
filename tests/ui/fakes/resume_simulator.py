"""只在 Demo 中运行的可控时钟恢复调度；UI 不负责自动启动。"""
import time


class ResumeSimulator:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.pending = False
        self.strategy = None
        self.at = self.deadline = None
        self.reason = ""

    def arm(self, strategy):
        self.pending, self.strategy = True, strategy
        self.at = self.deadline = None
        self.reason = "测谎中，已暂停"

    def suspend(self):
        self.at = self.deadline = None

    def on_idle(self):
        if self.pending and self.at is None:
            self.at = self.clock() + 2
            self.deadline = self.at + 30
            self.reason = "等待恢复"

    def cancel(self, reason):
        self.pending = False
        self.at = self.deadline = None
        self.reason = reason

    def tick(self, ready):
        if not self.pending or self.at is None or self.clock() < self.at:
            return "none"
        if ready:
            self.cancel("已恢复战斗")
            return "resume"
        if self.clock() >= self.deadline:
            self.cancel("自动恢复超时：控制、前台或导航未就绪")
            return "timeout"
        self.at = self.clock() + 1
        self.reason = "等待恢复条件，稍后重试"
        return "none"

    def status(self):
        return {"pending": self.pending, "strategy": self.strategy,
                "in_s": max(0., self.at-self.clock()) if self.at is not None else None}
