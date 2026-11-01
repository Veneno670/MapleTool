"""Isolated, single-core map import with a Windows job memory limit."""
import argparse
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import shutil
import tempfile
import time

MEMORY_LIMIT = 2 * 1024 ** 3
# 导入期间放在地图目录里，内容是导入锁路径；控制台据此不切到半成品地图（怪物模板最后才写）
IMPORT_MARKER = ".importing"


def import_in_progress(map_dir) -> bool:
    """标记存在且导入锁仍被持有才算导入中；导入进程被杀后锁自动释放，残留标记不再挡识别。"""
    marker = Path(map_dir) / IMPORT_MARKER
    try:
        lock_path = Path(marker.read_text(encoding="utf-8").strip())
    except OSError:
        return False
    if os.name != "nt":
        return True
    import msvcrt
    try:
        with lock_path.open("a+b") as lock:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                return True
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        return False
    return False


def constrain_process():
    if os.name != "nt":
        os.nice(10)
        return lambda: {}

    class BasicLimits(ctypes.Structure):
        _fields_ = [("ProcessTime", ctypes.c_int64), ("JobTime", ctypes.c_int64),
                    ("Flags", wintypes.DWORD), ("MinWS", ctypes.c_size_t), ("MaxWS", ctypes.c_size_t),
                    ("Processes", wintypes.DWORD), ("Affinity", ctypes.c_size_t),
                    ("Priority", wintypes.DWORD), ("Scheduling", wintypes.DWORD)]

    class IO(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in ("r", "w", "o", "rb", "wb", "ob")]

    class Limits(ctypes.Structure):
        _fields_ = [("Basic", BasicLimits), ("IO", IO),
                    ("ProcessMemory", ctypes.c_size_t), ("JobMemory", ctypes.c_size_t),
                    ("PeakProcess", ctypes.c_size_t), ("PeakJob", ctypes.c_size_t)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.GetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p]
    kernel.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
    kernel.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    process = kernel.GetCurrentProcess()
    job = kernel.CreateJobObjectW(None, None)
    limits = Limits()
    limits.Basic.Flags = 0x200 | 0x2000  # JOB_MEMORY + KILL_ON_JOB_CLOSE, includes renderer child
    limits.JobMemory = MEMORY_LIMIT
    if not job or not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel.AssignProcessToJobObject(job, process):
        raise ctypes.WinError(ctypes.get_last_error())
    mask, system = ctypes.c_size_t(), ctypes.c_size_t()
    if not kernel.GetProcessAffinityMask(process, ctypes.byref(mask), ctypes.byref(system)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel.SetProcessAffinityMask(process, mask.value & -mask.value):
        raise ctypes.WinError(ctypes.get_last_error())
    if not kernel.SetPriorityClass(process, 0x4000):  # BELOW_NORMAL_PRIORITY_CLASS
        raise ctypes.WinError(ctypes.get_last_error())
    def usage():
        current = Limits()
        if not kernel.QueryInformationJobObject(job, 9, ctypes.byref(current), ctypes.sizeof(current), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return {"peak_job_bytes": current.PeakJob, "memory_limit_bytes": current.JobMemory,
                "cpu_affinity": mask.value & -mask.value, "priority": "below_normal"}
    if usage()["memory_limit_bytes"] != MEMORY_LIMIT:
        raise RuntimeError("无法启用地图导入内存上限，已停止导入")
    return usage  # closure keeps the job handle alive throughout worker/renderer


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("map_id")
    parser.add_argument("--source", required=True)
    parser.add_argument("--maps-root", required=True)
    parser.add_argument("--result", required=True)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    result = Path(args.result)
    started = time.monotonic()
    try:
        usage = constrain_process()
        from src.mapimport.importer import ROOT
        lock_path = ROOT / ".runtime" / "map-import.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+b") as lock:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError as exc:
                    raise RuntimeError("已有地图正在导入，请等待完成后重试") from exc
            maps_root = Path(args.maps_root)
            map_id = str(args.map_id).strip()
            marker = maps_root / map_id.zfill(9) / IMPORT_MARKER if map_id.isdigit() and len(map_id) <= 9 else None
            if marker is not None:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text(str(lock_path.resolve()), encoding="utf-8")
            try:
                path, done, mobs = _run_import(args, maps_root)
            finally:
                if marker is not None:
                    marker.unlink(missing_ok=True)
                    try:
                        marker.parent.rmdir()   # 失败的新导入不留空目录；非空时保留
                    except OSError:
                        pass
            result.write_text(json.dumps({"path": str(path), "done": done, "mobs": mobs,
                                          "elapsed": time.monotonic() - started,
                                          "resources": usage()}, ensure_ascii=False), encoding="utf-8")
        return 0
    except Exception as exc:
        result.write_text(json.dumps({"error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False), encoding="utf-8")
        return 1


def _run_import(args, maps_root):
    from src.mapimport.importer import ROOT, ensure_map
    if not args.force:
        return ensure_map(args.map_id, Path(args.source), maps_root)
    with tempfile.TemporaryDirectory(prefix="map-reimport-", dir=ROOT / ".runtime") as stage:
        path, done, mobs = ensure_map(args.map_id, Path(args.source), Path(stage))
        target = maps_root / path.parent.name
        target.mkdir(parents=True, exist_ok=True)
        for item in path.parent.iterdir():
            if item.name != "map.json":
                shutil.copy2(item, target / item.name)
        shutil.copy2(path, target / "map.json")
        return target / "map.json", done, mobs


if __name__ == "__main__":
    raise SystemExit(main())
