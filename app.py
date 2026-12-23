"""Windows desktop application for the DJMAX RESPECT V score archive."""

import base64
import json
import os
import queue
import re
import threading
import tkinter as tk
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from io import BytesIO
from pathlib import Path, PureWindowsPath
from tkinter import colorchooser, filedialog, font as tkfont, messagebox, ttk

from PIL import Image, ImageColor, ImageDraw, ImageGrab, ImageOps, ImageTk
from tkinterdnd2 import DND_FILES, TkinterDnD

from b100 import (TOP10_TITLE, TOP100_TITLE, b100_sections, font as image_font, render_score_image,
                  thumbnail, top10_sections)
from djpower import (DEFAULT_THEME, FAVORITE_LIMIT, KINDS, MODES, QUOTAS, Archive, Catalog, Record, chart_cap,
                     encode_asset, enrich, format_rate, minimum_rate, power_summary, ranked, write_json)
from power_colors import MIN_CONTRAST, POWER_LIMITS, power_glow, power_style, relative_luminance, rgb_hex
from screenshot import Draft, ScreenshotReader

FG, MUTED = "#edf2fc", "#a9b5c8"
FONT = "Microsoft YaHei UI"
APP_NAME = "DJMAX RESPECT V 成绩工具"
APP_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "DJMAX Power"


def export_filename(nickname, mode):
    prefix = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", nickname.strip())[:80].rstrip(" .")
    suffix = f"{mode}_TOP100" if mode else "AllModes_TOP10"
    filename = f"{prefix or 'DJMAX'}_{suffix}.png"
    return f"_{filename}" if PureWindowsPath(filename).is_reserved() else filename


def interface_colors(theme, mode="4B"):
    def blend(first, second, ratio):
        values = [round(a + (b - a) * ratio) for a, b in zip(ImageColor.getrgb(first), ImageColor.getrgb(second))]
        return "#" + "".join(f"{value:02x}" for value in values)

    background = theme["background"]
    peak = max(ImageColor.getrgb(background))
    if peak > 66:
        background = blend("#000000", background, 66 / peak)
    surface = blend(background, "#a3b4d2", .065)
    inset = blend(background, "#a3b4d2", .13)
    accent_ink = "#10141c"
    # Preserve the source color wherever it has sufficient contrast for text.
    minimum_luminance = MIN_CONTRAST * (
        max(relative_luminance(ImageColor.getrgb(color)) for color in (inset, "#24363f", accent_ink)) + .05
    ) - .05
    mode_accents = {}
    for key in MODES:
        tint = theme[key]
        if relative_luminance(ImageColor.getrgb(tint)) < minimum_luminance:
            low, high = 0.0, 1.0
            for _ in range(10):
                mid = (low + high) / 2
                if relative_luminance(ImageColor.getrgb(blend(tint, "#ffffff", mid))) >= minimum_luminance:
                    high = mid
                else:
                    low = mid
            tint = blend(tint, "#ffffff", high)
        mode_accents[key] = tint
    accent = mode_accents[mode]
    return {
        "bg": background, "surface": surface, "inset": inset,
        "hover": blend(background, "#a3b4d2", .24), "accent": accent,
        "accent_hover": blend(accent, "#ffffff", .22), "accent_ink": accent_ink,
        "selected": blend(surface, accent, .18),
        **{f"accent_{key}": tint for key, tint in mode_accents.items()},
    }


def themed(widget, **roles):
    widget.theme_roles = roles
    colors = widget._root().colors
    widget.configure(**{option: colors.get(role, role) for option, role in roles.items()})
    return widget


def label(parent, text="", color=FG, size=10, bg="surface", bold=False):
    widget = tk.Label(parent, text=text, font=(FONT, size, "bold" if bold else "normal"), anchor="w")
    return themed(widget, fg=color, bg=bg)


def numeric(text, convert):
    text = text.strip().replace(",", "").rstrip("%")
    return convert(text) if text else None


def draw_glowing_score(canvas, x, y, text, points, color, opacity, anchor="lm"):
    font = image_font(round(canvas.winfo_fpixels(f"{points}p")), bold=True, ui=True)
    sprite, (dx, dy) = power_glow(text, font, color, opacity, anchor)
    photo = ImageTk.PhotoImage(sprite, master=canvas)
    canvas.create_image(round(x) + dx, round(y) + dy, image=photo, anchor="nw")
    return photo


class PowerTree(ttk.Treeview):
    """Draw the power column independently so song names use the normal text color."""

    def __init__(self, parent, **options):
        super().__init__(parent, **options)
        self.overlay = themed(tk.Canvas(self, borderwidth=0, highlightthickness=0), bg="surface")
        self.draw_id = None
        self.glow_photos = []
        self.bind("<Configure>", self.schedule_colors, add="+")
        self.bind("<<TreeviewSelect>>", self.schedule_colors, add="+")
        self.overlay.bind("<Button-1>", self.select_power_row)
        self.overlay.bind("<Double-Button-1>", self.activate_power_row)
        self.overlay.bind("<MouseWheel>", lambda event: self.event_generate(
            "<MouseWheel>", delta=event.delta))

    def select_power_row(self, event):
        row = self.identify_row(self.overlay.winfo_y() + event.y)
        if row:
            if self.cget("selectmode") == "extended" and event.state & 4:
                self.selection_toggle(row)
            else:
                self.selection_set(row)
            self.focus(row)
            self.focus_set()
        return "break"

    def activate_power_row(self, event):
        self.select_power_row(event)
        self.event_generate("<<PowerActivate>>")
        return "break"

    def schedule_colors(self, *_):
        if self.draw_id is None:
            self.draw_id = self.after_idle(self.paint_power)

    def paint_power(self):
        self.draw_id = None
        visible = []
        for item in self.get_children():
            box = self.bbox(item, "power")
            if box:
                visible.append((item, box))
        if not visible:
            self.overlay.place_forget()
            return
        x, y, width, _ = visible[0][1]
        _, bottom, _, last_height = visible[-1][1]
        height = min(bottom + last_height, self.winfo_height() - 1) - y
        if height <= 0 or width <= 4:
            self.overlay.place_forget()
            return
        self.overlay.place(x=x + 1, y=y, width=width - 2, height=height)
        self.overlay.delete("all")
        self.glow_photos.clear()
        chosen = set(self.selection())
        colors = self._root().colors
        for item, (_, top, _, cell_height) in visible:
            pos = top - y
            bg = colors["selected" if item in chosen else "surface"]
            self.overlay.create_rectangle(0, pos, width, pos + cell_height, fill=bg, outline="")
            display = self.set(item, "power")
            try:
                value = float(display.removeprefix("≈ "))
            except ValueError:
                value = None
            mid = pos + cell_height / 2
            bold = value is not None
            color = MUTED
            if value is not None:
                rgb, opacity = power_style(value, ImageColor.getrgb(bg), glow=item not in chosen)
                color = rgb_hex(rgb)
                if opacity:
                    photo = draw_glowing_score(self.overlay, 7, mid, display, 10, rgb, opacity)
                    self.glow_photos.append(photo)
                    continue
            self.overlay.create_text(7, mid, text=display, fill=color, anchor="w",
                                     font=(FONT, 10, "bold" if bold else "normal"))


class Editor(tk.Toplevel):
    FIELDS = (("title", "曲名"), ("artist", "作者"), ("mode", "键型"),
              ("kind", "谱面类型"), ("level", "星级"), ("group", "类别"),
              ("score", "SCORE"), ("rate", "RATE (%)"), ("measured", "实测 DJ POWER"),
              ("dlc", "DLC 代号"))

    def __init__(self, owner, record, on_save):
        super().__init__(owner)
        self.transient(owner)
        self.grab_set()
        self.title("编辑谱面成绩")
        self.configure(padx=20, pady=16)
        themed(self, bg="surface")
        self.record, self.on_save = record, on_save
        self.values = {}
        self.cover = record.cover
        for index, (field, name) in enumerate(self.FIELDS):
            value = getattr(record, field)
            if field == "rate":
                value = "" if value is None else f"{value / 100:.2f}"
            var = tk.StringVar(value="" if value is None else str(value))
            self.values[field] = var
            label(self, name).grid(row=index, column=0, sticky="w", padx=(0, 15), pady=4)
            choices = {"mode": MODES, "kind": KINDS, "group": tuple(QUOTAS)}.get(field)
            if choices:
                widget = ttk.Combobox(self, textvariable=var, values=choices,
                                      state="readonly", width=33)
                if field in ("mode", "kind"):
                    widget.bind("<<ComboboxSelected>>", self.match)
            else:
                widget = ttk.Entry(self, textvariable=var, width=36)
                if field == "title":
                    widget.bind("<FocusOut>", self.match)
                    widget.bind("<Return>", self.match)
            widget.grid(row=index, column=1, columnspan=2, sticky="ew", pady=4)
        ttk.Button(self, text="匹配曲库", command=self.match).grid(row=10, column=0, pady=10)
        ttk.Button(self, text="自选封面", command=self.pick_cover).grid(row=10, column=1)
        ttk.Button(self, text="保存", style="Accent.TButton", command=self.save).grid(
            row=10, column=2, sticky="e")
        self.bind("<Escape>", lambda _: self.destroy())

    def match(self, event=None):
        title = self.values["title"].get().strip()
        artist = self.values["artist"].get().strip()
        catalog = self.master.catalog
        match = catalog.match(title, artist)
        if match:
            self.values["title"].set(match["name"])
            self.values["artist"].set(match["composer"])
            self.values["dlc"].set(match["dlcCode"])
            if not self.values["group"].get():
                self.values["group"].set("NEW" if match.get("newTab") else "BASIC")
            level = (match["patterns"].get(self.values["mode"].get(), {})
                     .get(self.values["kind"].get(), {}).get("level"))
            if level and (not self.values["level"].get()
                          or (event and isinstance(event.widget, ttk.Combobox))):
                self.values["level"].set(level)
            return level
        return None

    def pick_cover(self):
        path = filedialog.askopenfilename(parent=self, filetypes=[("图片", "*.png *.jpg *.jpeg *.webp")])
        if path:
            try:
                with Image.open(path) as image:
                    image.thumbnail((360, 360))
                    data = BytesIO()
                    image.convert("RGB").save(data, "JPEG", quality=88)
                self.cover = encode_asset(data.getvalue())
            except OSError as error:
                messagebox.showerror("无法读取封面", str(error), parent=self)

    def save(self):
        try:
            fields = {name: var.get().strip() for name, var in self.values.items()}
            fields["level"] = numeric(fields["level"], int) or self.match()
            fields["score"] = numeric(fields["score"], int)
            fields["rate"] = numeric(fields["rate"], lambda value: round(float(value) * 100))
            fields["measured"] = numeric(fields["measured"], float)
            if fields["measured"] != self.record.measured:
                fields["measured_level"] = fields["level"] if fields["measured"] is not None else None
            if fields["title"] != self.record.title:
                fields["song_id"] = ""
            row, _ = enrich(replace(self.record, cover=self.cover, **fields), self.master.catalog)
            self.on_save(row.validate())
        except (ValueError, OSError) as error:
            messagebox.showerror("请检查成绩", str(error), parent=self)
            return
        self.destroy()


