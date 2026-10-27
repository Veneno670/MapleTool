"""生成离线回放包并运行M7专项验收；不导入生产代码。"""
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
import time
from src.ui.demo import DemoBackend
from src.ui.offline import save_case, load_case
from src.ui.paths import PreviewPaths


def build_suite(paths):
    clock = [0.]
    b = DemoBackend(clock=lambda: clock[0])
    samples, events = [], []
    def record(name, keep_frame=False):
        value = b.snapshot()
        at = len(samples) * 2000
        if not keep_frame:
            value = replace(value, frame=None)
        samples.append((at, value))
        events.append({"at_ms": at, "timestamp": time.time(), "kind": "offline_case",
                       "payload": {"message": name, "demo": True}})
        for event in b.drain_events(100):
            events.append({"at_ms": at, "timestamp": event.timestamp, "kind": event.kind, "payload": event.payload})
    try:
        record("待机 / 未允许控制", True)
        request = 0
        for strategy in ("sweep", "dynamic", "three_anchor"):
            b.set_scenario("idle")
            b.set_allowed(True)
            request += 1
            b.start_combat(strategy, request)
            record("运行策略：" + strategy, strategy == "sweep")
            b.stop_combat()
        for scenario in ("no_window", "focus_lost", "stale", "error"):
            b.set_scenario(scenario)
            record("异常场景：" + scenario, scenario == "stale")
        b.set_scenario("idle")
        for state in ("countdown", "active", "idle", "disconnected"):
            b.simulate_m6(state)
            record("模拟M6：" + state)
        b.simulate_m6("idle")
        record("空闲时结束测谎 / 无被暂停战斗")
        b.set_scenario("running")
        for state in ("countdown","active","cooldown","idle"):
            b.simulate_m6(state); record("自动恢复流程："+state)
        clock[0] += 2
        record("测谎结束 / 按原策略恢复")
        b.simulate_m6("active"); b.simulate_m6("idle"); b.cancel_auto_resume()
        clock[0] += 3
        record("本次取消 / 保持停止")
        b.set_scenario("running"); b.simulate_m6("active"); b.simulate_m6("idle")
        b.scenario = "focus_lost"
        clock[0] += 2; record("失焦 / 每秒重试")
        clock[0] += 30; record("恢复超时 / 放弃")
        b.set_scenario("running"); b.simulate_m6("active"); b.simulate_m6("idle")
        b.emergency_stop("模拟急停取消恢复")
        clock[0] += 3; record("急停后 / 无迟到恢复")
        from src.ui.patrol_store import PatrolStore, signature
        b.set_scenario("idle"); b.patrol_store = PatrolStore(paths)
        topology = b.snapshot().topology
        for mode, ids in (("single",[1]),("multi",[1,2])):
            route = {"version":1,"name":"验收-"+mode,"map_id":"demo-map","patrol_mode":mode,"topology_signature":signature(topology),"platforms":[{"platform_id":pid,"pick":[100,600 if pid==1 else 365],"x_range":None} for pid in ids]}
            b.save_patrol_route(route); b.set_allowed(True); request += 1
            b.start_combat("sweep",request,route["name"]); record("平台路线："+mode)
            b.simulate_patrol_return(True); record("模拟掉落返回")
            b.simulate_patrol_return(False); record("模拟重返路线")
            b.stop_combat()
        return save_case(paths, samples, b.config, events)
    finally:
        b.close()


def main():
    root = Path(__file__).resolve().parents[2]
    paths = PreviewPaths(root / ".runtime/m7")
    report = {"version": 1, "mode": "offline", "production_connected": False}
    try:
        case = build_suite(paths)
        data = load_case(case)
        report.update(case=str(case), snapshots=len(data["records"]), events=len(data["events"]))
        run = subprocess.run([sys.executable, "-m", "pytest", "tests/ui", "-q"], cwd=root,
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        report.update(passed=run.returncode == 0, tests=run.stdout, errors=run.stderr)
    except Exception as exc:
        report.update(passed=False, error=str(exc))
    target = paths.checked(paths.root / "offline-report.json")
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k not in ("tests", "errors")}, ensure_ascii=False))
    print("Report:", target)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
