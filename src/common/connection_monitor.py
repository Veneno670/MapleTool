"""Recognize the verified in-game connection error without blocking capture/input."""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger(__name__)
MESSAGE = '与服务器连接发生错误。请稍等后再试。'


class DisconnectDialog:
    """Match the actual message AND its confirm button, not the shared panel skin.

    Reference: Computer Use capture of the user's client, 2026-10-25.
    Text and button coordinates are relative to the saved 342 x 204 panel.
    """
    def __init__(self, template: Path):
        panel = cv2.imdecode(np.fromfile(str(template), np.uint8), cv2.IMREAD_GRAYSCALE)
        if panel is None or panel.shape != (204, 342):
            raise ValueError('掉线弹窗模板缺失或尺寸错误')
        self.text = panel[54:89, 102:247]
        self.button = panel[149:184, 145:222]
        self._size = None
        self._templates = []

    def detect(self, image):
        h, w = image.shape[:2]
        if w < 400 or h < 300:
            return None
        # The Unity client may keep native UI size or scale with the viewport.
        if self._size != (w, h):
            self._size = (w, h)
            scales = {1., round(min(w/1366, h/768), 3)}
            self._templates = [(s, cv2.resize(self.text, None, fx=s, fy=s),
                                cv2.resize(self.button, None, fx=s, fy=s))
                               for s in sorted(scales) if .5 <= s <= 2.5]
        # Exclude chat and HUD. A normal chat message quoting the error must not stop patrol.
        x0, y0, x1, y1 = int(w*.25), int(h*.20), int(w*.80), int(h*.75)
        gray = cv2.cvtColor(image[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
        for scale, text, button in self._templates:
            th, tw = text.shape
            bh, bw = button.shape
            if th > gray.shape[0] or tw > gray.shape[1]:
                continue
            _, score, _, (tx, ty) = cv2.minMaxLoc(cv2.matchTemplate(gray, text, cv2.TM_CCOEFF_NORMED))
            if score < .90:
                continue
            # Confirm must be in the same dialog, below the matched two-line message.
            bx, by = tx+round(43*scale), ty+round(95*scale)
            left, top = max(0, bx-3), max(0, by-3)
            region = gray[top:by+bh+3, left:bx+bw+3]
            if region.shape[0] < bh or region.shape[1] < bw:
                continue
            button_score = float(cv2.minMaxLoc(cv2.matchTemplate(region, button, cv2.TM_CCOEFF_NORMED))[1])
            if button_score >= .85:
                return {'message': MESSAGE, 'method': 'verified_dialog_template',
                        'text_score': round(float(score), 4),
                        'button_score': round(button_score, 4),
                        'text_box': [tx+x0, ty+y0, tw, th], 'scale': scale}
        return None


class ConnectionMonitor(threading.Thread):
    def __init__(self, capture, windows, session, on_disconnect, template, cfg=None):
        super().__init__(name='ConnectionMonitor', daemon=True)
        self.capture, self.windows = capture, windows
        self.session, self.on_disconnect = session, on_disconnect
        self.template = template
        cfg = cfg or {}
        self.period = max(.25, float(cfg.get('interval_s', 1.)))
        self.confirm_frames = max(2, int(cfg.get('confirm_frames', 3)))
        self.confirm_s = max(.5, float(cfg.get('confirm_s', 2.)))
        self.max_age_s = max(.5, float(cfg.get('max_frame_age_s', 2.)))
        self._halt = threading.Event()
        self.detector = None
        self.last_error = ''
        self._session = self._last_frame = self._since = self._last_seen = None
        self._count = 0
        self._reported = False

    def _reset_hits(self):
        self._since = self._last_seen = None
        self._count = 0

    def tick(self, now=None):
        now = time.perf_counter() if now is None else now
        session = self.session()
        if session != self._session:
            self._session, self._last_frame = session, None
            self._reported = False
            self._reset_hits()
        if session is None or self._reported:
            return
        packet = self.capture.latest  # Never wait for the capture lock.
        info = self.windows.info()
        if (packet is None or info is None or info.minimized
                or not 0 <= now-packet.timestamp <= self.max_age_s
                or (packet.backend != 'wgc' and not info.foreground)):
            self._reset_hits()
            return
        if self._last_seen is not None and now-self._last_seen > max(3*self.period, self.max_age_s):
            self._reset_hits()
        frame = (packet.backend, packet.frame_id, packet.timestamp)
        if frame == self._last_frame:
            return
        self._last_frame = frame
        if self.detector is None:
            self.detector = DisconnectDialog(self.template)
        match = self.detector.detect(packet.image)
        if match is None:
            self._reset_hits()
            return
        if self._since is None:
            self._since = now
        self._last_seen = now
        self._count += 1
        if self._count >= self.confirm_frames and now-self._since >= self.confirm_s:
            # Core rechecks the session under its locks; an old frame cannot stop a new session.
            self._reported = True
            self.on_disconnect(session, match, packet)

    def run(self):
        while not self._halt.is_set():
            started = time.perf_counter()
            try:
                self.tick(started)
                self.last_error = ''
            except Exception as exc:
                message = f'{type(exc).__name__}: {exc}'
                if message != self.last_error:
                    log.exception('掉线识别失败')
                self.last_error = message
                self._reset_hits()
            self._halt.wait(max(.01, self.period-(time.perf_counter()-started)))

    def stop(self):
        self._halt.set()
        if self.is_alive():
            self.join(timeout=2.)
