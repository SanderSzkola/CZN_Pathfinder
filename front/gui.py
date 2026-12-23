# gui.py
import os
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog
import ttkbootstrap as tb
import cv2
from pathlib import Path
import datetime

if not hasattr(cv2, "__version__"):  # random GPT-approved dependency error fix todo: check if i still need it?
    cv2.__version__ = "4"
import numpy as np
from PIL import Image, ImageTk
import webbrowser
import re

from data.score_config import SEASONS
from data.score_table import ScoreTable, TABLES_PER_SEASON
from data.settings import Settings
from front.drawer import draw_map, load_icon
from front.fake_window_for_app_testing import open_fake_map
from front.grabber import KeyboardListener, switch_window
from front.gui_calibrator import CalibrationPanel
from front.gui_settings import SettingsPanel
from processing.pipeline import run_auto_pipeline, run_offline_pipeline, run_halfauto_pipeline, get_game_screenshot, \
    run_pathfinder
from utils.path_converter import get_path
from utils.version_checker import check_for_update


VISIBLE_SEASON_COUNT = 4

class PipelineGUI:
    def __init__(self, root, low_res=False, is_admin=False):
        self.root = root
        self.low_res = low_res
        self.is_admin = is_admin
        self.map_scale_normal = Settings.ui_map_image_scale_normal / 100  # as %
        self.map_scale_mini = Settings.ui_map_image_scale_mini / 100  # as %
        self.left_panel_w = 1190
        self.left_panel_h = 490
        self.right_panel_w = 410
        self.right_panel_h = 490
        self.mini_status_panel_w = 24
        self._is_mini = False
        self._mini_window_focused = False
        self.root.bind("<FocusIn>", self._on_window_focus)
        self.root.bind("<FocusOut>", self._on_window_focus)

        if self.low_res:
            big_left_panel_w = self.left_panel_w
            self.left_panel_w = 1270 - self.right_panel_w  # 1280x720
            self.left_panel_h = int(self.left_panel_w * self.left_panel_h / big_left_panel_w)

        self._update_geometry()
        self.root.title(f"CZN Pathfinder {Settings.local_version}")
        self.root.iconbitmap(get_path(["Images", "Icon.ico"]))
        self.root.attributes('-topmost', Settings.ui_window_always_on_top)
        self.root.resizable(False, False)
        self.root.update()

        self.selected_folder = None
        self.last_map = None
        self.last_image = None
        self.last_path = None
        self.log_file_path = get_path("log_file.log")
        self.score_mode = None
        self._delayed_pathfinder_id = None
        self._icons = {}
        self._blink_state = False
        self._scanner_running = False
        self._last_pil = None
        self.fake_map_window = None

        self._build_ui()
        self._initiate_keyboard_listener()
        self._load_initial_background()
        self._blink_loop()
        if Settings.auto_import_score:
            self.import_score_table(user_triggered=False)
        self._check_update()

    # ======================================================================
    # UI Construction
    # ======================================================================
    def _scale_to_ui_size(self, val):
        s = self.map_scale_mini if self._is_mini else self.map_scale_normal
        return int(val * s)

    def _update_geometry(self, change: bool = False):
        if change:
            # if leaving mini mode, capture current position
            if self._is_mini:
                self.root.update_idletasks()
                Settings.ui_window_offset_x_mini = self.root.winfo_x()
                Settings.ui_window_offset_y_mini = self.root.winfo_y()
                Settings.save()
            self._is_mini = not self._is_mini

        scaled_w = self._scale_to_ui_size(self.left_panel_w)
        scaled_h = self._scale_to_ui_size(self.left_panel_h)

        # first startup check, place mini at half-length of display
        if Settings.ui_window_offset_x_mini == -1:
            Settings.ui_window_offset_x_mini = int(self.root.winfo_screenwidth() / 2)

        if self._is_mini:
            self.window_w = scaled_w + self.mini_status_panel_w
            self.window_h = scaled_h
            window_x = Settings.ui_window_offset_x_mini if Settings.ui_window_offset_x_mini >= 0 else 0
            window_y = Settings.ui_window_offset_y_mini if Settings.ui_window_offset_y_mini >= 0 else 0
        else:
            self.window_w = scaled_w + self.right_panel_w
            self.window_h = max(scaled_h, self.right_panel_h)
            window_x = Settings.ui_window_offset_x if Settings.ui_window_offset_x >= 0 else 0
            window_y = Settings.ui_window_offset_y if Settings.ui_window_offset_y >= 0 else 0

        if hasattr(self, "left_image_panel"):
            self.left_image_panel.configure(width=scaled_w, height=scaled_h)
            self.mini_status_panel.configure(width=self.mini_status_panel_w, height=scaled_h)
            self._update_panel_visibility()

        self.root.geometry(f"{self.window_w}x{self.window_h}+{window_x}+{window_y}")
        self.root.update()
        if hasattr(self, "_last_pil") and self._last_pil is not None:
            self.display_image(self._last_pil)
        if self._is_mini:
            self._refresh_mini_status_focus()

    def _build_ui(self):
        main_frame = tb.Frame(self.root)
        main_frame.pack(fill="both", expand=True)

        self._build_left_image_panel(main_frame)
        self._build_mini_status_panel(main_frame)
        self._build_right_panel(main_frame)

    def _build_left_image_panel(self, parent):
        panel = tb.Frame(
            parent,
            width=self._scale_to_ui_size(self.left_panel_w),
            height=self._scale_to_ui_size(self.left_panel_h),
        )
        panel.pack(side="left", fill="both")
        panel.pack_propagate(False)
        self.left_image_panel = panel

        self.image_label = tb.Label(panel)
        self.image_label.pack(fill="both", expand=True)
        self.image_label.bind("<Double-Button-1>", lambda e: self._update_geometry(change=True))

    def _build_mini_status_panel(self, parent):
        panel = tk.Frame(
            parent,
            width=self.mini_status_panel_w,
            height=self._scale_to_ui_size(self.left_panel_h),
            borderwidth=0,
            highlightthickness=0,
        )
        panel.pack_propagate(False)
        self.mini_status_panel = panel

        default_family = tkfont.nametofont("TkDefaultFont").actual("family")
        self._mini_status_score_font = tkfont.Font(root=self.root, family=default_family, size=1, weight="bold")
        self._mini_status_focus_font = tkfont.Font(root=self.root, family=default_family, size=1, weight="bold")
        self.mini_status_score = tk.Label(
            panel,
            text=str(ScoreTable.active_table),
            font=self._mini_status_score_font,
            anchor="center",
            justify="center",
            borderwidth=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        )
        self.mini_status_score.place(x=0, y=0, relwidth=1, relheight=0.5)
        self.mini_status_focus = tk.Label(
            panel,
            font=self._mini_status_focus_font,
            anchor="center",
            justify="center",
            borderwidth=0,
            highlightthickness=0,
            padx=0,
            pady=0,
        )
        self.mini_status_focus.place(x=0, rely=0.5, relwidth=1, relheight=0.5)
        panel.bind("<Configure>", self._fit_mini_status_fonts)
        self._refresh_mini_status_focus()
        self._fit_mini_status_fonts()

    def _fit_mini_status_fonts(self, event=None):
        panel = self.mini_status_panel
        width = event.width if event is not None else max(panel.winfo_width(), panel.winfo_reqwidth())
        height = event.height if event is not None else max(panel.winfo_height(), panel.winfo_reqheight())
        available_width = max(1, width - 2)
        available_height = max(1, height // 2 - 2)

        for font, text in (
                (self._mini_status_score_font, "1"),
                (self._mini_status_focus_font, self.mini_status_focus.cget("text")),
        ):
            best_size = 1
            for size in range(1, 257):
                font.configure(size=size)
                if font.measure(text) > available_width or font.metrics("linespace") > available_height:
                    break
                best_size = size
            font.configure(size=best_size)

    def _refresh_mini_status_focus(self):
        is_ok = not self._is_mini or self._mini_window_focused
        self.mini_status_focus.configure(
            text="✓" if is_ok else "⚠",
            background="green" if is_ok else "red",
        )
        if hasattr(self, "mini_status_panel"):
            self._fit_mini_status_fonts()

    def _update_panel_visibility(self):
        if self._is_mini:
            self.right_panel.pack_forget()
            self.mini_status_panel.pack(side="left", fill="y")
        else:
            self.mini_status_panel.pack_forget()
            self.right_panel.pack(side="left", fill="both")

    def _build_right_panel(self, parent):
        panel = tb.Frame(parent, width=self.right_panel_w, height=self.right_panel_h)
        panel.pack(side="left", fill="both")
        self.right_panel = panel
        panel.pack_propagate(False)

        self._build_log_display(panel)
        self._build_button_rows(panel)

        # keep ref so it can be rebuilt
        self.score_table_container = tb.Frame(panel)
        self.score_table_container.pack(fill="both", expand=True)
        self._build_score_table(self.score_table_container)

    def _build_log_display(self, parent):
        frame = tb.Frame(parent)
        frame.pack(fill="x")

        scrollbar = tb.Scrollbar(frame, orient="vertical")
        scrollbar.pack(side="right", fill="y")

        self.log_display = tb.Text(
            frame,
            width=40,
            height=6,
            wrap="word",
            state="disabled",
            cursor="arrow",
            yscrollcommand=scrollbar.set,
        )
        self.log_display.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=self.log_display.yview)

        def wheel(event):
            self.log_display.yview_scroll(int(-event.delta / 120), "units")

        self.log_display.bind("<Enter>", lambda _: self.log_display.bind_all("<MouseWheel>", wheel))
        self.log_display.bind("<Leave>", lambda _: self.log_display.unbind_all("<MouseWheel>"))

    def _build_button_rows(self, parent):
        row1 = tb.Frame(parent)
        row1.pack(pady=5, fill="x")

        # keep reference so it can blink and annoy user if calibration is wrong
        self.recalibrate_button = tb.Button(row1, text="Calibrator", width=19, command=self.start_calibrator, padding=4)
        self.recalibrate_button.pack(side="left", padx=3)
        (tb.Button(row1, text="Automatic Scanner", width=19, command=self.start_automatic_pipeline, padding=4)
         .pack(side="left", padx=3))
        (tb.Button(row1, text="Import Score Table", width=19, command=self.import_score_table, padding=4)
         .pack(side="left", padx=3))

        row2 = tb.Frame(parent)
        row2.pack(pady=5, fill="x")
        self.folder_button = tb.Button(row2, text="Choose Folder", width=19, command=self.choose_folder, padding=4)
        self.folder_button.pack(side="left", padx=3)
        (tb.Button(row2, text="Halfauto Scanner", width=19, command=self.start_halfauto_pipeline, padding=4)
         .pack(side="left", padx=3))
        (tb.Button(row2, text="Export Score Table", width=19, command=self.export_score_table, padding=4)
         .pack(side="left", padx=3))

        row3 = tb.Frame(parent)
        row3.pack(pady=5, fill="x")
        (tb.Button(row3, text="Settings", width=19, command=lambda: SettingsPanel(self.root), padding=4)
         .pack(side="left", padx=3))
        (tb.Button(row3, text="Offline Scanner", width=19, command=self.start_offline_pipeline, padding=4)
         .pack(side="left", padx=3))
        (tb.Button(row3, text="Open Demo", width=19, command=self.start_demo, padding=4)
         .pack(side="left", padx=3))

    def _build_score_table(self, parent):
        # cleanup so it can be rebuilt
        for child in self.score_table_container.winfo_children():
            child.destroy()
        self.score_vars = {}
        self.score_labels = {}
        self._icons = {}
        self.score_mode = tk.StringVar(value=ScoreTable.get_key())

        # real build
        panel = tb.Frame(parent)
        panel.pack(fill="both", expand=True)
        tb.Label(panel, text="Score Table", anchor="w").pack(side="top")
        tab_bar = tb.Frame(panel)
        tab_bar.pack(fill="x", pady=(4, 0))

        # Season navigation
        season_area = tb.Frame(tab_bar)
        season_area.pack(side="left", fill="x", expand=True)
        self._score_tab_left = tb.Button(
            season_area, text="◀", width=3,
            bootstyle="secondary-outline",
            command=lambda: self._scroll_score_seasons(-1),
        )
        self._score_tab_left.pack(side="left")
        self._score_season_frame = tb.Frame(season_area)
        self._score_season_frame.pack(side="left", fill="x", expand=True)
        self._score_tab_right = tb.Button(
            season_area, text="▶", width=3,
            bootstyle="secondary-outline",
            command=lambda: self._scroll_score_seasons(1),
        )
        self._score_tab_right.pack(side="left")

        # Table selection
        table_area = tb.Frame(tab_bar)
        table_area.pack(side="right", padx=(5, 0))

        self._score_table_buttons = []
        button_styles = ["info-toolbutton", "success-toolbutton", "danger-toolbutton"]
        for table_index in range(1, TABLES_PER_SEASON + 1):
            btn = tb.Radiobutton(
                table_area,
                text=str(table_index),
                variable=self.score_mode,
                value=f"{self._get_current_score_season()}:{table_index}",
                command=self._on_score_mode_change,
                bootstyle=button_styles[0] if not Settings.apply_map_tint else button_styles[table_index],
                padding=4,
            )
            btn.pack(side="left", fill="x", expand=True)
            self._score_table_buttons.append(btn)

        # Seasons
        self._score_seasons = [
            (key, season)
            for key, season in SEASONS.items()
            if key != "s*" or Settings.testmode
        ]

        active_index = next(
            (i for i, (key, _) in enumerate(self._score_seasons)
             if key == ScoreTable.active_season),
            0
        )
        index = getattr(self, "_score_season_index", active_index - 1)
        relative_index = active_index - index

        if relative_index <= 0:
            index = active_index - 1
        elif relative_index >= VISIBLE_SEASON_COUNT - 1:
            index = active_index - 2

        self._score_season_index = max(
            0,
            min(index, max(0, len(self._score_seasons) - VISIBLE_SEASON_COUNT))
        )
        self._render_score_seasons()

        # splitting logic
        columns_frame = tb.Frame(panel)
        columns_frame.pack(fill="x")
        items = [
            (k, v)
            for k, v in ScoreTable.current().items()
            if v.enabled
        ]
        nodes = [(k, [(k, v)]) for k, v in items if len(k) == 2]
        mods_raw = [(k, v) for k, v in items if len(k) > 2]
        mod_groups = {}
        for k, v in mods_raw:
            group_key = (k[2:], v.merge_group)
            mod_groups.setdefault(group_key, []).append((k, v))
        mods = [(modifier_name, entries) for (modifier_name, _), entries in mod_groups.items()]

        # alignment
        aligned_nodes = []
        aligned_mods = []
        remaining_mods = mods.copy()

        # direct node - mod match
        def mod_matches_node(entries, node_key):
            return any(mk.startswith(node_key) for mk, _ in entries)

        for node_key, node_entries in nodes:
            aligned_nodes.append((node_key, node_entries))
            match_idx = None
            for i, (group_key, entries) in enumerate(remaining_mods):
                if mod_matches_node(entries, node_key):
                    match_idx = i
                    break
            if match_idx is not None:
                aligned_mods.append(remaining_mods.pop(match_idx))
            else:
                aligned_mods.append(None)

        # leftover mods, insert at the end of correct node - mod sequence
        for group_key, entries in remaining_mods:
            prev_match = False
            insert_at = None
            for index, node in enumerate(aligned_nodes):
                if node is None: continue
                curr_match = mod_matches_node(entries, node[0])
                if prev_match and not curr_match:
                    insert_at = index
                    break
                prev_match = curr_match

            if insert_at is None and prev_match:
                insert_at = len(aligned_nodes)
            if insert_at is not None:
                aligned_nodes.insert(insert_at, None)
                aligned_mods.insert(insert_at, (group_key, entries))

        # render
        for node_item, mod_item in zip(aligned_nodes, aligned_mods):
            row = tb.Frame(columns_frame)
            row.pack(fill="x")
            row.columnconfigure(0, weight=1, uniform="col")
            row.columnconfigure(1, weight=1, uniform="col")
            left = tb.Frame(row)
            right = tb.Frame(row)
            left.grid(row=0, column=0, sticky="ew")
            right.grid(row=0, column=1, sticky="ew")

            if node_item:
                self._create_score_row(left, *node_item)
            if mod_item:
                self._create_score_row(right, *mod_item)

    def _get_current_score_season(self):
        return self.score_mode.get().split(":")[0]

    def _render_score_seasons(self):
        for child in self._score_season_frame.winfo_children():
            child.destroy()

        total = len(self._score_seasons)
        self._score_season_index = max(0, min(self._score_season_index, max(0, total - VISIBLE_SEASON_COUNT)))

        visible = self._score_seasons[self._score_season_index:self._score_season_index + VISIBLE_SEASON_COUNT]

        for season_key, season in visible:
            tb.Radiobutton(
                self._score_season_frame,
                text=season.name,
                variable=self.score_mode,
                value=f"{season_key}:{self.score_mode.get().split(':')[1]}",
                command=self._on_score_mode_change,
                bootstyle="info-toolbutton",
                padding=4,
            ).pack(side="left", fill="x", expand=True)

        self._score_tab_left.configure(state="normal" if self._score_season_index > 0 else "disabled")
        self._score_tab_right.configure(
            state="normal" if self._score_season_index + VISIBLE_SEASON_COUNT < total else "disabled")

    def _scroll_score_seasons(self, direction):
        self._score_season_index += direction
        self._render_score_seasons()

    def _create_score_row(self, parent, display_key, entries):
        keys = [k for k, _ in entries]
        value = entries[0][1]
        row = tb.Frame(parent)
        row.pack(fill="x", expand=True)

        enc_folder = get_path(["Images", "Encounter_bigForUI"])
        mod_folder = get_path(["Images", "Modifier_bigForUI"])
        icon = self.create_icon(keys, enc_folder, mod_folder)
        self._icons[display_key + "_" + keys[0]] = icon

        tb.Label(row, text=display_key, image=icon, anchor="w").pack(side="left", padx=1)
        value_label = tb.Label(row, text=str(value.value))  # value over slider
        value_label.pack(side="top", anchor="n", padx=1)
        var = tb.IntVar(value=value.value)
        for k in keys:
            self.score_vars[k] = var
            self.score_labels[k] = value_label

        def on_change(val):
            v = int(float(val))
            value_label.config(text=str(v))
            for k in keys:
                self.score_vars[k].set(v)
                self.update_score_value(k)

        tk.Scale(
            row,
            from_=-50 if value.big_scale else -10,
            to=50 if value.big_scale else 10,
            resolution=5 if value.big_scale else 1,
            orient="horizontal",
            length=150,
            variable=var,
            command=on_change,
            borderwidth=1,
            highlightthickness=0,
            sliderlength=10,
        ).pack(side="left", padx=1)

    def create_icon(self, keys, enc_folder, mod_folder):
        def _to_rgba(img):
            if img.shape[2] == 4:
                return cv2.cvtColor(img, cv2.COLOR_BGRA2RGBA)
            return cv2.cvtColor(img, cv2.COLOR_BGR2RGBA)

        # node, just return
        if len(keys) == 1 and len(keys[0]) == 2:
            img = load_icon(enc_folder, keys[0])
            img = _to_rgba(img)
            return ImageTk.PhotoImage(Image.fromarray(img))

        # mod - base mod image and up to 2 small applicable node images on the left
        mod_img = load_icon(mod_folder, keys[0][2:])
        mod_img = _to_rgba(mod_img)
        pil_mod = Image.fromarray(mod_img)
        w, h = pil_mod.size

        canvas = Image.new("RGBA", (int(1.5 * w), h), (0, 0, 0, 0))
        canvas.paste(pil_mod, (canvas.width - w, 0), pil_mod)

        max_nodes = 2
        node_area_h = h // max_nodes
        node_size = (w // 2, node_area_h)
        for i, nk in enumerate(keys[:max_nodes]):
            node_img = load_icon(enc_folder, nk[:2])
            node_img = _to_rgba(node_img)
            pil_node = Image.fromarray(node_img)
            pil_node = pil_node.resize(node_size, Image.Resampling.BILINEAR)
            y = i * node_area_h
            canvas.paste(pil_node, (0, y), pil_node)

        return ImageTk.PhotoImage(canvas)

    # ======================================================================
    # Logging
    # ======================================================================
    def log(self, msg):
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"

        try:
            with open(self.log_file_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass

        self.root.after(0, lambda: self._append_log_line(line))

    def _append_log_line(self, line):
        try:
            self.log_display.configure(state="normal")
            start_index = self.log_display.index("end-1c")
            self.log_display.insert("end", line + "\n")
            end_index = self.log_display.index("end-1c")

            urls = re.findall(r'https?://\S+', line)
            style = tb.Style()
            link_color = style.colors.info
            for url in urls:
                url_start = self.log_display.search(url, start_index, stopindex=end_index)
                if url_start:
                    url_end = f"{url_start}+{len(url)}c"
                    self.log_display.tag_add(url, url_start, url_end)
                    self.log_display.tag_config(
                        url,
                        foreground=link_color,
                        underline=True
                    )
                    self.log_display.tag_bind(
                        url,
                        "<Button-1>",
                        lambda e, link=url: webbrowser.open(link)
                    )
                    self.log_display.tag_bind(
                        url, "<Enter>", lambda e: self.log_display.config(cursor="hand2")
                    )
                    self.log_display.tag_bind(
                        url, "<Leave>", lambda e: self.log_display.config(cursor="")
                    )

            self.log_display.configure(state="disabled")
            self.log_display.see("end")
        except tk.TclError:
            pass

    # ======================================================================
    # Image Handling
    # ======================================================================
    def display_image(self, obj):
        try:
            im = self._to_image(obj)
            self._last_pil = im
            panel_w = self._scale_to_ui_size(self.left_panel_w)
            panel_h = self._scale_to_ui_size(self.left_panel_h)
            img_w, img_h = im.size

            scale = min(panel_w / img_w, panel_h / img_h)
            new_w = int(img_w * scale)
            new_h = int(img_h * scale)
            im = im.resize((new_w, new_h), Image.Resampling.BILINEAR)

            self.last_image = ImageTk.PhotoImage(im)
            self.image_label.config(image=self.last_image)
        except Exception as e:
            self.log(f"Image error: {e}")

    def _to_image(self, obj):
        if isinstance(obj, str):
            return Image.open(obj)

        if isinstance(obj, Image.Image):
            return obj

        if isinstance(obj, np.ndarray):
            arr = obj.astype(np.uint8)
            if arr.ndim == 2:
                return Image.fromarray(arr, "L")
            if arr.ndim == 3:
                if arr.shape[2] == 3:
                    arr = arr[:, :, ::-1]
                    return Image.fromarray(arr, "RGB")
                if arr.shape[2] == 4:
                    arr = arr[:, :, [2, 1, 0, 3]]
                    return Image.fromarray(arr, "RGBA")
            raise ValueError(f"Unsupported array shape: {arr.shape}")

        if isinstance(obj, tuple):
            return self._to_image(obj[0])

        raise TypeError(f"Unsupported image type: {type(obj)}")

    def _load_initial_background(self):
        img = Image.open(get_path(["Images", "filler_map.png"]))
        self.display_image(img)

    # ======================================================================
    # Folder Management
    # ======================================================================
    def choose_folder(self):
        if self.selected_folder is None:
            path = filedialog.askdirectory(initialdir=get_path())
            if path:
                self.selected_folder = path
                self.folder_button.configure(text="Clear Folder")
                self.log(f"Selected Folder: {self.selected_folder}")
        else:
            self.selected_folder = None
            self.folder_button.configure(text="Choose Folder")
            self.log(f"Cleared folder selection")

    # ======================================================================
    # Pipeline Actions
    # ======================================================================
    def start_automatic_pipeline(self, from_key=False):
        if self._scanner_running:
            self.log("Tried to run more than one scanner at once, ignoring request")
            return
        if self.selected_folder:
            if os.listdir(self.selected_folder):
                self.log("Please select empty folder for auto scanning, scanner may get confused on unrelated files")
                return

        if not Settings.calibration_done:
            self.log("Please perform calibration first.")
            return

        if not self.is_admin:
            self.show_warning_dialog("no_admin")
            return

        if not from_key:
            if not self.ask_continue_dialog("auto"):
                self.log("Scanning task cancelled")
                return

        self._scanner_running = True
        threading.Thread(target=self._run_auto_pipeline, daemon=True).start()

    def start_automatic_pipeline_demo(self):
        if self._scanner_running:
            self.log("Tried to run more than one scanner at once, ignoring request")
            return
        if self.selected_folder:
            if os.listdir(self.selected_folder):
                self.log("Please select empty folder for auto scanning, scanner may get confused on unrelated files")
                return
        if not self.ask_continue_dialog("auto_demo"):
            self.log("Scanning task cancelled")
            return
        if self.root.attributes('-topmost'):
            self.log("Disabled Always on top setting as it may collide with the demo")
            self.root.attributes('-topmost', False)

        self._scanner_running = True
        threading.Thread(target=self._run_auto_pipeline, daemon=True).start()

    def _run_auto_pipeline(self):
        try:
            self.log("Auto scanner started")
            m, path, img = run_auto_pipeline(save_folder=self.selected_folder, log=self.log)
            self.last_map = m
            self.last_path = path
            self.display_image(img)
        except Exception as e:
            self.log(f"Pipeline error: {e}")
            switch_window(1)
            if Settings.testmode:
                raise
        finally:
            self._scanner_running = False

    def start_halfauto_pipeline(self, from_key=False):
        if self._scanner_running:
            self.log("Tried to run more than one scanner at once, ignoring request")
            return
        if self.selected_folder:
            if os.listdir(self.selected_folder):
                self.log("Please select empty folder for auto scanning, scanner may get confused on unrelated files")
                return

        if not Settings.calibration_done:
            self.log("Please perform calibration first.")
            return

        if not self.is_admin and self.fake_map_window is None:
            self.show_warning_dialog("no_admin")
            return

        if not from_key:
            if not self.ask_continue_dialog("halfauto"):
                self.log("Scanning task cancelled")
                return

        self._scanner_running = True
        threading.Thread(target=self._run_halfauto_pipeline, daemon=True).start()

    def _run_halfauto_pipeline(self):
        try:
            self.log("Halfauto scanner started")
            m, path, img = run_halfauto_pipeline(save_folder=self.selected_folder, log=self.log)
            self.last_map = m
            self.last_path = path
            self.display_image(img)
        except Exception as e:
            self.log(f"Pipeline error: {e}")
            switch_window(1)
            if Settings.testmode:
                raise
        finally:
            self._scanner_running = False

    def start_offline_pipeline(self):
        if self._scanner_running:
            self.log("Tried to run more than one scanner at once, ignoring request")
            return
        if not self.selected_folder:
            if Settings.testmode:
                self.log("No folder selected, TESTMODE; setting to Last_scan_result")
                self.selected_folder = get_path("Last_scan_result")
            else:
                self.log("Select folder with screenshots first")
                return
        if not Settings.calibration_done:
            self.log("Please perform calibration first.")
            return

        self._scanner_running = True
        threading.Thread(target=self._run_offline_pipeline, daemon=True).start()

    def _run_offline_pipeline(self):
        try:
            m, path, img = run_offline_pipeline(save_folder=self.selected_folder, log=self.log)
            self.last_map = m
            self.last_path = path
            self.display_image(img)
        except Exception as e:
            self.log(f"Pipeline error: {e}")
            if Settings.testmode:
                raise
        finally:
            self._scanner_running = False

    def rerun_pathfinder(self):
        if not self.last_map:
            self.log("No map loaded")
            return

        self.log("Re-running pathfinder")

        def task():
            try:
                path, encounter_ranges, encounter_counts = run_pathfinder(self.last_map)
                self.last_path = path
                img = draw_map(self.last_map,
                               path,
                               encounter_ranges=encounter_ranges,
                               encounter_counts=encounter_counts)
                self.display_image(img)
            except Exception as e:
                self.log(f"Re-run error: {e}")

        threading.Thread(target=task, daemon=True).start()

    def _get_valid_calibration_folder(self):
        folder = Path(get_path(["Last_scan_result"]))
        if not folder.exists() or not folder.is_dir():
            return None

        try:
            files = CalibrationPanel.scan_folder(folder)
            return folder if files else None
        except Exception:
            return None

    def start_calibrator(self):
        if not self.ask_continue_dialog("calibrator"):
            self.log("Calibrator task cancelled")
            return

        self.root.attributes('-topmost', False)
        scr = get_game_screenshot(self.log)
        self.root.attributes('-topmost', Settings.ui_window_always_on_top)
        has_game_image = scr is not None and getattr(scr, "size", (0, 0))[0] > 0
        folder = self._get_valid_calibration_folder()

        if not has_game_image and folder is None:
            self.log("Calibration aborted: no game screenshot and no valid image folder found")
            return

        if not has_game_image and folder is not None and not Settings.testmode:
            if not self.ask_continue_dialog("calibrator_no_game"):
                self.log("Calibrator task cancelled")
                return

        CalibrationPanel(
            parent=self.root,
            low_res=self.low_res,
            log=self.log,
            scr=scr if has_game_image else None,
            folder=folder
        )

    def open_fake_map_window(self):
        try:
            if self.fake_map_window is not None:
                try:
                    if self.fake_map_window.winfo_exists():
                        self.fake_map_window.lift()
                        self.fake_map_window.focus_force()
                        self.log("Fake map already opened")
                        return
                except tk.TclError:
                    self.fake_map_window = None

            resolution = "720p" if self.low_res else "1080p"
            self.fake_map_window = open_fake_map(resolution=resolution)
            self.fake_map_window.protocol("WM_DELETE_WINDOW", self._close_fake_map_window)
            self.log(f"Opened fake map ({resolution})")

        except Exception as e:
            self.log(f"Fake map error: {e}")

    def _close_fake_map_window(self):
        if self.fake_map_window is not None:
            try:
                self.fake_map_window.destroy()
            except:
                pass
            self.fake_map_window = None

    def start_demo(self):
        self.open_fake_map_window()
        self.root.after(500, self.start_automatic_pipeline_demo)

    # ======================================================================
    # Score Table Operations
    # ======================================================================
    def update_score_value(self, key):
        ScoreTable.current()[key].value = self.score_vars[key].get()
        self._schedule_pathfinder_rerun()

    def import_score_table(self, user_triggered=True):
        try:
            loaded = ScoreTable.load()
            if loaded:
                self.score_mode.set(ScoreTable.get_key())
                self._build_score_table(self.score_table_container)
                self._refresh_mini_status_score()
                self.log("Score Table imported")
                self._schedule_pathfinder_rerun()
            elif not loaded and user_triggered:
                self.log("No Score Table file found, consider creating one by pressing Export once you changed "
                         "default path priorities")

        except Exception as e:
            self.log(f"Import error: {e}")

    def export_score_table(self):
        try:
            ScoreTable.save()
            self.log("ScoreTable exported")
        except Exception as e:
            self.log(f"Export error: {e}")

    def _on_score_mode_change(self, active_table: int = None):
        season_key, table_index = self.score_mode.get().split(":")
        ScoreTable.active_season = season_key
        ScoreTable.active_table = int(table_index) if active_table is None else active_table
        self.log(f"Score mode changed to: {ScoreTable.get_key()}")
        # rebuild UI completely
        self._build_score_table(self.score_table_container)
        self._schedule_pathfinder_rerun()

    # ======================================================================
    # Dialogs
    # ======================================================================
    def _base_dialog(self, title):
        win = tb.Toplevel(self.root)
        win.title(title)
        win.grab_set()
        win.transient(self.root)
        return win

    def ask_continue_dialog(self, variant):
        win = self._base_dialog("Confirm Action")

        if variant == "auto":
            text = (
                "You are about to start the scanning process.\n"
                "IT MOVES YOUR REAL MOUSE, this is intended behavior.\n"
                "Make sure alt-tab leads to the game, the game has minimap opened and in default position (not moved left/right).\n"
                "Do not touch mouse or keyboard until scanning is done.\n\n"
                "If the scanner behaves incorrectly, quickly move mouse to top left screen corner to stop it.\n"
                "If the script failed to switch window, alt-tab to game and back, then start again."
            )
        elif variant == "auto_demo":
            text = (
                "You are about to start the scanning process.\n"
                "IT MOVES YOUR REAL MOUSE, this is intended behavior.\n"
                "The script will switch window to fake chaos map and operate there.\n"
                "Do not touch mouse or keyboard until scanning is done.\n\n"
                "If the scanner behaves incorrectly, quickly move mouse to top left screen corner to stop it."
            )
        elif variant == "halfauto":
            text = (
                "You are about to start the scanning process.\n"
                "After you confirm this window, every mouse drag move will produce a screenshot.\n"
                "It will stop once the script sees boss or detect no nodes on screen. Or right click is detected.\n\n"
                "Make sure you are ready, then press enter / continue.\n"
            )
        elif variant == "calibrator":
            text = (
                "You are about to start the calibrating process.\n"
                "It will take a game screenshot then then open new gui window.\n"
                "Make sure alt-tab leads to the game, the game has minimap opened and in a position that shows different\n"
                "types of nodes and modifiers, the more the better. Starting position is BAD, move it to the right a bit.\n\n"
                "If the script failed to switch window, alt-tab to game and back, then start again."
            )
        elif variant == "calibrator_no_game":
            text = (
                "Game screenshot capture failed.\n\n"
                "To try again, choose Cancel, alt-tab to game and back, then press Calibrator.\n"
                "To load Last_scan_result folder instead, choose Continue."
            )
        else:
            text = "Not implemented"

        tb.Label(win, text=text).pack(padx=20, pady=15)

        result = {"value": False}

        def confirm(_=None):
            result["value"] = True
            win.destroy()

        def cancel(_=None):
            win.destroy()

        btn_frame = tb.Frame(win)
        btn_frame.pack(pady=10)

        btn_ok = tb.Button(btn_frame, text="Continue", width=12, command=confirm)
        btn_ok.pack(side="left", padx=5)
        tb.Button(btn_frame, text="Cancel", width=12, command=cancel).pack(side="right", padx=5)

        btn_ok.focus_set()
        win.bind("<Return>", confirm)
        win.bind("<Escape>", cancel)

        self._center_popup(win)
        self.root.wait_window(win)
        return result["value"]

    def show_warning_dialog(self, variant):
        win = self._base_dialog("Warning")

        if variant == "no_admin":
            text = (
                "The scanner needs admin elevation to work properly.\n"
                "Please enable 'Request admin on startup' option in settings, then restart the script.\n"
                "Or run script as admin by any other way, for example right click - run as admin.\n\n"
                "Want to run it without admin? Offline scanner does not need it, it just reads images from folder."
            )
        else:
            text = "Not implemented"

        tb.Label(win, text=text).pack(padx=20, pady=15)

        def close(_=None):
            win.destroy()

        btn = tb.Button(win, text="OK", width=12, command=close)
        btn.pack(pady=10)

        btn.focus_set()
        win.bind("<Return>", close)
        win.bind("<Escape>", close)

        self._center_popup(win)
        self.root.wait_window(win)

    def _center_popup(self, win):
        self.root.update_idletasks()
        x = self.root.winfo_x() + self.root.winfo_width() // 2 - win.winfo_reqwidth() // 2
        y = self.root.winfo_y() + self.root.winfo_height() // 2 - win.winfo_reqheight() // 2
        win.geometry(f"+{x}+{y}")

    # ======================================================================
    # Periodic UI Update
    # ======================================================================
    def _blink_loop(self):
        if Settings.calibration_done:
            self.recalibrate_button.config(bootstyle="primary")
            return
        interval = 700
        if self._blink_state:
            self.recalibrate_button.config(bootstyle="danger")
            interval *= 2
        else:
            self.recalibrate_button.config(bootstyle="primary")
        self._blink_state = not self._blink_state

        self.root.after(interval, self._blink_loop)

    def _on_window_focus(self, event=None):
        if event is not None and event.widget != self.root:
            return

        focused = self.root.focus_displayof() is not None
        if focused != self._mini_window_focused:
            self._mini_window_focused = focused
            if self._is_mini:
                self._refresh_mini_status_focus()

    def _schedule_pathfinder_rerun(self, delay=600):
        if self.last_map is None:
            return
        if self._delayed_pathfinder_id is not None:
            self.root.after_cancel(self._delayed_pathfinder_id)
        self._delayed_pathfinder_id = self.root.after(delay, self.rerun_pathfinder)

    def _check_update(self):
        def task():
            try:
                time.sleep(1)
                check_for_update(self.log)
            except Exception as e:
                self.log(f"Update check error: {e}")

        threading.Thread(target=task, daemon=True).start()

    def _initiate_keyboard_listener(self):
        hotkeys = [
            ("auto", Settings.keyboard_input_autoscanner),
            ("halfauto", Settings.keyboard_input_halfautoscanner),
            ("fake_map", Settings.keyboard_input_fake_map),
            ("switch_score", Settings.keyboard_input_switch_score),
        ]
        if Settings.keyboard_input:
            try:
                self._kb_listener = KeyboardListener(
                    hotkeys=hotkeys,
                    on_trigger=self._on_keyboard_action
                )
                self._kb_listener.start()
            except ValueError as e:
                self._kb_listener = None
                self.log(f"Keyboard detection inactive due to the error: {e}")
        else:
            self._kb_listener = None

    def _on_keyboard_action(self, action):
        self.root.after(0, lambda: self._handle_keyboard_action(action))

    def _refresh_mini_status_score(self):
        self.mini_status_score.configure(text=str(ScoreTable.active_table))
        self._fit_mini_status_fonts()

    def _handle_keyboard_action(self, action):
        if action == "auto":
            self.start_automatic_pipeline(from_key=True)
        elif action == "halfauto":
            self.start_halfauto_pipeline(from_key=True)
        elif action == "fake_map" and Settings.testmode:
            self.open_fake_map_window()
        elif action == "switch_score":
            next_table = ScoreTable.active_table % TABLES_PER_SEASON + 1
            self._on_score_mode_change(next_table)
            self._refresh_mini_status_score()

    def shutdown(self):
        if self._kb_listener:
            self._kb_listener.stop()