class App(TkinterDnD.Tk):
    def __init__(self, data_dir=APP_DIR):
        super().__init__()
        self.data_dir = data_dir
        self.archive = Archive(data_dir / "archive.json")
        self.colors = interface_colors(self.archive.theme)
        self.check_images = []
        cached = data_dir / "catalog.json"
        dlc_source = data_dir / "dlcs.json"
        rows = json.loads(cached.read_text(encoding="utf-8")) if cached.exists() else []
        dlcs = json.loads(dlc_source.read_text(encoding="utf-8")) if dlc_source.exists() else []
        self.catalog = Catalog(rows, dlcs)
        self.messages = queue.Queue()
        self.reader = None
        self.busy = False
        self.b100_background = None
        self.b100_background_strength = 0.4
        self.rows = {}
        self.cover_photo = None
        self.cover_request = 0
        self.profile_contents = None
        self.title(APP_NAME)
        self.iconbitmap(default=str(Path(__file__).with_name("djmax-score-tool.ico")))
        self.geometry("1170x765")
        self.minsize(1000, 660)
        themed(self, bg="bg")
        self.mode = tk.StringVar(value="4B")
        self.primary_score = tk.StringVar(value=self.archive.primary_score)
        self.tab = tk.StringVar(value="BASIC")
        self.search = tk.StringVar()
        self.status = tk.StringVar(value=f"曲库 {len(self.catalog.by_id)} 首" if rows else "曲库尚未同步")
        self.setup_style()
        self.build()
        self.refresh()
        self.after(80, self.drain)
        self.bind("<Control-v>", self.paste)
        self.drop_target_register(DND_FILES)
        self.dnd_bind("<<Drop>>", lambda event: self.import_files(self.tk.splitlist(event.data)))

    def setup_style(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        bg, surface, inset, hover, accent, accent_hover, accent_ink, selected = (
            self.colors[role] for role in ("bg", "surface", "inset", "hover", "accent",
                                           "accent_hover", "accent_ink", "selected"))
        style.configure(".", font=(FONT, 10), background=surface, foreground=FG,
                        fieldbackground=inset, bordercolor=inset, focuscolor=accent)
        style.configure("TButton", padding=(11, 6), borderwidth=0, background=inset)
        style.map("TButton", background=[("active", hover), ("disabled", surface)],
                  foreground=[("disabled", MUTED)])
        style.configure("Accent.TButton", background=accent, foreground=accent_ink)
        style.map("Accent.TButton", background=[("active", accent_hover)])
        self.setup_checkbuttons(style)
        style.configure("TCheckbutton", background=surface, foreground=FG)
        style.map("TCheckbutton",
                  background=[("disabled", surface), ("pressed", selected), ("active", inset),
                              ("!disabled", surface)],
                  foreground=[("disabled", MUTED), ("!disabled", FG)])
        style.configure("Dlc.TCheckbutton", padding=(7, 5))
        style.configure("Export.Horizontal.TProgressbar", troughcolor=inset,
                        background=accent, bordercolor=bg, lightcolor=accent, darkcolor=accent)
        style.configure("Treeview", rowheight=32, background=surface, borderwidth=0,
                        fieldbackground=surface)
        style.map("Treeview", background=[("selected", selected)])
        style.configure("Treeview.Heading", foreground=MUTED, background=inset, padding=(7, 7))
        style.map("TCombobox", fieldbackground=[("readonly", inset)],
                  foreground=[("readonly", FG)], selectbackground=[("readonly", inset)])
        self.option_add("*TCombobox*Listbox.background", inset)
        self.option_add("*TCombobox*Listbox.foreground", FG)

    def setup_checkbuttons(self, style):
        size = round(self.winfo_fpixels("10p"))
        gap = max(4, size // 3)
        scale = 3
        states = ((False, False), (True, False), (False, True))
        for index, (checked, disabled) in enumerate(states):
            image = Image.new("RGBA", ((size + gap) * scale, size * scale))
            draw = ImageDraw.Draw(image)
            fill = self.colors["surface" if disabled else "accent" if checked else "inset"]
            border = "#566578" if disabled else self.colors["accent"] if checked else "#78899e"
            draw.rounded_rectangle((0, 0, size * scale - 1, size * scale - 1), radius=3 * scale,
                                   fill=fill, outline=border, width=scale)
            if checked:
                points = [(round(size * scale * x), round(size * scale * y))
                          for x, y in ((.22, .52), (.43, .71), (.76, .31))]
                draw.line(points, fill=self.colors["accent_ink"], width=2 * scale, joint="curve")
            icon = image.resize((size + gap, size), Image.Resampling.LANCZOS)
            if index < len(self.check_images):
                self.check_images[index].paste(icon)
            else:
                self.check_images.append(ImageTk.PhotoImage(icon, master=self))
        unchecked, checked, disabled = self.check_images
        if "Checkbutton.tick" not in style.element_names():
            style.element_create("Checkbutton.tick", "image", unchecked,
                                 ("disabled", disabled), ("selected", checked), sticky="")
        style.layout("TCheckbutton", [
            ("Checkbutton.padding", {"sticky": "nswe", "children": [
                ("Checkbutton.tick", {"side": "left", "sticky": "w"}),
                ("Checkbutton.focus", {"side": "left", "sticky": "w", "children": [
                    ("Checkbutton.label", {"sticky": "nswe"}),
                ]}),
            ]}),
        ])

    def build(self):
        header = themed(tk.Frame(self, padx=22, pady=15), bg="bg")
        header.pack(fill="x")
        header.columnconfigure(0, weight=1)
        brand = themed(tk.Frame(header), bg="bg")
        brand.grid(row=0, column=0, sticky="w")
        label(brand, APP_NAME, size=17, bg="bg", bold=True).pack(anchor="w")
        label(brand, "作者 Printz", MUTED, size=9, bg="bg").pack(anchor="w")
        actions = themed(tk.Frame(header), bg="bg")
        actions.grid(row=0, column=1, sticky="e")
        self.profile_button = ttk.Button(header, command=self.edit_profile, compound="left", width=0)
        self.profile_button.grid(row=0, column=2, sticky="e", padx=(10, 0))
        for text, action, style in (
            ("导入截图", self.pick_images, "Accent.TButton"),
            ("粘贴截图", self.paste, "TButton"), ("录入成绩", self.new_record, "TButton"),
            ("导出图片", self.export_image, "TButton"),
            ("档案工具", self.tools_menu, "TButton"),
        ):
            ttk.Button(actions, text=text, command=action, style=style, width=0).pack(
                side="right", padx=(6, 0))

        def reflow_header(_event=None):
            inline_width = brand.winfo_reqwidth() + actions.winfo_reqwidth() + self.profile_button.winfo_reqwidth() + 62
            row = int(header.winfo_width() < inline_width)
            if row != int(actions.grid_info()["row"]):
                actions.grid_configure(row=row, column=1 - row, columnspan=1 + 2 * row,
                                       pady=(8 * row, 0))

        header.bind("<Configure>", reflow_header)
        self.profile_button.bind("<Configure>", reflow_header)
        filters = themed(tk.Frame(self, padx=22), bg="bg")
        filters.pack(fill="x", pady=(0, 12))
        for variable, values, names in (
            (self.mode, MODES, MODES),
            (self.tab, ("BASIC", "NEW", "OUT"), ("BASIC 70", "NEW 30", "收藏")),
        ):
            for value, name in zip(values, names):
                button = tk.Radiobutton(filters, variable=variable, value=value, text=name,
                                        indicatoron=False, padx=13, pady=6, relief="flat",
                                        foreground=FG, activeforeground=FG, font=(FONT, 10),
                                        highlightthickness=0,
                                        command=self.change_mode if variable is self.mode else self.refresh)
                text_color = f"accent_{value}" if variable is self.mode else FG
                themed(button, background="inset", selectcolor="selected", fg=text_color,
                       activebackground="hover", activeforeground=text_color).pack(side="left", padx=(0, 5))
            themed(tk.Frame(filters, width=13), bg="bg").pack(side="left")
        ttk.Entry(filters, textvariable=self.search, width=23).pack(side="right")
        label(filters, "搜索", color=MUTED, bg="bg").pack(side="right", padx=7)
        self.search.trace_add("write", lambda *_: self.refresh())
        self.catalog_prompt = themed(tk.Frame(self, padx=22), bg="bg")
        ttk.Button(self.catalog_prompt, text="同步曲库", command=self.update_catalog).pack(side="right")
        label(self.catalog_prompt, "首次使用请同步曲库，以关联歌曲、获取封面并计算换算值。",
              MUTED, bg="bg").pack(side="left")
        body = self.body = themed(tk.Frame(self, padx=22), bg="bg")
        body.pack(fill="both", expand=True)
        side = themed(tk.Frame(body, width=298, padx=14, pady=14), bg="surface")
        side.pack(side="right", fill="y", padx=(12, 0))
        side.pack_propagate(False)
        left = themed(tk.Frame(body), bg="surface")
        left.pack(side="left", fill="both", expand=True)

        summary = themed(tk.Frame(left, padx=13, pady=10), bg="surface")
        summary.pack(fill="x")
        summary.columnconfigure(1, weight=1)
        summary_controls = themed(tk.Frame(summary), bg="surface")
        summary_controls.grid(row=0, column=0, sticky="w", padx=(0, 10))
        self.summary = label(summary_controls, color=MUTED)
        self.summary.pack(anchor="w")
        self.score_options = themed(tk.Frame(summary_controls), bg="surface")
        for value, title in (("converted", "换算后"), ("raw", "原始")):
            button = tk.Radiobutton(self.score_options, text=title, value=value, variable=self.primary_score,
                                    indicatoron=False, padx=8, pady=3, relief="flat",
                                    font=(FONT, 9), highlightthickness=0, command=self.change_primary_score)
            themed(button, background="inset", selectcolor="selected", fg=FG, activeforeground=FG,
                   activebackground="hover").pack(side="left", padx=(0, 4))
        self.summary_fonts = [
            (tkfont.Font(self, family=FONT, size=large, weight="bold"),
             tkfont.Font(self, family=FONT, size=small))
            for large, small in ((19, 10), (18, 9), (16, 8), (14, 7))
        ]
        large_font, small_font = self.summary_fonts[0]
        height = large_font.metrics("linespace") + small_font.metrics("linespace") + 4
        self.totals = themed(tk.Canvas(summary, width=1, height=height, borderwidth=0,
                                      highlightthickness=0), bg="surface")
        self.totals.grid(row=0, column=1, sticky="ew")
        self.summary_text = ("", "", "")
        self.totals.bind("<Configure>", self.draw_summary)
        columns = ("rank", "title", "artist", "chart", "score", "rate", "power")
        self.table = PowerTree(left, columns=columns, show="headings", selectmode="browse")
        for column, heading, width in zip(columns,
                ("#", "歌曲", "作者", "谱面", "SCORE", "RATE", "DJ POWER"),
                (42, 217, 115, 64, 81, 70, 105)):
            self.table.heading(column, text=heading, anchor="w")
            self.table.column(column, width=width, minwidth=40, stretch=column in ("title", "artist"))
        scrollbar = ttk.Scrollbar(left, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=lambda first, last: (
            scrollbar.set(first, last), self.table.schedule_colors()))
        scrollbar.pack(side="right", fill="y")
        self.table.pack(fill="both", expand=True)
        self.table.bind("<<TreeviewSelect>>", self.show_detail, add="+")
        self.table.bind("<Double-1>", lambda _: self.edit_selected())
        self.table.bind("<<PowerActivate>>", lambda _: self.edit_selected())
        self.table.bind("<Delete>", lambda _: self.delete_selected())

        side_tools = themed(tk.Frame(side), bg="surface")
        side_tools.pack(fill="x")
        self.forecast_panel = themed(tk.Frame(side_tools), bg="surface")
        label(self.forecast_panel, "冲榜门槛", size=15, bold=True).pack(fill="x")
        self.target = label(self.forecast_panel, color=MUTED)
        self.target.configure(wraplength=260, justify="left")
        self.target.pack(fill="x", pady=(5, 6))
        self.forecast = ttk.Treeview(self.forecast_panel, columns=("chart", "rate"), show="headings", height=4)
        for column, title in (("chart", "等级"), ("rate", "目标准度")):
            self.forecast.heading(column, text=title, anchor="w")
            self.forecast.column(column, width=128, minwidth=55)
        self.forecast.pack(fill="x")
        ttk.Button(self.forecast_panel, text="查看推荐谱面", command=self.suggestions).pack(
            fill="x", pady=(7, 10))
        self.favorite_panel = themed(tk.Frame(side_tools), bg="surface")
        label(self.favorite_panel, "收藏顺序", size=15, bold=True).pack(fill="x")
        self.favorite_hint = label(self.favorite_panel, color=MUTED)
        self.favorite_hint.configure(wraplength=260, justify="left")
        self.favorite_hint.pack(fill="x", pady=(5, 6))
        order_buttons = themed(tk.Frame(self.favorite_panel), bg="surface")
        order_buttons.pack(fill="x", pady=(0, 10))
        self.move_up = ttk.Button(order_buttons, text="↑ 上移", command=lambda: self.move_selected_favorite(-1))
        self.move_down = ttk.Button(order_buttons, text="↓ 下移", command=lambda: self.move_selected_favorite(1))
        self.move_up.pack(side="left", fill="x", expand=True, padx=(0, 5))
        self.move_down.pack(side="left", fill="x", expand=True)
        self.sort_favorite_button = ttk.Button(self.favorite_panel, text="按 DJ POWER 排序",
                                               command=self.sort_favorites)
        self.sort_favorite_button.pack(fill="x", pady=(0, 10))
        ttk.Separator(side).pack(fill="x", pady=(0, 9))
        self.detail = label(side, "选择一条成绩查看详情", color=MUTED)
        self.detail.configure(wraplength=261, justify="left")
        self.detail.pack(fill="x")
        self.jacket = label(side)
        self.jacket.pack(anchor="w", pady=6)
        details = themed(tk.Frame(side), bg="surface")
        details.pack(fill="x")
        for column, (text, command) in enumerate((
            ("编辑", self.edit_selected), ("删除", self.delete_selected), ("原图", self.show_original),
        )):
            details.columnconfigure(column, weight=1, uniform="details")
            ttk.Button(details, text=text, command=command, width=1).grid(
                row=0, column=column, sticky="ew", padx=(0, 5 if column < 2 else 0))
        self.footer = themed(tk.Frame(self), bg="bg")
        self.footer.pack(fill="x", padx=22, pady=10)
        status = label(self.footer, color=MUTED, bg="bg")
        status.configure(textvariable=self.status)
        status.pack(side="left", fill="x", expand=True)
        self.progress = ttk.Progressbar(self.footer, mode="determinate", length=190,
                                        style="Export.Horizontal.TProgressbar")

    def board(self, group=None):
        group = group or self.tab.get()
        if group == "OUT":
            group = "BASIC"
        return ranked(self.archive.records.values(), self.mode.get(), group)[:QUOTAS[group]]

    @staticmethod
    def power_text(record):
        if record.power is None:
            return "待核"
        return ("" if record.uses_measured_power else "≈ ") + f"{record.power:.4f}"

    def change_mode(self):
        self.apply_theme()
        self.refresh()

    def change_primary_score(self):
        try:
            self.archive.save_settings({**self.archive.settings(), "primary_score": self.primary_score.get()})
        except OSError as error:
            self.primary_score.set(self.archive.primary_score)
            messagebox.showerror("无法保存显示设置", str(error), parent=self)
            return
        self.refresh_summary()

    def refresh_summary(self, rows=None):
        mode, tab = self.mode.get(), self.tab.get()
        self.primary_score.set(self.archive.primary_score)
        if tab == "OUT":
            count = sum(row.mode == mode for row in self.archive.favorites.values()) if rows is None else len(rows)
            self.summary.configure(text=f"{mode}  ·  收藏  ·  {count} / {FAVORITE_LIMIT}")
            self.score_options.pack_forget()
            self.totals.grid_remove()
            return
        self.score_options.pack(anchor="w", pady=(5, 0))
        self.totals.grid()
        if rows is None:
            rows = self.board(tab)
        basic = rows if tab == "BASIC" else self.board("BASIC")
        new = rows if tab == "NEW" else self.board("NEW")
        limit = self.catalog.dj_class_limits.get(mode)
        self.summary_text = power_summary(basic, new, limit, self.archive.primary_score)
        self.summary.configure(text=f"{mode}  ·  {tab}  ·  {len(rows)} / {QUOTAS[tab]}")
        self.draw_summary()

    def draw_summary(self, _event=None):
        headline, prefix, secondary = self.summary_text
        canvas = self.totals
        canvas.delete("all")
        right = canvas.winfo_width() - 3
        if right <= 0:
            return
        for large_font, small_font in self.summary_fonts:
            headline_width = large_font.measure(headline)
            if max(headline_width + small_font.measure(prefix), small_font.measure(secondary)) <= right:
                break
        baseline = large_font.metrics("ascent") + 1
        if prefix:
            canvas.create_text(right - headline_width, baseline + small_font.metrics("descent"),
                               text=prefix, fill=MUTED, font=small_font, anchor="se")
        canvas.create_text(right, baseline + large_font.metrics("descent"),
                           text=headline, fill=self.colors["accent"], font=large_font, anchor="se")
        canvas.create_text(right, baseline + large_font.metrics("descent") + small_font.metrics("linespace") + 2,
                           text=secondary, fill=MUTED, font=small_font, anchor="se")

    def refresh_profile(self):
        profile = (self.archive.nickname, self.archive.avatar)
        if profile == self.profile_contents:
            return
        self.profile_contents = profile
        nickname, avatar = profile
        name = nickname or "设置头像与昵称"
        size = round(self.winfo_fpixels("21p"))
        picture = Image.new("RGBA", (size, size))
        try:
            avatar_data = base64.b64decode(avatar) if avatar else None
        except ValueError:
            avatar_data = None
        thumbnail(picture, (0, 0, size, size // 5), avatar_data, nickname[:2] or "DJ")
        self.profile_photo = ImageTk.PhotoImage(picture, master=self)
        if len(name) > 14:
            name = name[:13] + "…"
        self.profile_button.configure(text=f"  {name}", image=self.profile_photo)

    def refresh(self):
        mode, tab = self.mode.get(), self.tab.get()
        self.refresh_profile()
        if self.catalog.by_id:
            self.catalog_prompt.pack_forget()
        else:
            self.catalog_prompt.pack(fill="x", before=self.body, pady=(0, 9))
        rows = ([r for r in self.archive.favorites.values() if r.mode == mode]
                if tab == "OUT" else self.board())
        self.refresh_summary(rows)
        self.rows.clear()
        self.table.delete(*self.table.get_children())
        query = self.search.get().strip().casefold()
        for index, record in enumerate(rows, 1):
            if query not in " ".join((record.title, record.artist, record.dlc, record.kind,
                                     record.kind + str(record.level))).casefold():
                continue
            item = self.table.insert("", "end", values=(
                index, record.title, record.artist,
                f"{record.kind} {record.level}", record.score if record.score is not None else "",
                format_rate(record.effective_rate), self.power_text(record)))
            self.rows[item] = record
        if tab == "OUT":
            self.forecast_panel.pack_forget()
            self.favorite_panel.pack(fill="x")
        else:
            self.favorite_panel.pack_forget()
            self.forecast_panel.pack(fill="x")
            self.render_forecast()
        self.show_detail()
        self.table.schedule_colors()

    def update_favorite_actions(self):
        selection = self.table.selection()
        searching = bool(self.search.get().strip())
        position = self.table.index(selection[0]) if selection else -1
        self.move_up.state(["!disabled" if not searching and position > 0 else "disabled"])
        self.move_down.state(["!disabled" if not searching and 0 <= position < len(self.rows) - 1
                              else "disabled"])
        self.sort_favorite_button.state(["!disabled" if not searching and len(self.rows) > 1 else "disabled"])
        self.favorite_hint.configure(text="清除搜索后可调整收藏顺序。" if searching else
                                     "调整当前键位的收藏顺序，TOP 100 会沿用此顺序。")

    def sort_favorites(self):
        if self.tab.get() != "OUT" or self.search.get().strip():
            return
        mode = self.mode.get()
        try:
            if not self.archive.sort_favorites(mode):
                self.status.set(f"{mode} 收藏已按 DJ POWER 排序。")
                return
        except OSError as error:
            messagebox.showerror("无法保存收藏顺序", str(error), parent=self)
            return
        items = {row.key: item for item, row in self.rows.items()}
        for index, row in enumerate(r for r in self.archive.favorites.values() if r.mode == mode):
            item = items[row.key]
            self.table.move(item, "", index)
            self.table.set(item, "rank", index + 1)
        selection = self.table.selection()
        if selection:
            self.table.see(selection[0])
        self.table.schedule_colors()
        self.update_favorite_actions()
        self.status.set(f"已按 DJ POWER 从高到低排列 {mode} 收藏，可在档案工具中撤销。")

    def move_selected_favorite(self, offset):
        selection = self.table.selection()
        if self.tab.get() != "OUT" or self.search.get().strip() or not selection:
            return
        item = selection[0]
        row = self.rows[item]
        try:
            if not self.archive.move_favorite(row.key, offset):
                return
        except OSError as error:
            messagebox.showerror("无法保存收藏顺序", str(error), parent=self)
            return
        position = self.table.index(item)
        target = position + offset
        neighbor = self.table.get_children()[target]
        self.table.move(item, "", target)
        self.table.set(item, "rank", target + 1)
        self.table.set(neighbor, "rank", position + 1)
        self.table.see(item)
        self.table.schedule_colors()
        self.update_favorite_actions()
        self.status.set(f"已将「{row.title}」移至收藏第 {target + 1} 位。")

    def target_power(self, group):
        board = self.board(group)
        if len(board) != QUOTAS[group]:
            return None
        return board[-1].power

    def render_forecast(self):
        group = self.tab.get()
        group = group if group in QUOTAS else "BASIC"
        target = self.target_power(group)
        self.forecast.delete(*self.forecast.get_children())
        if target is None:
            self.target.configure(text=f"{group} 尚有空位。收满 {QUOTAS[group]} 张谱面后显示入榜门槛。")
            return
        last = self.board(group)[-1]
        self.target.configure(text=f"新谱面需超过 {self.power_text(last)} DJ POWER。目标准度为估算值。")
        levels = [("NM", level) for level in range(1, 16)] + [("SC", level) for level in range(1, 16)]
        levels.sort(key=lambda item: chart_cap(*item))
        used = set()
        for kind, level in levels:
            cap = chart_cap(kind, level)
            if cap in used:
                continue
            rate = minimum_rate(kind, level, target)
            if rate is not None:
                used.add(cap)
                name = f"SC{level}" if kind == "SC" else f"普通 {level}★"
                if kind != "SC" and level in (12, 13, 14, 15):
                    name = f"{level}★ / SC{(level - 11) * 2}"
                self.forecast.insert("", "end", values=(name, format_rate(rate)))
            if len(used) == 4:
                break

    def selected(self):
        items = self.table.selection()
        return self.rows.get(items[0]) if items else None

    def show_detail(self, _event=None):
        if self.tab.get() == "OUT":
            self.update_favorite_actions()
        self.cover_request += 1
        token = self.cover_request
        self.jacket.configure(image="", text="")
        record = self.selected()
        if not record:
            self.detail.configure(text="选择一条成绩查看详情")
            return
        text = f"{record.title}\n{record.artist}  ·  {record.dlc or record.group}"
        if record.power is None:
            text += "\n填写当前等级的实测 DJ POWER、准度或分数后可计入榜单。"
        if record.song_id in self.catalog.by_id:
            text += f"\n曲库编号 {record.song_id}"
        if record.measured is not None and not record.uses_measured_power:
            text += f"\n旧等级 {record.kind}{record.measured_level} 实测 {record.measured:.4f}"
        if record.original_group != record.group:
            text += f"\n截图类别 {record.original_group} → 当前 {record.group}"
        self.detail.configure(text=text)
        if record.cover or record.song_id.isdecimal():
            self.jacket.configure(text="正在加载封面…")

            def load():
                try:
                    return token, self.get_cover(record)
                except (OSError, ValueError):
                    return token, None

            self.run_worker("cover", load)
        else:
            self.jacket.configure(text="暂无封面")

    def get_cover(self, record):
        if record.cover:
            return base64.b64decode(record.cover)
        if not record.song_id.isdecimal():
            return None
        path = self.data_dir / "jackets" / (record.song_id + ".jpg")
        if path.is_file():
            return path.read_bytes()
        url = f"https://v-archive.net/s3/images/jackets/{record.song_id}.jpg"
        try:
            with urllib.request.urlopen(url, timeout=6) as stream:
                data = stream.read(1024 * 1024 + 1)
        except OSError:
            return path.read_bytes() if path.exists() else None
        if len(data) > 1024 * 1024:
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return data

    def show_cover(self, token, data):
        if token != self.cover_request:
            return
        self.jacket.configure(text="暂无封面")
        if data:
            with Image.open(BytesIO(data)) as image:
                thumb = ImageOps.fit(image.convert("RGB"), (83, 83))
            self.cover_photo = ImageTk.PhotoImage(thumb)
            self.jacket.configure(image=self.cover_photo, text="")

    def show_original(self):
        record = self.selected()
        if not record or not record.original_image:
            self.status.set("这条成绩没有保留原图。")
            return
        dialog = tk.Toplevel(self)
        dialog.title(record.title)
        with Image.open(BytesIO(base64.b64decode(record.original_image))) as image:
            image.thumbnail((1050, 630))
            dialog.photo = ImageTk.PhotoImage(image)
        themed(tk.Label(dialog, image=dialog.photo), bg="surface").pack()

    def suggestions(self):
        mode = self.mode.get()
        group = self.tab.get() if self.tab.get() in QUOTAS else "BASIC"
        target = self.target_power(group)
        if target is None:
            messagebox.showinfo("推荐谱面", "当前榜单收满后，可按末位 DJ POWER 查找推荐谱面。", parent=self)
            return
        dialog = tk.Toplevel(self)
        dialog.title(f"{mode} {group} 推荐谱面（估算）")
        dialog.geometry("800x490")
        dialog.configure(padx=12, pady=12)
        themed(dialog, bg="surface")
        owned = tk.BooleanVar(value=bool(self.archive.owned_dlc))
        ttk.Checkbutton(dialog, text="仅显示我拥有的 DLC", variable=owned,
                        command=lambda: fill()).pack(anchor="w")
        table = ttk.Treeview(dialog, columns=("title", "dlc", "chart", "rate", "goal"), show="headings")
        for column, name, size in (("title", "歌曲", 323), ("dlc", "DLC", 75),
                                   ("chart", "谱面", 80), ("rate", "目标准度", 100),
                                   ("goal", "目标", 117)):
            table.heading(column, text=name, anchor="w")
            table.column(column, width=size, anchor="w")
        table.pack(fill="both", expand=True, pady=8)
        ttk.Button(dialog, text="设置已拥有的 DLC",
                   command=lambda: self.set_dlc(fill)).pack(anchor="e")
        in_board = {r.key for r in self.board(group)}

        def fill():
            table.delete(*table.get_children())
            values = []
            cache = {}
            for song_id, song in self.catalog.by_id.items():
                if ("NEW" if song.get("newTab") else "BASIC") != group:
                    continue
                if owned.get() and song["dlcCode"] not in self.archive.owned_dlc:
                    continue
                for kind, chart in song["patterns"].get(mode, {}).items():
                    level = chart["level"]
                    previous = self.archive.records.get((song_id, mode, kind))
                    on_board = (song_id, mode, kind) in in_board
                    threshold = previous.power if on_board else target
                    key = kind, level, threshold, (
                        (previous.effective_rate or 8999) + 1 if previous else 9000)
                    if key not in cache:
                        cache[key] = minimum_rate(*key)
                    rate = cache[key]
                    if rate is not None:
                        values.append((level, rate, song["name"], song["dlcCode"], kind, on_board))
            for level, rate, title, dlc, kind, existing in sorted(values):
                table.insert("", "end", values=(title, dlc, f"{kind} {level}", format_rate(rate),
                                                "刷新榜内纪录" if existing else "新谱面上榜"))

        fill()

    def set_dlc(self, callback):
        dialog = tk.Toplevel(self)
        dialog.title("已拥有的 DLC")
        dialog.configure(padx=15, pady=15)
        themed(dialog, bg="surface")
        checks = {}
        packs = self.catalog.dlc_by_release()
        columns = 4
        for index, (code, released) in enumerate(packs):
            checks[code] = tk.BooleanVar(value=code in self.archive.owned_dlc)
            title = f"{code}  {released}" if released else code
            ttk.Checkbutton(dialog, text=title, variable=checks[code], style="Dlc.TCheckbutton").grid(
                row=index // columns, column=index % columns, sticky="ew", padx=4, pady=2)

        def save():
            owned = [code for code, variable in checks.items() if variable.get()]
            try:
                self.archive.save_settings({**self.archive.settings(), "owned_dlc": owned})
            except OSError as error:
                messagebox.showerror("无法保存 DLC 设置", str(error), parent=dialog)
                return
            callback()
            dialog.destroy()

        ttk.Button(dialog, text="保存", command=save).grid(
            row=(len(packs) + columns - 1) // columns, column=0, sticky="w", pady=(8, 0))

    def run_worker(self, operation, action):
        def run():
            try:
                self.messages.put((operation, action(), None))
            except Exception as error:
                self.messages.put((operation, None, error))
        threading.Thread(target=run, daemon=True).start()

    def begin_progress(self, status):
        self.busy = True
        self.status.set(status)
        self.progress.configure(value=0)
        self.progress.pack(side="right", padx=(12, 0))

    def report_progress(self, fraction, status):
        self.messages.put(("progress", (fraction, status), None))

    def drain(self):
        try:
            while True:
                operation, result, error = self.messages.get_nowait()
                if operation == "progress":
                    fraction, status = result
                    self.progress.configure(value=round(fraction * 100))
                    self.status.set(status)
                    continue
                if operation == "cover":
                    if error is None:
                        try:
                            self.show_cover(*result)
                        except OSError:
                            pass
                    continue
                self.busy = False
                self.progress.pack_forget()
                if error:
                    if operation == "catalog":
                        self.status.set("曲库同步失败，可重试。")
                        messagebox.showerror("曲库同步失败", f"请检查网络连接后重试。\n\n{error}", parent=self)
                    else:
                        self.status.set(str(error))
                        messagebox.showerror("操作未完成", str(error), parent=self)
                elif operation == "import":
                    self.open_preview(*result)
                elif operation == "export_image":
                    self.status.set(f"已导出图片 · {result.name}")
                elif operation == "catalog":
                    added, levels = result.changes_from(self.catalog)
                    try:
                        changed = self.archive.sync_catalog(result)
                    except OSError as sync_error:
                        self.status.set("曲库已下载，档案更新失败，可再点同步重试。")
                        messagebox.showerror("档案更新失败", str(sync_error), parent=self)
                        continue
                    self.catalog = result
                    self.refresh()
                    self.status.set(f"曲库已同步 · {len(result.by_id)} 首 · 新增 {added} 首 · "
                                    f"调整 {levels} 张谱面 · 更新 {changed} 条档案")
        except queue.Empty:
            pass
        finally:
            self.after(80, self.drain)

    def new_record(self):
        group = self.tab.get()
        Editor(self, Record(mode=self.mode.get(), group=group if group in QUOTAS else "BASIC"),
               lambda row: self.save_record(row, favorite=group == "OUT"))

    def edit_selected(self):
        row = self.selected()
        if row:
            favorite = self.tab.get() == "OUT"
            Editor(self, row, lambda updated: self.save_record(updated, row.key, favorite))

    def save_record(self, row, key=None, favorite=False):
        self.archive.apply([row], remove=key if row.key != key else None, overwrite=True, favorite=favorite)
        self.refresh()
        self.status.set(f"已保存 {row.title}")

    def delete_selected(self):
        row = self.selected()
        if row and messagebox.askyesno("删除成绩", f"删除「{row.title}」的 {row.mode} {row.kind} 成绩？",
                                       parent=self):
            self.archive.apply([], remove=row.key, favorite=self.tab.get() == "OUT")
            self.refresh()
            self.status.set("已删除成绩，可在档案工具中撤销。")

    def pick_images(self):
        paths = filedialog.askopenfilenames(parent=self, filetypes=[("截图", "*.png *.jpg *.jpeg")])
        self.import_files(paths)

    def paste(self, _event=None):
        if _event is not None and _event.widget.winfo_class() in ("TEntry", "Entry", "TCombobox"):
            return
        content = ImageGrab.grabclipboard()
        if isinstance(content, Image.Image):
            buffer = BytesIO()
            content.save(buffer, "PNG")
            self.recognize([("剪贴板截图", buffer.getvalue())])
        elif isinstance(content, list):
            self.import_files(content)
        else:
            self.status.set("剪贴板中没有截图。")
        return "break"

    def import_files(self, paths):
        items = [Path(path) for path in paths if Path(path).suffix.lower() in (".png", ".jpg", ".jpeg")]
        if items:
            self.recognize(items)

    def recognize(self, inputs, layout="auto", favorite=None):
        if self.busy:
            self.status.set("当前批次仍在处理。")
            return
        count = len(inputs)
        self.begin_progress(f"正在本机识别 {count} 张截图…")
        keep = self.archive.keep_images
        catalog = self.catalog
        if favorite is None:
            favorite = self.tab.get() == "OUT"

        def work():
            if self.reader is None:
                self.reader = ScreenshotReader()
            drafts, errors = [], []
            for index, item in enumerate(inputs):
                def report(fraction, stage):
                    self.report_progress((index + fraction) / count, f"截图 {index + 1}/{count} · {stage}")

                try:
                    name, data = (item.name, item.read_bytes()) if isinstance(item, Path) else item
                    entries = self.reader.read(data, catalog, keep_image=keep, layout=layout,
                                               progress=report)
                    if not entries:
                        raise ValueError("未读到成绩")
                    drafts.extend(entries)
                except (ValueError, OSError) as error:
                    errors.append(f"{item.name if isinstance(item, Path) else item[0]} · {error}")
                report(1, "处理完毕")
            return drafts, errors, inputs, favorite

        self.run_worker("import", work)

    def open_preview(self, drafts, errors, inputs, favorite=False):
        self.status.set(f"已识别 {len(drafts)} 条候选成绩")
        if favorite:
            Preview(self, drafts, errors, inputs, favorite=True)
            return
        projected = dict(self.archive.records)
        for draft in drafts:
            row = draft.record
            if (row.song_id and row.mode in MODES and row.kind and row.group in QUOTAS
                    and row.power is not None):
                previous = projected.get(row.key)
                if previous is None or Archive.is_better(row, previous):
                    projected[row.key] = row
        boards = {(mode, group): ranked(projected.values(), mode, group)[:QUOTAS[group]]
                  for mode in MODES for group in QUOTAS}
        for draft in drafts:
            row = draft.record
            top = boards.get((row.mode, row.group), [])
            if row.song_id and row.kind and row.power is not None and row.key not in {r.key for r in top}:
                draft.chosen = False
                draft.note = (draft.note + " · " if draft.note else "") + "低于当前入榜门槛，可勾选保存"
        Preview(self, drafts, errors, inputs)

    def tools_menu(self):
        menu = tk.Menu(self, tearoff=False)
        for title, action in (
            ("撤销上次档案变更", self.undo),
            ("同步曲库", self.update_catalog),
            ("修复曲名和重复成绩", self.repair_names),
            ("界面配色…", self.edit_theme),
            ("查看 DJ POWER 数字配色", self.show_palette),
            (("关闭" if self.archive.keep_images else "开启") + "原图保留（仅新导入）",
             self.toggle_images),
            ("备份档案（JSON）…", self.backup), ("恢复备份（JSON）…", self.restore),
            ("导出成绩（CSV）…", self.export_csv),
            ("清除成绩与设置…", self.clear_archive),
        ):
            menu.add_command(label=title, command=action)
        menu.tk_popup(self.winfo_pointerx(), self.winfo_pointery())

    def apply_theme(self):
        self.colors = interface_colors(self.archive.theme, self.mode.get())
        self.setup_style()
        pending = [self]
        while pending:
            widget = pending.pop()
            roles = getattr(widget, "theme_roles", None)
            if roles is not None:
                themed(widget, **roles)
            pending.extend(widget.winfo_children())
        self.table.schedule_colors()

    def edit_theme(self):
        dialog = tk.Toplevel(self)
        dialog.title("界面配色")
        dialog.transient(self)
        dialog.grab_set()
        dialog.configure(padx=16, pady=14)
        themed(dialog, bg="surface")
        choice = dict(self.archive.theme)
        swatches = {}

        def update():
            colors = interface_colors(choice, self.mode.get())
            for role, swatch in swatches.items():
                swatch.configure(bg=colors["bg" if role == "background" else f"accent_{role}"],
                                 text=choice[role],
                                 fg="#ffffff" if role == "background" else colors["accent_ink"])

        def pick(role):
            _, color = colorchooser.askcolor(color=choice[role], parent=dialog,
                                             title="选择背景色" if role == "background" else f"选择 {role} 强调色")
            if color:
                choice[role] = color
                update()

        def reset():
            choice.update(DEFAULT_THEME)
            update()

        def save():
            try:
                self.archive.save_settings({**self.archive.settings(), "theme": choice})
            except OSError as error:
                messagebox.showerror("无法保存配色", str(error), parent=dialog)
                return
            self.apply_theme()
            self.status.set("已保存界面配色。")
            dialog.destroy()

        roles = (("background", "背景色"), *((mode, f"{mode} 强调色") for mode in MODES))
        for row, (role, title) in enumerate(roles):
            label(dialog, title).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=5)
            swatches[role] = tk.Label(dialog, width=9, padx=7, pady=5, font=(FONT, 10))
            swatches[role].grid(row=row, column=1, sticky="ew", padx=(0, 10))
            ttk.Button(dialog, text="选择颜色", command=lambda role=role: pick(role)).grid(
                row=row, column=2, sticky="ew")
        label(dialog, "预览色块会自动调整明暗，以便阅读。", MUTED).grid(
            row=len(roles), column=0, columnspan=3, sticky="w", pady=(5, 12))
        ttk.Button(dialog, text="恢复默认", command=reset).grid(row=len(roles) + 1, column=0, sticky="w")
        ttk.Button(dialog, text="应用", command=save, style="Accent.TButton").grid(
            row=len(roles) + 1, column=2, sticky="e")
        update()

    def clear_archive(self):
        if self.busy:
            self.status.set("请等待当前操作完成。")
            return
        dialog = tk.Toplevel(self)
        dialog.title("清除成绩与设置")
        dialog.transient(self)
        dialog.grab_set()
        dialog.configure(padx=16, pady=14)
        themed(dialog, bg="surface")
        groups = {"BASIC": "BASIC", "NEW": "NEW", "OUT": "收藏"}
        counts = Counter((row.mode, row.group) for row in self.archive.records.values())
        counts.update((row.mode, "OUT") for row in self.archive.favorites.values())
        checks = {}
        reset = tk.BooleanVar(value=False)

        def update_selection():
            count = sum(counts[key] for key, check in checks.items() if check.get())
            selected_count.set(f"已选 {count} 条")
            clear_button.state(["!disabled" if count or reset.get() else "disabled"])

        label(dialog, "勾选要清除的档案。条数包含该分类中已保存的全部成绩。", MUTED).grid(
            row=0, column=0, columnspan=4, sticky="w", pady=(0, 10))
        for column, title in enumerate(groups.values(), 1):
            dialog.columnconfigure(column, weight=1, uniform="clear")
            label(dialog, title, bold=True).grid(row=1, column=column, sticky="w", padx=8)
        for row, mode in enumerate(MODES, 2):
            label(dialog, mode, bold=True).grid(row=row, column=0, sticky="w", padx=(0, 12))
            for column, group in enumerate(groups, 1):
                key = mode, group
                checks[key] = tk.BooleanVar(value=False)
                button = ttk.Checkbutton(dialog, text=f"{counts[key]} 条", variable=checks[key],
                                         command=update_selection)
                button.grid(row=row, column=column, sticky="w", padx=8, pady=4)
                if counts[key] == 0:
                    button.state(["disabled"])

        def select_all(value):
            for key, check in checks.items():
                check.set(value and counts[key] > 0)
            update_selection()

        def clear():
            selected = {key for key, check in checks.items() if check.get()}
            reset_settings = reset.get()
            items = [f"{mode} {'、'.join(groups[group] for group in groups if (mode, group) in selected)}"
                     for mode in MODES if any((mode, group) in selected for group in groups)]
            actions = []
            if items:
                actions.append(f"清除 {sum(counts[key] for key in selected)} 条记录（{' / '.join(items)}）")
            if reset_settings:
                actions.append("恢复所有设置为默认值")
            if not actions or not messagebox.askyesno(
                    "确认清除", "\n".join(actions) + "\n\n可撤销本次清除的成绩和已保存的设置。继续吗？",
                    parent=dialog, default=messagebox.NO):
                return
            try:
                removed = self.archive.clear(selected, reset_settings=reset_settings)
            except OSError as error:
                messagebox.showerror("无法清除档案", str(error), parent=dialog)
                return
            dialog.destroy()
            if reset_settings:
                self.b100_background = None
                self.b100_background_strength = 0.4
                self.apply_theme()
            self.refresh()
            result = []
            if removed:
                result.append(f"已清除 {removed} 条记录")
            if reset_settings:
                result.append("已恢复默认设置")
            self.status.set(" · ".join(result))

        row = 2 + len(MODES)
        toolbar = themed(tk.Frame(dialog), bg="surface")
        toolbar.grid(row=row, column=0, columnspan=4, sticky="ew", pady=(6, 12))
        ttk.Button(toolbar, text="全选成绩", command=lambda: select_all(True)).pack(side="left")
        ttk.Button(toolbar, text="取消全选", command=lambda: select_all(False)).pack(side="left", padx=6)
        selected_count = tk.StringVar()
        count_label = label(toolbar, color=MUTED)
        count_label.configure(textvariable=selected_count)
        count_label.pack(side="right")
        ttk.Separator(dialog).grid(row=row + 1, column=0, columnspan=4, sticky="ew")
        ttk.Checkbutton(dialog, text="恢复所有设置为默认值", variable=reset,
                        command=update_selection).grid(row=row + 2, column=0, columnspan=4,
                                                       sticky="w", pady=(10, 4))
        label(dialog, "包括界面配色、头像与昵称、已拥有的 DLC、原图保留和导出背景。", MUTED).grid(
            row=row + 3, column=0, columnspan=4, sticky="w")
        ttk.Button(dialog, text="取消", command=dialog.destroy).grid(
            row=row + 4, column=2, sticky="e", pady=(12, 0), padx=(0, 6))
        clear_button = ttk.Button(dialog, text="清除所选…", command=clear, style="Accent.TButton")
        clear_button.grid(row=row + 4, column=3, sticky="e", pady=(12, 0))
        update_selection()

    def repair_names(self):
        repaired, corrected, merged = self.archive.plan_catalog_repair(self.catalog)
        favorites, favorite_corrected, favorite_merged = self.archive.plan_catalog_repair(
            self.catalog, self.archive.favorites)
        corrected += favorite_corrected
        merged += favorite_merged
        if not corrected and not merged:
            messagebox.showinfo("修复曲名和重复成绩", "没有找到可自动修复的曲名或重复成绩。", parent=self)
            return
        if not messagebox.askyesno(
                "修复曲名和重复成绩",
                f"将校正 {corrected} 条档案，并合并 {merged} 条重复成绩。"
                "每张谱面保留最佳成绩，可撤销本次修复。继续吗？", parent=self):
            return
        try:
            self.archive.commit(repaired, self.archive.records, favorites=favorites)
        except OSError as error:
            messagebox.showerror("档案保存失败", str(error), parent=self)
            return
        self.refresh()
        self.status.set(f"已校正 {corrected} 条档案 · 合并 {merged} 条重复成绩")

    def edit_profile(self):
        dialog = tk.Toplevel(self)
        dialog.title("头像与昵称")
        dialog.transient(self)
        dialog.configure(padx=16, pady=14)
        themed(dialog, bg="surface")
        nickname = tk.StringVar(value=self.archive.nickname)
        avatar = self.archive.avatar
        portrait = label(dialog, "未设置头像", color=MUTED)
        portrait.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 10))
        label(dialog, "昵称").grid(row=1, column=0, sticky="w", padx=(0, 12))
        ttk.Entry(dialog, textvariable=nickname, width=34).grid(row=1, column=1, sticky="ew")

        def display():
            portrait.configure(image="", text="未设置头像")
            if avatar:
                with Image.open(BytesIO(base64.b64decode(avatar))) as image:
                    dialog.photo = ImageTk.PhotoImage(ImageOps.fit(image, (88, 88)))
                portrait.configure(image=dialog.photo, text="")

        def pick():
            nonlocal avatar
            path = filedialog.askopenfilename(parent=dialog, filetypes=[("头像", "*.png *.jpg *.jpeg *.webp")])
            if path:
                try:
                    with Image.open(path) as image:
                        cropped = ImageOps.fit(ImageOps.exif_transpose(image).convert("RGB"), (256, 256))
                    buffer = BytesIO()
                    cropped.save(buffer, "JPEG", quality=92)
                    avatar = encode_asset(buffer.getvalue())
                    display()
                except (OSError, ValueError) as error:
                    messagebox.showerror("无法读取头像", str(error), parent=dialog)

        def clear():
            nonlocal avatar
            avatar = ""
            display()

        def save():
            try:
                self.archive.save_profile(nickname.get().strip(), avatar)
            except OSError as error:
                messagebox.showerror("无法保存档案", str(error), parent=dialog)
                return
            self.refresh_profile()
            self.status.set("已保存头像和昵称。")
            dialog.destroy()

        tools = themed(tk.Frame(dialog), bg="surface")
        tools.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(tools, text="选择头像", command=pick).pack(side="left")
        ttk.Button(tools, text="移除头像", command=clear).pack(side="left", padx=6)
        ttk.Button(tools, text="保存", command=save, style="Accent.TButton").pack(side="right")
        display()

    def export_image(self):
        if self.busy:
            self.status.set("请等待当前操作完成。")
            return
        dialog = tk.Toplevel(self)
        dialog.title("导出图片")
        dialog.transient(self)
        dialog.configure(padx=18, pady=14)
        themed(dialog, bg="surface")
        layout = tk.StringVar(value=TOP100_TITLE)
        mode = tk.StringVar(value=self.mode.get())
        empty = tk.BooleanVar()
        background = self.b100_background
        background_name = tk.StringVar(value=background.name if background else "默认背景")
        strength = tk.DoubleVar(value=self.b100_background_strength)
        label(dialog, "格式").grid(row=0, column=0, sticky="w", padx=(0, 10), pady=(0, 6))
        ttk.Combobox(dialog, textvariable=layout, values=(TOP100_TITLE, TOP10_TITLE), state="readonly").grid(
            row=0, column=1, sticky="ew", pady=(0, 6))
        label(dialog, "键位").grid(row=1, column=0, sticky="w", padx=(0, 10))
        mode_picker = ttk.Combobox(dialog, textvariable=mode, values=MODES, state="readonly")
        mode_picker.grid(row=1, column=1, sticky="ew")
        all_modes = label(dialog, "4B、5B、6B、8B", MUTED)
        all_modes.grid(row=1, column=1, sticky="w")
        empty_option = ttk.Checkbutton(dialog, text="显示 BASIC / NEW 的全部空位", variable=empty)
        empty_option.grid(row=2, column=0, columnspan=2, sticky="w", pady=(8, 2))
        display = label(dialog, color=MUTED)
        display.grid(row=3, column=0, columnspan=2, sticky="w", pady=(4, 0))

        def update_export_options(*_):
            if layout.get() == TOP100_TITLE:
                empty_option.grid()
                all_modes.grid_remove()
                mode_picker.grid()
                limits_available = mode.get() in self.catalog.dj_class_limits
            else:
                empty_option.grid_remove()
                mode_picker.grid_remove()
                all_modes.grid()
                limits_available = bool(self.catalog.dj_class_limits)
            converted = self.archive.primary_score == "converted" and limits_available
            display.configure(text=f"主要显示 · {'换算后' if converted else '原始'}（跟随主页）")

        layout.trace_add("write", update_export_options)
        mode.trace_add("write", update_export_options)
        update_export_options()
        background_options = themed(tk.Frame(dialog), bg="surface")
        background_options.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(10, 4))

        def choose_background():
            nonlocal background
            path = filedialog.askopenfilename(parent=dialog,
                                               filetypes=[("背景图片", "*.png *.jpg *.jpeg *.webp")])
            if path:
                background = Path(path)
                background_name.set(background.name)

        def clear_background():
            nonlocal background
            background = None
            background_name.set("默认背景")

        ttk.Button(background_options, text="选择背景图", command=choose_background).pack(side="left")
        ttk.Button(background_options, text="恢复默认", command=clear_background).pack(side="left", padx=6)
        background_label = label(dialog, color=MUTED)
        background_label.configure(textvariable=background_name, wraplength=265)
        background_label.grid(row=5, column=0, columnspan=2, sticky="w")
        label(dialog, "背景强度").grid(row=6, column=0, sticky="w", pady=6)
        slider = tk.Scale(dialog, variable=strength, from_=0.0, to=1.0, resolution=0.1, digits=2,
                          orient="horizontal", length=160, fg=FG, highlightthickness=0,
                          borderwidth=0, font=(FONT, 10))
        themed(slider, bg="surface", troughcolor="inset", activebackground="accent").grid(
            row=6, column=1, sticky="ew")

        def save():
            if self.busy:
                return
            selected_layout = layout.get()
            selected = mode.get() if selected_layout == TOP100_TITLE else None
            filename = export_filename(self.archive.nickname, selected)
            path = filedialog.asksaveasfilename(parent=dialog, defaultextension=".png",
                                                initialfile=filename,
                                                filetypes=[("PNG 图片", "*.png")])
            if path:
                self.b100_background = background
                self.b100_background_strength = strength.get()
                self.render_export(Path(path), selected, empty.get(), background, strength.get(), selected_layout)
                dialog.destroy()

        ttk.Button(dialog, text="保存 PNG", style="Accent.TButton", command=save).grid(
            row=7, column=1, sticky="e", pady=(8, 0))

    def render_export(self, path, mode, empty, background=None, background_strength=0.4, layout=TOP100_TITLE):
        modes = MODES if layout == TOP10_TITLE else (mode,)
        boards = {key: tuple(ranked(self.archive.records.values(), key, group)[:QUOTAS[group]]
                             for group in QUOTAS)
                  for key in modes}
        nickname, avatar = self.archive.nickname, self.archive.avatar
        limits = self.catalog.dj_class_limits
        primary = self.archive.primary_score
        accents = {key: self.colors[f"accent_{key}"] for key in modes}
        image_header = {}
        if layout == TOP10_TITLE:
            title = TOP10_TITLE
            sections = top10_sections(boards, accents, limits, primary)
        else:
            title = f"{TOP100_TITLE} · {mode}"
            basic, new = boards[mode]
            favorites = [r for r in self.archive.favorites.values() if r.mode == mode]
            sections = b100_sections(basic, new, favorites, accents[mode], empty)
            totals = power_summary(basic, new, limits.get(mode), primary)
            image_header = {"accent": accents[mode], "totals": totals}
        entries = [row for section in sections for row in section.entries]
        self.begin_progress(f"正在准备 {title}…")

        def work():
            songs = {}
            for row in entries:
                songs.setdefault((row.song_id, row.cover), row)

            def cover(row):
                try:
                    return self.get_cover(row)
                except (OSError, ValueError):
                    return None

            assets = {}
            with ThreadPoolExecutor(max_workers=6) as pool:
                lookups = {pool.submit(cover, row): key for key, row in songs.items()}
                for completed, future in enumerate(as_completed(lookups), 1):
                    assets[lookups[future]] = future.result()
                    self.report_progress(.85 * completed / len(lookups),
                                         f"准备封面 {completed}/{len(lookups)}")
            covers = {row.key: assets[(row.song_id, row.cover)] for row in entries}
            self.report_progress(.87, f"排版 {title} 图片")
            image = render_score_image(title, sections, nickname, avatar, covers, background=background,
                                       background_strength=background_strength, **image_header)
            self.report_progress(.96, "保存 PNG")
            image.save(path, "PNG", compress_level=3)
            return path

        self.run_worker("export_image", work)

    def show_palette(self):
        dialog = tk.Toplevel(self)
        dialog.title("DJ POWER 配色")
        dialog.configure(padx=18, pady=14)
        themed(dialog, bg="surface")
        background = ImageColor.getrgb(self.colors["surface"])
        for column, title in enumerate(("区间", "起点", "中点", "上限附近")):
            label(dialog, title, MUTED).grid(row=0, column=column, sticky="w", padx=5, pady=(0, 4))
        for row, (floor, high) in enumerate(zip(POWER_LIMITS, POWER_LIMITS[1:]), 1):
            interval = f"[{floor}, {high}{']' if high == 100 else ')'}"
            label(dialog, interval).grid(row=row, column=0, sticky="w", padx=(5, 16))
            examples = (floor, (floor + high) / 2, high if high == 100 else high - .0001)
            for column, power in enumerate(examples, 1):
                sample = themed(tk.Canvas(dialog, width=104, height=34,
                                          borderwidth=0, highlightthickness=0), bg="surface")
                sample.grid(row=row, column=column, padx=3)
                rgb, opacity = power_style(power, background)
                text = f"{power:.4f}"
                if opacity:
                    sample.photo = draw_glowing_score(sample, 52, 17, text, 11, rgb, opacity, "mm")
                else:
                    sample.create_text(52, 17, text=text, fill=rgb_hex(rgb),
                                       font=(FONT, 11, "bold"))

    def undo(self):
        try:
            changed = self.archive.undo()
        except OSError as error:
            messagebox.showerror("无法撤销", str(error), parent=self)
            return
        if changed:
            self.apply_theme()
            self.refresh()
        self.status.set("已撤销上次档案变更。" if changed else "没有可撤销的档案变更。")

    def toggle_images(self):
        keep = not self.archive.keep_images
        try:
            self.archive.save_settings({**self.archive.settings(), "keep_images": keep})
        except OSError as error:
            messagebox.showerror("无法保存设置", str(error), parent=self)
            return
        self.status.set("新导入的成绩将保留原图。" if keep else "新导入的成绩仅保存识别结果。")

    def update_catalog(self):
        if self.busy:
            return
        self.busy = True
        self.status.set("正在从 V-ARCHIVE 更新曲库…")
        known_dlcs = self.catalog.dlcs

        def work():
            catalog = Catalog.download(known_dlcs)
            write_json(self.data_dir / "catalog.json", catalog.source_rows)
            if catalog.dlcs:
                write_json(self.data_dir / "dlcs.json", catalog.dlcs)
            return catalog

        self.run_worker("catalog", work)

    def backup(self):
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".json",
                                            filetypes=[("JSON 备份", "*.json")])
        if path:
            self.archive.save(Path(path))
            self.status.set("已备份成绩、收藏和设置。")

    def restore(self):
        path = filedialog.askopenfilename(parent=self, filetypes=[("JSON 备份", "*.json")])
        if path and messagebox.askyesno(
                "恢复备份", "用备份中的成绩、收藏和设置替换当前档案？恢复后可以撤销。", parent=self,
                default=messagebox.NO):
            try:
                backup = Archive(Path(path))
                self.archive.commit(backup.records, self.archive.records, favorites=backup.favorites,
                                    settings=backup.settings())
            except (OSError, ValueError, TypeError, KeyError) as error:
                messagebox.showerror("无法恢复档案", str(error), parent=self)
                return
            self.apply_theme()
            self.refresh()
            self.status.set("已从备份恢复成绩、收藏和设置。")

    def export_csv(self):
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".csv",
                                            filetypes=[("CSV 表格", "*.csv")])
        if path:
            self.archive.export_csv(Path(path))
            self.status.set("已导出 CSV。")


