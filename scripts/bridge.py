"""桥接客户端（普通权限运行）：读取 .runtime/bridge.json 调用控制台。

python scripts/bridge.py status
python scripts/bridge.py perception
python scripts/bridge.py frame out.png [--roi x,y,w,h]
python scripts/bridge.py screenshot
python scripts/bridge.py actions '[{"tap":"right","ms":300}]'
python scripts/bridge.py experiment exp.json      # 文件内容为 /experiment 请求体
python scripts/bridge.py stop
python scripts/bridge.py combat-start --approved  # 明确批准启动；仍需控制台允许控制
python scripts/bridge.py combat-start --approved --strategy sweep --route <路线名或json路径>
python scripts/bridge.py patrol-routes
python scripts/bridge.py combat-stop
python scripts/bridge.py combat-status
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def call(method: str, path: str, body=None, timeout: float = 60.0) -> tuple[int, bytes, str]:
    info = json.loads((ROOT / ".runtime" / "bridge.json").read_text(encoding="utf-8"))
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(info["url"] + path, data=data, method=method,
                                 headers={"X-Token": info["token"],
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read(), resp.headers.get("Content-Type", "")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), exc.headers.get("Content-Type", "")


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # 管道输出默认 GBK，中文会乱码
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("pose")
    sub.add_parser("perception")
    cs = sub.add_parser('combat-start')
    cs.add_argument('--approved', action='store_true', required=True)
    cs.add_argument('--strategy', choices=('dynamic', 'three_anchor', 'sweep'))
    cs.add_argument('--route', help='指定平台巡逻：路线名，或路线JSON文件路径（需 --strategy sweep）')
    sub.add_parser('patrol-routes')
    sub.add_parser('combat-stop')
    sub.add_parser('combat-status')
    f = sub.add_parser("frame")
    f.add_argument("out")
    f.add_argument("--roi")
    f.add_argument("--overlay", action="store_true")
    f.add_argument("--metadata", action="store_true")
    sub.add_parser("screenshot")
    a = sub.add_parser("actions")
    a.add_argument("steps")
    e = sub.add_parser("experiment")
    e.add_argument("file")
    n = sub.add_parser("navigate")
    n.add_argument("platform", type=int)
    n.add_argument("--x", type=float)
    w = sub.add_parser("walk_to")
    w.add_argument("x", type=float)
    sub.add_parser("stop")
    args = p.parse_args(argv)

    if args.cmd == "status":
        code, body, _ = call("GET", "/status")
    elif args.cmd in ("pose", "perception"):
        code, body, _ = call("GET", "/"+args.cmd)
    elif args.cmd == 'patrol-routes':
        code, body, _ = call('GET', '/patrol/routes')
    elif args.cmd == 'combat-status':
        code, body, _ = call('GET', '/combat/status')
    elif args.cmd == 'combat-start':
        body = {'approved': args.approved}
        if args.strategy is not None:
            body['strategy'] = args.strategy
        if args.route is not None:
            route = Path(args.route)
            body['route'] = (json.loads(route.read_text(encoding='utf-8'))
                             if route.suffix == '.json' and route.is_file() else args.route)
        code, body, _ = call('POST', '/combat/start', body)
    elif args.cmd == 'combat-stop':
        code, body, _ = call('POST', '/combat/stop', {})
    elif args.cmd == "frame":
        query = ([f"roi={args.roi}"] if args.roi else [])
        query += ["overlay=1"] if args.overlay else []
        query += ["metadata=1"] if args.metadata else []
        code, body, ctype = call("GET", "/frame" + ("?"+"&".join(query) if query else ""))
        if code == 200:
            Path(args.out).write_bytes(body)
            print(f"saved {args.out} ({len(body)} bytes)")
            return 0
    elif args.cmd == "screenshot":
        code, body, _ = call("POST", "/screenshot", {})
    elif args.cmd == "actions":
        code, body, _ = call("POST", "/actions", {"steps": json.loads(args.steps)})
    elif args.cmd == "experiment":
        payload = json.loads(Path(args.file).read_text(encoding="utf-8"))
        code, body, _ = call("POST", "/experiment", payload, timeout=120.0)
    elif args.cmd == "navigate":
        code, body, _ = call("POST", "/navigate", {"platform": args.platform, "x": args.x},
                             timeout=300.0)
    elif args.cmd == "walk_to":
        code, body, _ = call("POST", "/walk_to", {"x": args.x}, timeout=120.0)
    else:
        code, body, _ = call("POST", "/stop", {})
    text = body.decode("utf-8", "replace")
    try:
        text = json.dumps(json.loads(text), ensure_ascii=False, indent=1)
    except ValueError:
        pass
    print(f"HTTP {code}\n{text}")
    return 0 if code == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
