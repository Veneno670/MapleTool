"""只读离线时间线：播放、暂停、定位、倍速；没有任何生产控制依赖。"""
import bisect
import copy
import threading
import time
from src.ui.contracts import UiEvent
from src.ui.offline import load_case, snapshot_from_row


class ReplayBackend:
    read_only = True

    def __init__(self, path, clock=time.monotonic):
        self._data = load_case(path)
        self.config = copy.deepcopy(self._data["config"])
        self.resources = copy.deepcopy(self._data.get("resources"))
        self._clock = clock
        self._lock = threading.RLock()
        self._position = 0.
        self._anchor = clock()
        self._speed = 1.
        self._playing = False
        self._closed = False
        self._cursor = 0
        self._times = [r["at_ms"] for r in self._data["records"]]
        self.duration_ms = self._times[-1]

    def _advance(self):
        now = self._clock()
        if self._playing and not self._closed:
            self._position = min(self.duration_ms, self._position + max(0, now-self._anchor)*1000*self._speed)
            if self._position >= self.duration_ms:
                self._playing = False
        self._anchor = now

    @property
    def position_ms(self):
        with self._lock:
            self._advance()
            return int(self._position)

    @property
    def playing(self):
        with self._lock:
            self._advance()
            return self._playing

    def play(self):
        with self._lock:
            if self._closed:
                return
            self._advance()
            if self._position >= self.duration_ms:
                self.seek(0)
            self._playing = True

    def pause(self):
        with self._lock:
            self._advance()
            self._playing = False

    def seek(self, position_ms):
        if type(position_ms) not in (int, float) or not 0 <= position_ms <= self.duration_ms:
            raise ValueError("回放位置越界")
        with self._lock:
            self._position = float(position_ms)
            self._anchor = self._clock()
            # Rebuild historical events at a seek, including the current position.
            self._cursor = 0

    def set_speed(self, speed):
        if speed not in (.5, 1., 2., 4.):
            raise ValueError("仅支持0.5、1、2、4倍速")
        with self._lock:
            self._advance()
            self._speed = speed

    def snapshot(self):
        with self._lock:
            self._advance()
            index = max(0, bisect.bisect_right(self._times, self._position)-1)
            return snapshot_from_row(self._data["records"][index], self._clock())

    def drain_events(self, limit):
        with self._lock:
            self._advance()
            events, result = self._data.get("events", []), []
            while self._cursor < len(events) and len(result) < max(0, limit):
                event = events[self._cursor]
                if event["at_ms"] > self._position:
                    break
                result.append(UiEvent(event["timestamp"], event["kind"], copy.deepcopy(event["payload"])))
                self._cursor += 1
            return result

    def capabilities(self):
        from src.ui.interface_mapping import capabilities
        return capabilities(True)

    def cancel_auto_resume(self):
        raise RuntimeError("离线回放只读")

    def list_patrol_routes(self):
        return []

    def save_patrol_route(self, route):
        raise RuntimeError("离线回放只读")

    def set_allowed(self, value):
        raise RuntimeError("离线回放只读，不能修改控制许可")

    def start_combat(self, strategy, request_id, route=None):
        raise RuntimeError("离线回放只读，不能启动会话")

    def cancel_start(self, request_id):
        pass

    def stop_combat(self):
        self.pause()
        return {"running": False}

    def emergency_stop(self, reason):
        self.pause()

    def close(self):
        with self._lock:
            self._playing = False
            self._closed = True
