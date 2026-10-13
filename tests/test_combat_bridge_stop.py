"""停止先执行，再消费请求体，避免带正文请求的响应在关闭时丢失。"""
from email.message import Message
from io import BytesIO
from types import SimpleNamespace

from src.bridge.server import make_handler


def test_combat_stop_cancels_before_reading_body_and_drains_before_response():
    order = []

    class Body(BytesIO):
        def read(self, *args):
            order.append('read')
            return super().read(*args)

    core = SimpleNamespace(stop_combat=lambda: order.append('stop') or {'ok': True})
    handler = object.__new__(make_handler(core, 'test-token'))
    handler.path = '/combat/stop'
    handler.headers = Message()
    handler.headers['X-Token'] = 'test-token'
    handler.headers['Content-Length'] = '2'
    handler.rfile = Body(b'{}')
    responses = []
    handler._json = lambda code, body: responses.append((code, body, handler.rfile.tell()))
    handler._dispatch('POST')
    assert responses == [(200, {'ok': True}, 2)]
    assert order == ['stop', 'read']
