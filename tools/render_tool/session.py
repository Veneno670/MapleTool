"""Owned offline Render subprocess jobs; no capture, keyboard or GUI ownership."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import uuid
from dataclasses import dataclass, replace
from io import BytesIO
from pathlib import Path

from PIL import Image

from .map_catalog import DEFAULT_BUNDLE_SOURCE, map_catalog, resolve_map_id


@dataclass(frozen=True, slots=True)
class RenderOptions:
    source: str = str(DEFAULT_BUNDLE_SOURCE)
    output: str = "tools/output/bundle-render/ui"
    map_id: str = "103010000"
    show_life: bool = False
    show_names: bool = False
    show_coordinates: bool = False
    show_minimap: bool = False
    show_ids: bool = False
    monster_details: bool = False
    show_hidden_life: bool = False


@dataclass(frozen=True, slots=True)
class RenderView:
    state: str = "idle"
    message: str = "选择 Bundle 文件夹与地图后生成；默认只标黄色平台线和梯绳"
    job_id: str = ""
    job_directory: str = ""
    log_path: str = ""
    log: str = ""
    image_path: str = ""
    report_path: str = ""


def render_arguments(options, job_directory):
    value = str(options.map_id).strip()
    if not re.fullmatch(r"[0-9]{1,9}", value):
        raise ValueError("地图 ID 必须为 1–9 位数字")
    flags = {
        "--show-life": options.show_life or options.show_names or options.monster_details or options.show_hidden_life,
        "--show-names": options.show_names or options.monster_details,
        "--show-coordinates": options.show_coordinates,
        "--show-minimap": options.show_minimap,
        "--show-ids": options.show_ids,
        "--monster-details": options.monster_details,
        "--show-hidden-life": options.show_hidden_life,
    }
    return [sys.executable, "-m", "tools.bundle_parser.render_map", "--source", options.source,
            "--output", str(job_directory), "--map-id", value.zfill(9), "--maprender", "--scale", "1",
            *[flag for flag, selected in flags.items() if selected]]


def _checked_native_image(report, data):
    scale = data.get("scale", 1)
    if (data.get("status") != "ok" or data.get("missing") != []
            or type(scale) is not int or scale != 1):
        raise ValueError("需要完整的原生 Render 报告")
    size = data.get("native_size")
    if (not isinstance(size, list) or len(size) != 2
            or any(type(value) is not int or value <= 0 for value in size)
            or size[0]*size[1] > 100_000_000):
        raise ValueError("原生图片尺寸必须是两个正整数，且不超过渲染像素上限")
    image = (report.parent/data["output"]).resolve()
    if not image.is_relative_to(report.parent) or not image.is_file():
        raise ValueError("渲染图片路径无效或越出本次输出")
    pixels = image.read_bytes()
    if hashlib.sha256(pixels).hexdigest() != data.get("output_sha256"):
        raise ValueError("渲染图片 SHA256 与报告不符")
    try:
        with Image.open(BytesIO(pixels)) as decoded:
            if decoded.format != "PNG" or decoded.mode != "RGBA" or decoded.size != tuple(size):
                raise ValueError("Render 图片必须是尺寸与报告一致的原生 RGBA PNG")
            decoded.load()
    except OSError as exc:
        raise ValueError("Render PNG 像素无法解码") from exc
    return image


class RenderSession:
    """Pollable jobs own exactly one child and one log handle at a time."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self._view = RenderView()
        self._child = self._log = None
        self._options = None

    def map_choices(self):
        return tuple(f"{name} ({identity})" for identity, name in map_catalog(self.root).items())

    def default_options(self):
        return self._options or RenderOptions(output=str(self.root / "tools/output/bundle-render/ui"))

    def load_preview(self, report_path):
        """Accept a complete native report through runtime, never a GUI parser."""
        if self._child is not None:
            raise RuntimeError("任务运行中不能切换预览")
        report = Path(report_path).expanduser().resolve()
        data = json.loads(report.read_text(encoding="utf-8"))
        image = _checked_native_image(report, data)
        map_id = resolve_map_id(data["map_id"], root=self.root)
        self._options = replace(self.default_options(), map_id=map_id,
                                source=data.get("source", str(DEFAULT_BUNDLE_SOURCE)))
        directory = self.root/"tools/output/bundle-render/ui"/f"preview-{uuid.uuid4().hex}"
        directory.mkdir(parents=True, exist_ok=False)
        self._view = RenderView(state="done", message="已加载完整的原生 Render 结果",
            job_id=directory.name, job_directory=str(directory), log_path=str(directory/"render.log"),
            image_path=str(image), report_path=str(report))
        return self._view

    def _launch(self, argv, *, append=False):
        # The child owns its inherited handle until exit; close it at the same
        # explicit poll/cancel boundary rather than at this method's return.
        self._log = Path(self._view.log_path).open("ab" if append else "wb", buffering=0)  # noqa: SIM115
        try:
            self._child = subprocess.Popen(argv, cwd=self.root, stdout=self._log, stderr=self._log,
                shell=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            self._log.close()
            self._log = None
            raise

    def start(self, options):
        if self._child is not None:
            raise RuntimeError("已有 Render 任务运行，请先取消或等待完成")
        source = Path(options.source).expanduser().resolve()
        output = Path(options.output).expanduser()
        output = (output if output.is_absolute() else self.root/output).resolve()
        if not source.is_dir():
            raise ValueError("Bundle 文件夹不存在")
        if output == source or source in output.parents:
            raise ValueError("输出目录不能位于客户端 Bundle 文件夹内")
        map_id = resolve_map_id(options.map_id, root=self.root)
        self._options = replace(options, source=str(source), output=str(output), map_id=map_id)
        job_id = uuid.uuid4().hex
        directory = output/f"job-{job_id}"
        directory.mkdir(parents=True, exist_ok=False)
        self._view = RenderView("running", "正在离线渲染，客户端文件只读", job_id,
                                str(directory), str(directory/"render.log"))
        try:
            self._launch(render_arguments(self._options, directory))
        except Exception as exc:
            self._view = replace(self._view, state="failed", message="启动失败："+str(exc))
            raise
        return self._view

    def _close_log(self):
        if self._log is not None:
            self._log.close()
            self._log = None

    def _read_log(self):
        if self._view.log_path:
            path = Path(self._view.log_path)
            if path.is_file():
                with path.open("rb") as stream:
                    stream.seek(max(0, path.stat().st_size-64000))
                    self._view = replace(self._view, log=stream.read().decode("utf-8", errors="replace"))

    def poll(self):
        self._read_log()
        if self._child is None:
            return self._view
        code = self._child.poll()
        if code is None:
            return self._view
        self._child = None
        self._close_log()
        if self._view.state == "stop_failed":
            self._view = replace(self._view, state="cancelled", message="任务停止已确认")
            return self._view
        if code:
            self._view = replace(self._view, state="failed", message=f"渲染失败（退出码 {code}），详见日志")
            return self._view
        try:
            reports = list(Path(self._view.job_directory).glob("render-*/render-report.json"))
            if len(reports) != 1:
                raise ValueError("本次任务必须生成唯一的渲染报告")
            report = reports[0].resolve()
            if not report.is_relative_to(Path(self._view.job_directory).resolve()):
                raise ValueError("渲染报告越出本次任务目录")
            data = json.loads(report.read_text(encoding="utf-8"))
            if (data.get("status") != "ok" or data.get("missing") != []
                    or data.get("map_id") != self._options.map_id or data.get("scale") != 1):
                raise ValueError("渲染报告地图、原生比例或完整性校验失败")
            image = _checked_native_image(report, data)
            self._view = replace(self._view, image_path=str(image), report_path=str(report),
                                 state="done", message="原生渲染完成")
            return self._view
        except (OSError, KeyError, ValueError) as exc:
            self._view = replace(self._view, state="failed", message="输出校验失败："+str(exc))
            return self._view




    def cancel(self):
        if self._child is None:
            return self._view
        child = self._child
        try:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=3)
        except (OSError, subprocess.SubprocessError) as exc:
            self._view = replace(self._view, state="stop_failed", message="无法确认停止；任务仍由工具持有，请重试取消")
            raise RuntimeError("未能确认 Render 子进程停止："+str(exc)) from exc
        self._child = None
        self._close_log()
        self._read_log()
        self._view = replace(self._view, state="cancelled", message="任务已取消，渲染子进程已停止")
        return self._view

    def close(self):
        self.cancel()
        self._close_log()