class LinkSong(tk.Toplevel):
    def __init__(self, owner, draft, accept, use_custom):
        super().__init__(owner)
        self.title("确认对应的曲库歌曲")
        self.transient(owner)
        self.geometry("760x420")
        self.configure(padx=14, pady=14)
        themed(self, bg="surface")
        self.draft, self.accept = draft, accept
        self.catalog = owner.owner.catalog
        self.query = tk.StringVar()
        self.candidates = {}
        row = draft.record
        label(self, f"截图读数  {row.title or '未知曲名'}  ·  {row.artist or '未知作者'}  ·  {row.mode}",
              size=12, bold=True).pack(fill="x", pady=(0, 7))
        searchbar = themed(tk.Frame(self), bg="surface")
        searchbar.pack(fill="x", pady=(0, 8))
        label(searchbar, "搜索曲名或作者").pack(side="left", padx=(0, 9))
        search = ttk.Entry(searchbar, textvariable=self.query)
        search.pack(side="left", fill="x", expand=True)
        buttons = themed(tk.Frame(self), bg="surface")
        buttons.pack(side="bottom", fill="x", pady=(10, 0))
        ttk.Button(buttons, text="确认为自定义歌曲", command=lambda: self.custom(use_custom)).pack(side="left")
        ttk.Button(buttons, text="确认关联", style="Accent.TButton", command=self.choose).pack(side="right")
        self.table = ttk.Treeview(self, columns=("title", "artist", "dlc", "chart"),
                                  show="headings", selectmode="browse")
        for key, title, size in (("title", "曲名", 275), ("artist", "作者", 160),
                                 ("dlc", "曲包", 70), ("chart", "当前键型谱面", 210)):
            self.table.heading(key, text=title, anchor="w")
            self.table.column(key, width=size)
        self.table.pack(fill="both", expand=True)
        self.table.bind("<Double-1>", lambda _: self.choose())
        self.bind("<Return>", lambda _: self.choose())
        self.bind("<Escape>", lambda _: self.destroy())
        self.query.trace_add("write", self.fill)
        self.fill()
        search.focus_set()
        self.grab_set()

    def fill(self, *_):
        row = self.draft.record
        query = self.query.get().strip()
        songs = self.catalog.suggestions(query or row.title, "" if query else row.artist)
        self.table.delete(*self.table.get_children())
        self.candidates.clear()
        for song in songs:
            charts = song["patterns"].get(row.mode, {})
            if row.mode and not charts:
                continue
            chart_list = "  ".join(f"{kind}{charts[kind]['level']}" for kind in KINDS if kind in charts)
            identity = str(song["title"])
            self.candidates[identity] = song
            self.table.insert("", "end", iid=identity,
                              values=(song["name"], song["composer"], song["dlcCode"], chart_list))
        if self.candidates:
            self.table.selection_set(next(iter(self.candidates)))

    def choose(self):
        selection = self.table.selection()
        if not selection:
            return
        original = self.draft.record
        if original.song_id != selection[0]:
            original = replace(original, kind=self.draft.captured_kind,
                               level=self.draft.captured_level, measured_level=None)
        record, note = enrich(replace(original, song_id=selection[0]), self.catalog, prefer_sc=True)
        self.accept(record, note)
        self.destroy()

    def custom(self, callback):
        self.destroy()
        callback()


