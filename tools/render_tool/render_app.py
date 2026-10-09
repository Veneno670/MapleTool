"""Tk owner-thread controls and image viewport for the offline Render tool."""

import tkinter as tk
from tkinter import filedialog, ttk

from PIL import Image, ImageTk

from .session import RenderOptions

from .image_view import ImageViewport, visible_image


class RenderApp:
    def __init__(self, session, *, preview_path=None):
        self.session = session
        self.root = tk.Tk()
        self.root.title("地图 Render · Bundle 离线地图合成")
        available = (max(640, self.root.winfo_screenwidth()-80), max(480, self.root.winfo_screenheight()-80))
        self.root.geometry(f"{min(1320, available[0])}x{min(840, available[1])}")
        self.root.minsize(min(900, available[0]), min(560, available[1]))
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.original = self.viewport = self.photo = None
        self._image_path = self._draw_key = self._last_log = ""
        self._timer = None
        self._closed = self._busy = False
        self._drag = None
        defaults = session.default_options()
        self.source = tk.StringVar(value=defaults.source)
        self.output = tk.StringVar(value=defaults.output)
        self.map_id = tk.StringVar(value=defaults.map_id)
        self.status = tk.StringVar(value="选择地图后生成；默认只显示黄色平台线与梯绳")
        self.zoom_status = tk.StringVar(value="暂无预览")
        self.flags = {name: tk.BooleanVar(value=getattr(defaults, name)) for name in (
            "show_life", "show_names", "show_coordinates", "show_minimap", "show_ids",
            "monster_details", "show_hidden_life")}
        self._build()
        if preview_path:
            self.show_image(preview_path)
        self._timer = self.root.after(150, self.refresh)

    def _build(self):
        panel = ttk.Frame(self.root, padding=10)
        panel.pack(fill="both", expand=True)
        left = ttk.Frame(panel, width=310)
        left.pack(side="left", fill="y", padx=(0, 10))
        left.pack_propagate(False)
        actions = ttk.Frame(left)
        actions.pack(side="bottom", fill="x", pady=(8, 0))
        settings = ttk.Frame(left)
        settings.pack(side="top", fill="both", expand=True)
        scroll = tk.Canvas(settings, highlightthickness=0)
        scrollbar = ttk.Scrollbar(settings, command=scroll.yview)
        scrollbar.pack(side="right", fill="y")
        scroll.pack(side="left", fill="both", expand=True)
        scroll.configure(yscrollcommand=scrollbar.set)
        controls = ttk.Frame(scroll, padding=(0, 2, 6, 2))
        item = scroll.create_window((0, 0), window=controls, anchor="nw")
        controls.bind("<Configure>", lambda _: scroll.configure(scrollregion=scroll.bbox("all")))
        scroll.bind("<Configure>", lambda event: scroll.itemconfigure(item, width=event.width))
        scroll.bind("<MouseWheel>", lambda event: scroll.yview_scroll(-int(event.delta/120), "units"))
        ttk.Label(controls, text="Bundle 源文件夹").pack(anchor="w")
        ttk.Entry(controls, textvariable=self.source, width=40).pack(fill="x")
        ttk.Button(controls, text="选择源文件夹", command=lambda: self.choose_directory(self.source)).pack(fill="x", pady=(3, 10))
        ttk.Label(controls, text="地图名 / 地图 ID").pack(anchor="w")
        self.map_choice = ttk.Combobox(controls, textvariable=self.map_id,
                                      values=self.session.map_choices(), width=37)
        self.map_choice.pack(fill="x", pady=(0, 10))
        ttk.Label(controls, text="输出文件夹").pack(anchor="w")
        ttk.Entry(controls, textvariable=self.output, width=40).pack(fill="x")
        ttk.Button(controls, text="选择输出文件夹", command=lambda: self.choose_directory(self.output)).pack(fill="x", pady=(3, 12))
        ttk.Label(controls, text="显示选项（黄色平台线/梯绳默认显示）", wraplength=285).pack(anchor="w", pady=(0, 6))
        for name, title in (
            ("show_life", "怪物与 NPC 精灵"), ("show_names", "怪物等级 / 名称"),
            ("show_coordinates", "平台与梯绳世界 X / Y"), ("show_minimap", "原始小地图插图"),
            ("show_ids", "平台 / 梯绳原始 ID"), ("monster_details", "怪物 ID / 世界 X / Y"),
            ("show_hidden_life", "源数据标记隐藏的实体")):
            ttk.Checkbutton(controls, text=title, variable=self.flags[name], command=self.sync_options).pack(anchor="w", pady=2)
        ttk.Label(controls, text="输出固定为原生像素；滚轮缩放，拖动平移。\n客户端素材只读，不发送游戏按键。", wraplength=285).pack(anchor="w", pady=12)
        self.render_button = ttk.Button(actions, text="生成地图", command=self.start)
        self.render_button.pack(fill="x", pady=3)
        self.cancel_button = ttk.Button(actions, text="取消当前任务", command=self.cancel, state="disabled")
        self.cancel_button.pack(fill="x", pady=3)
        self.progress = ttk.Progressbar(actions, mode="indeterminate")
        self.progress.pack(fill="x", pady=10)
        ttk.Label(actions, textvariable=self.status, wraplength=285).pack(anchor="w", pady=3)
        notebook = ttk.Notebook(panel)
        notebook.pack(side="right", fill="both", expand=True)
        preview = ttk.Frame(notebook)
        logs = ttk.Frame(notebook)
        notebook.add(preview, text="原生地图预览")
        notebook.add(logs, text="运行日志")
        toolbar = ttk.Frame(preview)
        toolbar.pack(fill="x", pady=4)
        ttk.Button(toolbar, text="适合窗口", command=self.fit).pack(side="left", padx=3)
        ttk.Button(toolbar, text="100% 原生像素", command=self.native_zoom).pack(side="left", padx=3)
        ttk.Label(toolbar, textvariable=self.zoom_status).pack(side="left", padx=10)
        self.canvas = tk.Canvas(preview, background="#182332", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self.resize)
        self.canvas.bind("<MouseWheel>", self.zoom)
        self.canvas.bind("<ButtonPress-1>", self.pan_start)
        self.canvas.bind("<B1-Motion>", self.pan_move)
        scrollbar = ttk.Scrollbar(logs)
        scrollbar.pack(side="right", fill="y")
        self.log_widget = tk.Text(logs, wrap="word", state="disabled", yscrollcommand=scrollbar.set,
                                  background="#101823", foreground="#e0e7ef")
        self.log_widget.pack(fill="both", expand=True)
        scrollbar.configure(command=self.log_widget.yview)

    def choose_directory(self, variable):
        directory = filedialog.askdirectory(parent=self.root, initialdir=variable.get(), mustexist=True)
        if directory:
            variable.set(directory)

    def sync_options(self):
        if self.flags["monster_details"].get():
            self.flags["show_names"].set(True)
        if self.flags["show_names"].get():
            self.flags["show_life"].set(True)
        if self.flags["show_hidden_life"].get():
            self.flags["show_life"].set(True)

    def start(self):
        self.sync_options()
        options = RenderOptions(source=self.source.get(), output=self.output.get(), map_id=self.map_id.get(),
                                **{name: value.get() for name, value in self.flags.items()})
        try:
            self.session.start(options)
            self.refresh(schedule=False)
        except (OSError, ValueError, RuntimeError) as exc:
            self.status.set(str(exc))

    def cancel(self):
        try:
            self.session.cancel()
            self.refresh(schedule=False)
        except (OSError, ValueError, RuntimeError) as exc:
            self.status.set(str(exc))


    def refresh(self, *, schedule=True):
        if self._closed:
            return
        view = self.session.poll()
        self.status.set(view.message)
        busy = view.state in ("running", "stop_failed")
        self.render_button.configure(state="disabled" if busy else "normal")
        self.cancel_button.configure(state="normal" if busy else "disabled")
        if busy != self._busy:
            self.progress.start(12) if busy else self.progress.stop()
            self._busy = busy
        if view.log != self._last_log:
            self.log_widget.configure(state="normal")
            self.log_widget.delete("1.0", "end")
            self.log_widget.insert("end", view.log)
            self.log_widget.see("end")
            self.log_widget.configure(state="disabled")
            self._last_log = view.log
        if view.image_path and view.image_path != self._image_path:
            self.show_image(view.image_path)
        if schedule:
            self._timer = self.root.after(150, self.refresh)

    def show_image(self, path):
        try:
            with Image.open(path) as image:
                image.load()
                self.original = image.convert("RGBA")
            self._image_path = str(path)
            self.viewport = ImageViewport(self.original.size)
            self.fit()
        except (OSError, ValueError) as exc:
            self.status.set("预览读取失败："+str(exc))

    def resize(self, event):
        if self.viewport:
            self.viewport.resize_panel((max(1, event.width), max(1, event.height)))
            self.draw()

    def fit(self):
        if self.viewport:
            self.viewport.fit_to((max(1, self.canvas.winfo_width()), max(1, self.canvas.winfo_height())))
            self.draw()

    def native_zoom(self):
        if self.viewport:
            self.viewport.zoom_to(1.0)
            self.draw()

    def zoom(self, event):
        if self.viewport:
            self.viewport.zoom_to(self.viewport.scale * (1.2 if event.delta > 0 else 1/1.2),
                                  (event.x, event.y))
            self.draw()

    def pan_start(self, event):
        self._drag = (event.x, event.y)

    def pan_move(self, event):
        if self.viewport and self._drag:
            self.viewport.pan(event.x-self._drag[0], event.y-self._drag[1])
            self._drag = (event.x, event.y)
            self.draw()

    def draw(self):
        if self.original is None:
            return
        key = (self._image_path, self.viewport.panel_size, self.viewport.scale, self.viewport.offset)
        if key == self._draw_key:
            return
        self._draw_key = key
        self.canvas.delete("all")
        result = visible_image(self.original, self.viewport)
        if result is not None:
            picture, point, _ = result
            self.photo = ImageTk.PhotoImage(picture)
            self.canvas.create_image(*point, anchor="nw", image=self.photo)
        self.zoom_status.set(f"{self.viewport.scale*100:.0f}% · {self.original.width} × {self.original.height}")

    def run(self):
        self.root.mainloop()

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._timer:
            self.root.after_cancel(self._timer)
        try:
            self.session.close()
        except (OSError, RuntimeError) as exc:
            self._closed = False
            self.status.set("关闭前无法确认任务停止："+str(exc))
            self._timer = self.root.after(150, self.refresh)
            return
        self.photo = self.original = self.viewport = None
        self.root.destroy()
