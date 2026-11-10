"""评测集标注校正页：本机 HTTP 服务 + 浏览器页面（只监听 127.0.0.1）。

    python -m tools.mob_eval.annotate            # 打开 http://127.0.0.1:8765
    python -m tools.mob_eval.annotate --port 9000 --no-browser

页面操作见 annotate.html 右侧说明。每次切帧自动保存。
"""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
from urllib.parse import parse_qs, urlparse
import webbrowser

from tools.mob_eval import dataset
from tools.mob_eval.detectors import TEMPLATES

PAGE = Path(__file__).with_name('annotate.html')


def template_png(mob_id: str):
    """标注页用的怪物缩略图：优先 stand_0，否则第一张非死亡帧。"""
    if not dataset.valid_name(mob_id):
        return None
    directory = TEMPLATES/mob_id
    meta = directory/'meta.json'
    if not meta.is_file():
        return None
    frames = json.loads(meta.read_text(encoding='utf-8')).get('frames', [])
    alive = [f['file'] for f in frames if not f.get('death')]
    for name in (['stand_0.png'] if 'stand_0.png' in alive else []) + alive:
        if (directory/name).is_file():
            return directory/name
    return None


def summary(doc):
    return {'name': doc['name'], 'map_id': doc['map_id'], 'reviewed': bool(doc.get('reviewed')),
            'labels': sum(1 for l in doc.get('labels', []) if not l.get('ignore')), 'tags': doc.get('tags', [])}


def make_handler(root):
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _send(self, status, body, content_type='application/json; charset=utf-8'):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def _name(self, query):
            name = (query.get('name') or [''])[0]
            if name not in set(dataset.list_names(root)):
                raise KeyError(name)
            return name

        def do_GET(self):
            url = urlparse(self.path)
            query = parse_qs(url.query)
            try:
                if url.path == '/':
                    return self._send(200, PAGE.read_bytes(), 'text/html; charset=utf-8')
                if url.path == '/api/frames':
                    return self._send(200, {'frames': [summary(dataset.load(n, root)) for n in dataset.list_names(root)],
                                            'label_tags': dataset.LABEL_TAGS, 'frame_tags': dataset.FRAME_TAGS})
                if url.path == '/api/frame':
                    return self._send(200, dataset.load(self._name(query), root))
                if url.path == '/img':
                    return self._send(200, dataset.image_path(self._name(query), root).read_bytes(), 'image/png')
                if url.path == '/tpl':
                    path = template_png((query.get('mob_id') or [''])[0])
                    if path is None:
                        return self._send(404, {'error': '没有模板'})
                    return self._send(200, path.read_bytes(), 'image/png')
            except KeyError:
                return self._send(404, {'error': '没有这一帧'})
            return self._send(404, {'error': '未知路径'})

        def do_POST(self):
            url = urlparse(self.path)
            if url.path != '/api/frame':
                return self._send(404, {'error': '未知路径'})
            try:
                name = self._name(parse_qs(url.query))
                length = int(self.headers.get('Content-Length') or 0)
                if length > 2*2**20:
                    return self._send(413, {'error': '太大'})
                body = json.loads(self.rfile.read(length).decode('utf-8'))
                with lock:
                    doc = dataset.load(name, root)
                    doc['labels'] = [dataset.clean_label(l) for l in body.get('labels', [])]
                    doc['tags'] = sorted({t for t in body.get('tags', []) if t in dataset.FRAME_TAGS})
                    doc['reviewed'] = bool(body.get('reviewed'))
                    dataset.save(doc, root)
                return self._send(200, summary(doc))
            except KeyError:
                return self._send(404, {'error': '没有这一帧'})
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                return self._send(400, {'error': str(exc)})

    return Handler


def serve(root, port):
    return ThreadingHTTPServer(('127.0.0.1', port), make_handler(root))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--root', type=Path, default=dataset.DEFAULT_ROOT)
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--exit-on-stdin-eof', action='store_true',
                        help='标准输入关闭时退出（主界面启动时用：主界面退出或崩溃，服务跟着关）')
    args = parser.parse_args(argv)
    names = dataset.list_names(args.root)
    if not names:
        print(f'评测集是空的：先运行 python -m tools.mob_eval.build（目录 {dataset.frames_dir(args.root)}）')
        return 1
    server = serve(args.root, args.port)
    url = f'http://127.0.0.1:{server.server_port}'
    print(f'标注页 {url}（{len(names)} 帧）；Ctrl+C 退出', flush=True)
    if args.exit_on_stdin_eof:
        def watch():
            try:
                while sys.stdin.buffer.read(1024):
                    pass
            except (OSError, ValueError, AttributeError):
                pass
            server.shutdown()
        threading.Thread(target=watch, name='StdinWatch', daemon=True).start()
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