class Preview(tk.Toplevel):
    def __init__(self, owner, drafts, errors, inputs, favorite=False):
        super().__init__(owner)
        self.owner, self.drafts, self.inputs = owner, drafts, inputs
        self.favorite = favorite
        self.title("导入收藏" if favorite else "截图导入预览")
        self.geometry("1090x490")
        self.configure(padx=14, pady=13)
        themed(self, bg="surface")
        self.transient(owner)
        hint = "点击复选框选择要收藏的谱面（默认全选）" if favorite else "点击复选框选择要保存的成绩，双击曲目可编辑"
        label(self, f"{len(drafts)} 条识别结果 · {hint}", size=13).pack(fill="x")
        if errors:
            error_label = label(self, "\n".join(errors), color="#ffac94")
            error_label.configure(wraplength=1050)
            error_label.pack(fill="x")
        columns = ("title", "mode", "chart", "group", "score", "rate", "power", "note")
        self.table = PowerTree(self, columns=columns, show="tree headings", selectmode="browse")
        for key, name, size in zip(("#0", *columns), ("收藏" if favorite else "保存", "曲名",
                                                   "键型", "谱面", "类别", "SCORE", "RATE", "DJ POWER", "检查"),
                                  (51, 238, 53, 65, 60, 82, 72, 92, 250)):
            self.table.heading(key, text=name, anchor="center" if key == "#0" else "w")
            self.table.column(key, width=size, minwidth=38, stretch=key != "#0")
        scroll = ttk.Scrollbar(self, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=lambda first, last: (
            scroll.set(first, last), self.table.schedule_colors()))
        buttons = themed(tk.Frame(self), bg="surface")
        buttons.pack(side="bottom", fill="x", pady=(9, 0))
        scroll.pack(side="right", fill="y")
        self.table.pack(fill="both", expand=True, pady=(8, 0))
        for text, action in (("编辑", self.edit), ("关联曲库", self.link)):
            ttk.Button(buttons, text=text, command=action).pack(side="left", padx=(0, 6))
        for value, name in (("top", "按 TOP 100 重识别"), ("select", "按曲库重识别"),
                            ("result", "按结算重识别")):
            ttk.Button(buttons, text=name, command=lambda layout=value: self.retry(layout)).pack(
                side="left", padx=(0, 5))
        ttk.Button(buttons, text="保存收藏" if favorite else "保存成绩", style="Accent.TButton", command=self.commit).pack(side="right")
        self.table.bind("<Double-1>", self.double_click)
        self.table.bind("<<PowerActivate>>", lambda _: self.edit())
        self.table.bind("<Button-1>", self.click_checkbox)
        self.draw()

    def click_checkbox(self, event):
        if self.table.identify_column(event.x) == "#0":
            item = self.table.identify_row(event.y)
            if item:
                draft = self.drafts[int(item)]
                draft.chosen = not draft.chosen
                self.table.item(item, image=self.owner.check_images[int(draft.chosen)])
                return "break"

    def double_click(self, event):
        if self.table.identify_column(event.x) == "#0":
            return "break"
        self.edit()

    def draw(self):
        for index, draft in enumerate(self.drafts):
            row = draft.record
            values = (row.title, row.mode,
                      f"{row.kind} {row.level or ''}", row.group,
                      row.score if row.score is not None else "", format_rate(row.effective_rate),
                      self.owner.power_text(row) if row.power is not None else "", draft.note)
            options = {"image": self.owner.check_images[int(draft.chosen)], "values": values}
            if self.table.exists(str(index)):
                self.table.item(str(index), **options)
            else:
                self.table.insert("", "end", iid=str(index), **options)
        self.table.schedule_colors()

    def edit(self):
        items = self.table.selection()
        if items:
            draft = self.drafts[int(items[0])]
            if draft.needs_link:
                self.link()
            else:
                self.edit_record(draft)

    def edit_record(self, draft):
        def save(row):
            draft.record, draft.note, draft.needs_link = row, "", False
            if not self.favorite:
                draft.chosen = True
            self.draw()

        editor = Editor(self.owner, draft.record, save)
        editor.transient(self)

    def link(self):
        selection = self.table.selection()
        if not selection:
            return
        draft = self.drafts[int(selection[0])]

        def accept(record, note):
            draft.record, draft.note, draft.needs_link = record, note, False
            self.draw()

        LinkSong(self, draft, accept, lambda: self.edit_record(draft))

    def retry(self, layout):
        self.owner.recognize(self.inputs, layout, favorite=self.favorite)
        self.destroy()

    def commit(self):
        rows = []
        for index, draft in enumerate(self.drafts):
            if draft.chosen:
                if draft.needs_link:
                    self.table.selection_set(str(index))
                    self.table.see(str(index))
                    self.link()
                    return
                try:
                    rows.append(draft.record.validate())
                except ValueError as error:
                    self.table.selection_set(str(index))
                    self.table.see(str(index))
                    messagebox.showerror("请核对预览", str(error), parent=self)
                    return
        if not rows:
            self.destroy()
            return
        try:
            self.owner.archive.apply(rows, favorite=self.favorite)
        except (OSError, ValueError) as error:
            messagebox.showerror("无法保存收藏" if self.favorite else "无法保存成绩", str(error), parent=self)
            return
        self.owner.refresh()
        destination = "收藏" if self.favorite else "成绩档案"
        self.owner.status.set(f"已将 {len(rows)} 条所选成绩处理到{destination}。")
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
