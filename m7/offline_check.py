"""生成离线回放包并运行M7专项验收；不导入生产代码。"""
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
import time
from m7.demo import DemoBackend
from m7.offline import save_case, load_case
from m7.paths import PreviewPaths


def build_suite(paths):
    b = DemoBackend()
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
        record("人工处理结束 / 不自动恢复")
        return save_case(paths, samples, b.config, events)
    finally:
        b.close()


def main():
    root = Path(__file__).resolve().parents[1]
    paths = PreviewPaths(root / ".runtime/m7")
    report = {"version": 1, "mode": "offline", "production_connected": False}
    try:
        case = build_suite(paths)
        data = load_case(case)
        report.update(case=str(case), snapshots=len(data["records"]), events=len(data["events"]))
        run = subprocess.run([sys.executable, "-m", "pytest", "tests_m7", "-q"], cwd=root,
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
