"""GTA VI DAZ3D Hair Studio — 60 FPS Interactive Converter, Sculptor, Physics Tester & Exporter.

Launch via HairStudio.cmd or:
    .venv\\Scripts\\python.exe -B hair_studio.py

Self-check mode (headless verification):
    .venv\\Scripts\\python.exe -B hair_studio.py --check
"""
from __future__ import annotations

import json
import math
import pathlib
import sys
import time
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, ttk
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageTk

import daz_hair as DH
import hair_physics as HP
import hair_render as HR
import hair_strands as HS

ROOT = pathlib.Path(__file__).resolve().parent
DEFAULT_OUT = ROOT / "work" / "hair_studio_outputs"

# Dark theme palette
BG = "#14161a"
PANEL = "#1b1e24"
CARD = "#232730"
FG = "#e6e9ef"
MUTED = "#8d95a5"
ACCENT = "#4f9cf9"
GREEN = "#38c172"
AMBER = "#f59e0b"
PURPLE = "#a855f7"


def _scrollable_tab(notebook: ttk.Notebook, title: str) -> tk.Frame:
    """Create a vertically scrollable tab frame for clean, uncrowded controls."""
    outer = tk.Frame(notebook, bg=PANEL)
    notebook.add(outer, text=title)
    canvas = tk.Canvas(outer, bg=PANEL, highlightthickness=0)
    sb = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
    inner = tk.Frame(canvas, bg=PANEL)
    inner.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
    win = canvas.create_window((0, 0), window=inner, anchor="nw")
    canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))
    canvas.configure(yscrollcommand=sb.set)
    canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    sb.pack(side=tk.RIGHT, fill=tk.Y)

    # Mousewheel scrolling ONLY while pointer is inside this sidebar tab (cleanly unbinds on Leave!)
    def _on_wheel(e):
        canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")
        return "break"
    canvas.bind("<Enter>", lambda _e: canvas.bind_all("<MouseWheel>", _on_wheel))
    canvas.bind("<Leave>", lambda _e: canvas.unbind_all("<MouseWheel>"))
    return inner


class HairStudioApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("GTA VI DAZ3D Hair Studio — Native .strands Converter, Sculptor & Physics Lab")
        self.root.geometry("1360x860")
        self.root.configure(bg=BG)

        # Unified camera state matching mesh.camera() EXACTLY
        self.cam_yaw = 28.0       # deg (0=Front, +90=Right profile, 180=Back)
        self.cam_pitch = 8.0      # deg (+ tilts head down / looks from above)
        self.cam_zoom = 1.15
        self.cam_pan = [0.0, 0.02]
        self.canvas_w = 880
        self.canvas_h = 780

        # Core hair state
        self.character = tk.StringVar(value="Lucia")
        self.source_label = tk.StringVar(value="AK Sharp (G8F)")
        self.tool_mode = tk.StringVar(value="orbit")
        self.status_var = tk.StringVar(value="Ready")

        self.scalp0: Optional[DH.ScalpSurface] = None
        self.scalp1: Optional[DH.ScalpSurface] = None
        self.raw_chunks: List[np.ndarray] = []
        self.guides_cm: Optional[np.ndarray] = None
        self._base_guides_rage: Optional[np.ndarray] = None  # Aligned+snapped guides BEFORE sculpt_delta
        self.guides_rage: Optional[np.ndarray] = None
        self.sculpt_delta: Optional[np.ndarray] = None
        self.undo_stack: List[np.ndarray] = []
        self.redo_stack: List[np.ndarray] = []
        self.tf = DH.HairTransform()

        # Precomputed barycentric tessellation caches (1.5 ms live sculpt & live physics!)
        self._cached_b4: Optional[np.ndarray] = None
        self._tess_fast: Optional[HR.TessellationCache] = None
        self._tess_hq: Optional[HR.TessellationCache] = None
        self._stock_strands_cache: Dict[str, List[np.ndarray]] = {}
        self.custom_root_rgb: Optional[Tuple[float, float, float]] = None
        self.custom_tip_rgb: Optional[Tuple[float, float, float]] = None
        self._last_mouse_xy = (400.0, 360.0)

        # Physics state
        self.sim: Optional[HP.HairPhysicsSim] = None
        self.sim_running = False
        self.sim_shake = False
        self.sim_frame = 0
        self.last_render_ms = 0.0

        # Coalesced 60 FPS scheduler + idle HQ snap
        self._draw_job = None
        self._hq_job = None
        self._photo = None
        self._img_item = None
        self._brush_oval = None
        self._drag_start = None
        self._drag_mode = None

        self._build_ui()
        self.load_character_and_default_hair("Lucia")

    # ── UI Construction ──────────────────────────────────────────────────────
    def _build_ui(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("TFrame", background=PANEL)
        style.configure("TLabel", background=PANEL, foreground=FG, font=("Segoe UI", 9))
        style.configure("TNotebook", background=BG, borderwidth=0)
        style.configure("TNotebook.Tab", background=CARD, foreground=FG, padding=(9, 5))
        style.map("TNotebook.Tab", background=[("selected", ACCENT)], foreground=[("selected", "#ffffff")])

        # Top toolbar
        top = tk.Frame(self.root, bg=CARD, height=42)
        top.pack(side=tk.TOP, fill=tk.X)

        tk.Label(top, text="Character:", bg=CARD, fg=MUTED, font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=(10, 4))
        for ch in ("Jason", "Lucia"):
            tk.Radiobutton(
                top, text=ch, variable=self.character, value=ch,
                command=lambda c=ch: self.load_character_and_default_hair(c),
                bg=CARD, fg=FG, selectcolor=ACCENT, activebackground=CARD, indicatoron=False, padx=10, pady=3
            ).pack(side=tk.LEFT, padx=2, pady=5)

        tk.Label(top, text="Tool:", bg=CARD, fg=MUTED, font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=(14, 4))
        tools = [
            ("orbit", "Orbit (Q)"),
            ("comb", "Comb (G)"),
            ("puff", "Puff (P)"),
            ("smooth", "Smooth (S)"),
            ("trim", "Trim (T)"),
            ("clump", "Clump (C)"),
            ("flatten", "Flatten (F)"),
        ]
        for key, lbl in tools:
            tk.Radiobutton(
                top, text=lbl, variable=self.tool_mode, value=key,
                command=self._on_tool_change,
                bg=CARD, fg=FG, selectcolor=ACCENT, activebackground=CARD, indicatoron=False, padx=7, pady=3
            ).pack(side=tk.LEFT, padx=1, pady=5)

        tk.Label(top, text="View:", bg=CARD, fg=MUTED, font=("Segoe UI", 9)).pack(side=tk.LEFT, padx=(14, 4))
        for lbl, y, p in [("Front", 0, 5), ("3/4", 28, 8), ("Side", 88, 5), ("Back", 180, 8), ("Top", 0, 75)]:
            tk.Button(
                top, text=lbl, command=lambda yy=y, pp=p: self._set_cam(yy, pp),
                bg=PANEL, fg=FG, relief=tk.FLAT, padx=7, pady=2
            ).pack(side=tk.LEFT, padx=1, pady=5)

        tk.Button(top, text="Redo", command=self.redo_sculpt, bg=PANEL, fg=FG, relief=tk.FLAT, padx=7, pady=2).pack(side=tk.RIGHT, padx=(2, 8), pady=5)
        tk.Button(top, text="Undo", command=self.undo_sculpt, bg=PANEL, fg=FG, relief=tk.FLAT, padx=7, pady=2).pack(side=tk.RIGHT, padx=2, pady=5)

        # Main split
        body = tk.Frame(self.root, bg=BG)
        body.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        self.canvas = tk.Canvas(body, bg="#16191f", highlightthickness=0, cursor="fleur")
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.canvas.bind("<Configure>", self._on_resize)
        self.canvas.bind("<ButtonPress-1>", self._on_lmb_down)
        self.canvas.bind("<B1-Motion>", self._on_lmb_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_mouse_up)
        self.canvas.bind("<ButtonPress-2>", self._on_pan_down)
        self.canvas.bind("<B2-Motion>", self._on_pan_drag)
        self.canvas.bind("<ButtonRelease-2>", self._on_mouse_up)
        self.canvas.bind("<ButtonPress-3>", self._on_pan_down)
        self.canvas.bind("<B3-Motion>", self._on_pan_drag)
        self.canvas.bind("<ButtonRelease-3>", self._on_mouse_up)
        self.canvas.bind("<Double-Button-3>", lambda _e: self._set_cam(28, 8, reset_pan=True))
        self.canvas.bind("<MouseWheel>", self._on_canvas_wheel)
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Leave>", lambda _e: self._hide_brush_cursor())

        # Keyboard shortcuts (guarded so typing in Entry boxes never triggers hotkeys)
        def _bind_key(seq, fn):
            def _h(e):
                if isinstance(e.widget, (tk.Entry, tk.Text, tk.Spinbox)):
                    return
                fn()
            self.root.bind(seq, _h)

        self.root.bind("<Control-z>", lambda _e: self.undo_sculpt())
        self.root.bind("<Control-y>", lambda _e: self.redo_sculpt())
        for ch, mode in [("q", "orbit"), ("g", "comb"), ("p", "puff"), ("s", "smooth"), ("t", "trim"), ("c", "clump"), ("f", "flatten")]:
            _bind_key(ch, lambda m=mode: self._select_tool(m))
        _bind_key("r", lambda: self._set_cam(28, 8, reset_pan=True))
        _bind_key("[", lambda: self._nudge_brush_radius(-8.0))
        _bind_key("]", lambda: self._nudge_brush_radius(+8.0))
        _bind_key("<space>", self.toggle_physics)
        for k, (yy, pp) in [("1", (0, 5)), ("2", (28, 8)), ("3", (88, 5)), ("4", (180, 8)), ("5", (0, 75))]:
            _bind_key(k, lambda y=yy, p=pp: self._set_cam(y, p))

        right = tk.Frame(body, bg=PANEL, width=400)
        right.pack(side=tk.RIGHT, fill=tk.Y)
        right.pack_propagate(False)

        nb = ttk.Notebook(right)
        nb.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        self._build_fit_tab(_scrollable_tab(nb, "1. Import & Fit"))
        self._build_sculpt_tab(_scrollable_tab(nb, "2. Sculpt"))
        self._build_look_tab(_scrollable_tab(nb, "3. Look & Render"))
        self._build_phys_export_tab(_scrollable_tab(nb, "4. Physics & Export"))

        # Bottom status bar
        bar = tk.Frame(self.root, bg=CARD, height=26)
        bar.pack(side=tk.BOTTOM, fill=tk.X)
        tk.Label(bar, textvariable=self.status_var, bg=CARD, fg=FG, anchor="w", font=("Consolas", 9)).pack(side=tk.LEFT, padx=10)
        tk.Label(bar, text="LMB: Orbit/Brush | Alt+LMB: Orbit | RMB/MMB: Pan | Wheel: Zoom | R: Reset Cam", bg=CARD, fg=MUTED, font=("Segoe UI", 8)).pack(side=tk.RIGHT, padx=10)

    def _section(self, parent, title: str) -> None:
        tk.Label(parent, text=title, bg=PANEL, fg=ACCENT, anchor="w", font=("Segoe UI", 9, "bold")).pack(fill=tk.X, padx=10, pady=(10, 2))

    def _slider(self, parent, label: str, var: tk.DoubleVar, lo: float, hi: float, res: float, cb) -> None:
        default_val = float(var.get())
        row = tk.Frame(parent, bg=PANEL)
        row.pack(fill=tk.X, padx=8, pady=1)
        lbl_w = tk.Label(row, text=label, bg=PANEL, fg=FG, width=16, anchor="w", font=("Segoe UI", 8))
        lbl_w.pack(side=tk.LEFT)
        val_lbl = tk.Label(row, text=f"{var.get():.2f}", bg=PANEL, fg=ACCENT, width=7, anchor="e", font=("Consolas", 8))
        val_lbl.pack(side=tk.RIGHT)
        def _on_move(_v):
            val_lbl.config(text=f"{var.get():.2f}")
            cb()
        def _reset(_e):
            var.set(default_val)
            cb()
        lbl_w.bind("<Double-Button-1>", _reset)
        val_lbl.bind("<Double-Button-1>", _reset)
        sc = tk.Scale(
            row, variable=var, from_=lo, to=hi, resolution=res, orient=tk.HORIZONTAL,
            showvalue=False, bg=PANEL, fg=FG, troughcolor=CARD, highlightthickness=0, command=_on_move
        )
        sc.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4)
        var.trace_add("write", lambda *_: val_lbl.config(text=f"{var.get():.2f}"))

    def _build_fit_tab(self, tab: tk.Frame) -> None:
        self._section(tab, "DAZ3D Hair Source")
        r1 = tk.Frame(tab, bg=PANEL)
        r1.pack(fill=tk.X, padx=8, pady=3)
        tk.Button(r1, text="Import DAZ (.rar/.zip/.dsf/.obj)…", command=self.import_daz_file, bg=ACCENT, fg="#fff", relief=tk.FLAT, pady=5).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 3))
        tk.Button(r1, text="Auto-Fit Scalp", command=self.run_auto_fit, bg=GREEN, fg="#fff", relief=tk.FLAT, pady=5).pack(side=tk.LEFT, fill=tk.X, expand=True)

        r2 = tk.Frame(tab, bg=PANEL)
        r2.pack(fill=tk.X, padx=8, pady=2)
        tk.Button(r2, text="Relax / Gravity Drape (30f)", command=self.relax_gravity_drape, bg=PURPLE, fg="#fff", relief=tk.FLAT, pady=4).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 3))
        tk.Button(r2, text="Reset Fit", command=self.run_auto_fit, bg=CARD, fg=FG, relief=tk.FLAT, pady=4).pack(side=tk.LEFT, padx=2)

        # Quick Style Presets
        p_row = tk.Frame(tab, bg=PANEL)
        p_row.pack(fill=tk.X, padx=8, pady=3)
        tk.Label(p_row, text="Style:", bg=PANEL, fg=MUTED, font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=(2, 4))
        for lbl, ln, pf, dr in [("Default", 1.0, 0.0, 0.0), ("Soft", 1.05, -2.0, 14.0), ("Voluminous", 1.12, 10.0, 4.0), ("Short Crop", 0.65, -2.0, 3.0)]:
            tk.Button(p_row, text=lbl, command=lambda a=ln, b=pf, c=dr: self._apply_style_preset(a, b, c), bg=CARD, fg=FG, relief=tk.FLAT, padx=6, pady=2, font=("Segoe UI", 8)).pack(side=tk.LEFT, padx=2)

        tk.Label(tab, textvariable=self.source_label, bg=PANEL, fg=MUTED, anchor="w", font=("Consolas", 8)).pack(fill=tk.X, padx=10, pady=(2, 4))

        self.v_ox = tk.DoubleVar(value=0.0)
        self.v_oy = tk.DoubleVar(value=-25.0)
        self.v_oz = tk.DoubleVar(value=-985.0)
        self.v_uniform = tk.BooleanVar(value=True)
        self.v_sx = tk.DoubleVar(value=0.95)
        self.v_sy = tk.DoubleVar(value=0.95)
        self.v_sz = tk.DoubleVar(value=0.95)
        self.v_pitch = tk.DoubleVar(value=0.0)
        self.v_yaw = tk.DoubleVar(value=0.0)
        self.v_roll = tk.DoubleVar(value=0.0)
        self.v_len = tk.DoubleVar(value=1.0)
        self.v_puff = tk.DoubleVar(value=0.0)
        self.v_droop = tk.DoubleVar(value=0.0)
        self.v_curl_amp = tk.DoubleVar(value=0.0)
        self.v_curl_freq = tk.DoubleVar(value=3.5)
        self.v_tip_flare = tk.DoubleVar(value=0.0)
        self.v_snap = tk.BooleanVar(value=True)
        self.v_S = tk.IntVar(value=600)
        self.v_K = tk.IntVar(value=16)

        self._section(tab, "Position, Scale & Rotation")
        self._slider(tab, "Offset X (mm)", self.v_ox, -80.0, 80.0, 0.5, self._apply_transform_fast)
        self._slider(tab, "Offset Y (mm)", self.v_oy, -150.0, 100.0, 0.5, self._apply_transform_fast)
        self._slider(tab, "Offset Z (mm)", self.v_oz, -1250.0, -800.0, 1.0, self._apply_transform_fast)

        tk.Checkbutton(tab, text="Lock Uniform Scale (X=Y=Z)", variable=self.v_uniform, bg=PANEL, fg=FG, selectcolor=CARD, activebackground=PANEL).pack(anchor="w", padx=10, pady=2)
        self._slider(tab, "Scale X (Width)", self.v_sx, 0.70, 1.30, 0.005, lambda: self._on_scale_change("x"))
        self._slider(tab, "Scale Y (Depth)", self.v_sy, 0.70, 1.30, 0.005, lambda: self._on_scale_change("y"))
        self._slider(tab, "Scale Z (Height)", self.v_sz, 0.70, 1.30, 0.005, lambda: self._on_scale_change("z"))

        self._slider(tab, "Pitch X (°)", self.v_pitch, -30.0, 30.0, 0.5, self._apply_transform_fast)
        self._slider(tab, "Yaw Z (°)", self.v_yaw, -30.0, 30.0, 0.5, self._apply_transform_fast)
        self._slider(tab, "Roll Y (°)", self.v_roll, -30.0, 30.0, 0.5, self._apply_transform_fast)

        self._section(tab, "Global Hair Shaping")
        self._slider(tab, "Length Scale", self.v_len, 0.25, 2.20, 0.02, self._apply_transform_fast)
        self._slider(tab, "Volume / Puff mm", self.v_puff, -15.0, 30.0, 0.5, self._apply_transform_fast)
        self._slider(tab, "Gravity Droop mm", self.v_droop, -15.0, 45.0, 0.5, self._apply_transform_fast)
        self._slider(tab, "Tip Flare / Spike", self.v_tip_flare, -12.0, 18.0, 0.5, self._apply_transform_fast)
        self._slider(tab, "Curl / Wave mm", self.v_curl_amp, 0.0, 12.0, 0.25, self._apply_transform_fast)
        self._slider(tab, "Curl Freq (0xFE)", self.v_curl_freq, 1.0, 10.0, 0.25, self._apply_transform_fast)
        tk.Checkbutton(tab, text="Snap Roots to Exact Scalp Surface", variable=self.v_snap, command=self._apply_transform_fast, bg=PANEL, fg=FG, selectcolor=CARD, activebackground=PANEL).pack(anchor="w", padx=10, pady=3)

        self._section(tab, "Guide Resolution (LOD0)")
        gk = tk.Frame(tab, bg=PANEL)
        gk.pack(fill=tk.X, padx=10, pady=4)
        tk.Label(gk, text="Guides S:", bg=PANEL, fg=FG).pack(side=tk.LEFT)
        tk.Spinbox(gk, from_=100, to=2000, increment=100, textvariable=self.v_S, width=6, bg=CARD, fg=FG, relief=tk.FLAT).pack(side=tk.LEFT, padx=4)
        tk.Label(gk, text="Ctrl K:", bg=PANEL, fg=FG).pack(side=tk.LEFT, padx=(8, 0))
        tk.Spinbox(gk, from_=6, to=32, increment=2, textvariable=self.v_K, width=4, bg=CARD, fg=FG, relief=tk.FLAT).pack(side=tk.LEFT, padx=4)
        tk.Button(gk, text="Apply", command=self.resample_guides, bg=ACCENT, fg="#fff", relief=tk.FLAT, padx=10).pack(side=tk.RIGHT)

    def _build_sculpt_tab(self, tab: tk.Frame) -> None:
        self._section(tab, "3D Hair Grooming Brushes")
        tk.Label(tab, text="Tip: Hold Alt + Left-Drag anytime to Orbit while sculpting!", bg=PANEL, fg=MUTED, anchor="w", font=("Segoe UI", 8)).pack(fill=tk.X, padx=10, pady=(0, 6))

        self.v_brush_r = tk.DoubleVar(value=48.0)
        self.v_brush_str = tk.DoubleVar(value=0.65)
        self.v_mirror = tk.BooleanVar(value=True)

        self._slider(tab, "Brush Radius px", self.v_brush_r, 12.0, 160.0, 1.0, lambda: None)
        self._slider(tab, "Brush Strength", self.v_brush_str, 0.05, 1.0, 0.05, lambda: None)
        tk.Checkbutton(tab, text="Mirror L ↔ R Symmetry (X-axis)", variable=self.v_mirror, bg=PANEL, fg=FG, selectcolor=CARD, activebackground=PANEL).pack(anchor="w", padx=10, pady=4)

        bgrid = tk.Frame(tab, bg=PANEL)
        bgrid.pack(fill=tk.X, padx=8, pady=6)
        descs = [
            ("comb", "Comb / Grab (G)", "Drag strands smoothly in screen plane"),
            ("puff", "Puff / Volume (P)", "Drag up/down to inflate or deflate locks"),
            ("smooth", "Smooth (S)", "Relax kinks and smooth spiky tips"),
            ("trim", "Trim / Grow (T)", "Drag down to shorten, up to lengthen"),
            ("clump", "Pinch / Clump (C)", "Pull nearby strands together into locks"),
            ("flatten", "Flatten to Scalp (F)", "Push stray hairs gently toward the head"),
        ]
        for key, title, hint in descs:
            row = tk.Frame(bgrid, bg=CARD)
            row.pack(fill=tk.X, pady=2)
            tk.Button(row, text=title, width=18, command=lambda m=key: self._select_tool(m), bg=PANEL, fg=ACCENT, relief=tk.FLAT, pady=3).pack(side=tk.LEFT, padx=4, pady=3)
            tk.Label(row, text=hint, bg=CARD, fg=MUTED, font=("Segoe UI", 8), anchor="w").pack(side=tk.LEFT, padx=4)

        act = tk.Frame(tab, bg=PANEL)
        act.pack(fill=tk.X, padx=8, pady=8)
        tk.Button(act, text="Undo (Ctrl+Z)", command=self.undo_sculpt, bg=CARD, fg=FG, relief=tk.FLAT, pady=5).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)
        tk.Button(act, text="Redo (Ctrl+Y)", command=self.redo_sculpt, bg=CARD, fg=FG, relief=tk.FLAT, pady=5).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)
        tk.Button(act, text="Reset Sculpt", command=self.reset_sculpt, bg=AMBER, fg="#111", relief=tk.FLAT, pady=5).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)

    def _build_look_tab(self, tab: tk.Frame) -> None:
        self._section(tab, "Hair Color & Ombre")
        self.v_color = tk.StringVar(value="Dark Espresso")
        cb = ttk.Combobox(tab, textvariable=self.v_color, values=list(HR.HAIR_PRESETS.keys()), state="readonly")
        cb.pack(fill=tk.X, padx=10, pady=3)
        cb.bind("<<ComboboxSelected>>", lambda _e: self._clear_custom_colors_and_draw())

        crow = tk.Frame(tab, bg=PANEL)
        crow.pack(fill=tk.X, padx=8, pady=4)
        tk.Button(crow, text="Pick Root Color…", command=self.pick_root_color, bg=CARD, fg=FG, relief=tk.FLAT, pady=4).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)
        tk.Button(crow, text="Pick Tip Color…", command=self.pick_tip_color, bg=CARD, fg=FG, relief=tk.FLAT, pady=4).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)
        tk.Button(crow, text="Reset", command=self._clear_custom_colors_and_draw, bg=CARD, fg=MUTED, relief=tk.FLAT, padx=8, pady=4).pack(side=tk.LEFT, padx=2)

        self._section(tab, "In-Game .strands Width, Taper & Clump")
        self.v_gpu_strands = tk.DoubleVar(value=18000.0)
        self.v_strand_rad = tk.DoubleVar(value=0.22)  # SYS+0xF0 base radius mm
        self.v_root_scale = tk.DoubleVar(value=0.90)  # SYS+0x124 root scale (0..1)
        self.v_tip_scale = tk.DoubleVar(value=0.35)   # SYS+0x125 tip scale (0..1)
        self.v_clump_rad = tk.DoubleVar(value=3.0)    # SYS+0xFA clump radius mm
        self.v_clump = tk.DoubleVar(value=0.52)       # GFX+0x90 envelope
        self.v_frizz = tk.DoubleVar(value=1.2)        # SYS+0xFC frizz amp mm
        self.v_sheen = tk.DoubleVar(value=0.26)
        self.v_rough = tk.DoubleVar(value=0.38)
        self.v_root_dk = tk.DoubleVar(value=0.18)
        self.v_cast_sh = tk.DoubleVar(value=0.24)
        self.v_crev_ao = tk.DoubleVar(value=0.28)
        self.v_light = tk.DoubleVar(value=28.0)
        self.v_ssaa = tk.IntVar(value=2)

        self._slider(tab, "HQ Strands", self.v_gpu_strands, 2000.0, 36000.0, 1000.0, self._invalidate_child_and_draw)
        self._slider(tab, "Strand Rad (0xF0)", self.v_strand_rad, 0.10, 0.55, 0.01, lambda: self._schedule_redraw(interactive=True))
        self._slider(tab, "Root Scale (0x124)", self.v_root_scale, 0.15, 1.00, 0.02, lambda: self._schedule_redraw(interactive=True))
        self._slider(tab, "Tip Scale (0x125)", self.v_tip_scale, 0.00, 1.00, 0.02, lambda: self._schedule_redraw(interactive=True))
        self._slider(tab, "Clump Rad (0xFA)", self.v_clump_rad, 0.5, 8.0, 0.25, self._invalidate_child_and_draw)
        self._slider(tab, "Clump Lock (0x90)", self.v_clump, 0.0, 0.90, 0.05, self._invalidate_child_and_draw)
        self._slider(tab, "Frizz Amp (0xFC)", self.v_frizz, 0.0, 4.0, 0.1, self._invalidate_child_and_draw)
        self._slider(tab, "Specular Sheen", self.v_sheen, 0.0, 0.80, 0.02, lambda: self._schedule_redraw(interactive=True))
        self._slider(tab, "Roughness", self.v_rough, 0.10, 0.90, 0.05, lambda: self._schedule_redraw(interactive=True))
        self._slider(tab, "Root Darkness", self.v_root_dk, 0.0, 0.65, 0.05, lambda: self._schedule_redraw(interactive=True))
        self._slider(tab, "Forehead Shadow", self.v_cast_sh, 0.0, 0.60, 0.02, lambda: self._schedule_redraw(interactive=True))
        self._slider(tab, "Hair Crevice AO", self.v_crev_ao, 0.0, 0.65, 0.02, lambda: self._schedule_redraw(interactive=True))
        self._slider(tab, "Light Angle (°)", self.v_light, -180.0, 180.0, 5.0, lambda: self._schedule_redraw(interactive=True))

        self._section(tab, "Viewport & Debug Overlays")
        self.v_bg = tk.StringVar(value="Studio Dark")
        self.v_show_head = tk.BooleanVar(value=True)
        self.v_show_eyes = tk.BooleanVar(value=True)
        self.v_guides_only = tk.BooleanVar(value=False)
        self.v_show_stock = tk.BooleanVar(value=False)
        self.v_dbg_roots = tk.BooleanVar(value=False)
        self.v_dbg_b4 = tk.BooleanVar(value=False)

        bg_cb = ttk.Combobox(tab, textvariable=self.v_bg, values=list(HR.BG_THEMES.keys()), state="readonly")
        bg_cb.pack(fill=tk.X, padx=10, pady=3)
        bg_cb.bind("<<ComboboxSelected>>", lambda _e: self._schedule_redraw(interactive=False))

        for txt, var in [
            ("Show Textured Head", self.v_show_head),
            ("Show Eyeballs", self.v_show_eyes),
            ("Guides Only (Fast Wire Preview)", self.v_guides_only),
            ("Compare: Show Stock GTA VI Hair Instead", self.v_show_stock),
            ("Debug: Show Scalp Roots (A6)", self.v_dbg_roots),
            ("Debug: Show B4 Root Triangulation", self.v_dbg_b4),
        ]:
            tk.Checkbutton(tab, text=txt, variable=var, command=lambda: self._schedule_redraw(interactive=False), bg=PANEL, fg=FG, selectcolor=CARD, activebackground=PANEL).pack(anchor="w", padx=10, pady=1)

        ss = tk.Frame(tab, bg=PANEL)
        ss.pack(fill=tk.X, padx=10, pady=4)
        tk.Label(ss, text="HQ Anti-Aliasing:", bg=PANEL, fg=MUTED).pack(side=tk.LEFT)
        for v, l in [(1, "1x (Fast)"), (2, "2x SSAA (Crisp)")]:
            tk.Radiobutton(ss, text=l, variable=self.v_ssaa, value=v, command=lambda: self._schedule_redraw(interactive=False), bg=PANEL, fg=FG, selectcolor=ACCENT, indicatoron=False, padx=8).pack(side=tk.LEFT, padx=3)

        tk.Button(tab, text="Save 4-Angle HQ Turntable Sheet (.png)…", command=self.save_turntable_sheet, bg=ACCENT, fg="#fff", relief=tk.FLAT, pady=6).pack(fill=tk.X, padx=10, pady=8)

    def _build_phys_export_tab(self, tab: tk.Frame) -> None:
        self._section(tab, "XPBD Hair Physics Simulator")
        self.v_mob = tk.DoubleVar(value=1.0)
        self.v_stiff_r = tk.DoubleVar(value=5.5)
        self.v_stiff_t = tk.DoubleVar(value=1.5)
        self.v_shape_k = tk.DoubleVar(value=0.35)
        self.v_damp = tk.DoubleVar(value=0.94)
        self.v_grav = tk.DoubleVar(value=-9.81)
        self.v_wind = tk.DoubleVar(value=0.0)

        self._slider(tab, "Tip Mobility B1.x", self.v_mob, 0.1, 2.0, 0.05, self._sync_phys_params)
        self._slider(tab, "Root Stiff B1.y", self.v_stiff_r, 0.5, 12.0, 0.25, self._sync_phys_params)
        self._slider(tab, "Tip Stiff B1.y", self.v_stiff_t, 0.1, 8.0, 0.25, self._sync_phys_params)
        self._slider(tab, "Shape Elasticity", self.v_shape_k, 0.05, 1.0, 0.05, self._sync_phys_params)
        self._slider(tab, "Damping", self.v_damp, 0.80, 0.99, 0.01, self._sync_phys_params)
        self._slider(tab, "Gravity Z (m/s²)", self.v_grav, -20.0, 0.0, 0.5, self._sync_phys_params)
        self._slider(tab, "Wind X (m/s²)", self.v_wind, -15.0, 15.0, 0.5, self._sync_phys_params)

        r1 = tk.Frame(tab, bg=PANEL)
        r1.pack(fill=tk.X, padx=8, pady=5)
        tk.Button(r1, text="▶ Play", command=self.start_physics, bg=GREEN, fg="#fff", relief=tk.FLAT, pady=5).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)
        tk.Button(r1, text="⏸ Pause", command=self.pause_physics, bg=AMBER, fg="#111", relief=tk.FLAT, pady=5).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)
        tk.Button(r1, text="↺ Reset", command=self.reset_physics, bg=CARD, fg=FG, relief=tk.FLAT, pady=5).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)

        r2 = tk.Frame(tab, bg=PANEL)
        r2.pack(fill=tk.X, padx=8, pady=3)
        self.btn_shake = tk.Button(r2, text="Head Shake: OFF", command=self.toggle_shake, bg=CARD, fg=FG, relief=tk.FLAT, pady=5)
        self.btn_shake.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)
        tk.Button(r2, text="Bake Pose → Rest", command=self.bake_physics_to_rest, bg=PURPLE, fg="#fff", relief=tk.FLAT, pady=5).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)

        tk.Button(tab, text="Run Automated Physics Test Suite", command=self.run_automated_physics_tests, bg=ACCENT, fg="#fff", relief=tk.FLAT, pady=5).pack(fill=tk.X, padx=10, pady=3)

        self._section(tab, "Export Native .strands & Barbershop Add-On")
        self.v_name = tk.StringVar(value="ak_sharp_lucia")
        self.v_display_name = tk.StringVar(value="AK Sharp")
        self.v_shop_cat = tk.StringVar(value="Standard")
        self.v_price = tk.IntVar(value=250)
        self.v_outdir = tk.StringVar(value=str(DEFAULT_OUT))

        for lbl, var in [("Asset ID:", self.v_name), ("Shop Name:", self.v_display_name)]:
            rw = tk.Frame(tab, bg=PANEL)
            rw.pack(fill=tk.X, padx=10, pady=1)
            tk.Label(rw, text=lbl, bg=PANEL, fg=MUTED, width=10, anchor="w", font=("Segoe UI", 8)).pack(side=tk.LEFT)
            tk.Entry(rw, textvariable=var, bg=CARD, fg=FG, insertbackground=FG, relief=tk.FLAT).pack(side=tk.LEFT, fill=tk.X, expand=True)

        cat_r = tk.Frame(tab, bg=PANEL)
        cat_r.pack(fill=tk.X, padx=10, pady=2)
        tk.Label(cat_r, text="Category:", bg=PANEL, fg=MUTED, width=10, anchor="w", font=("Segoe UI", 8)).pack(side=tk.LEFT)
        ttk.Combobox(cat_r, textvariable=self.v_shop_cat, values=list(DH.BARBER_CATEGORY_NODES.keys()), state="readonly", width=16).pack(side=tk.LEFT, padx=(0, 6))
        tk.Label(cat_r, text="$:", bg=PANEL, fg=MUTED, font=("Segoe UI", 8)).pack(side=tk.LEFT)
        tk.Spinbox(cat_r, from_=0, to=50000, increment=50, textvariable=self.v_price, width=6, bg=CARD, fg=FG, relief=tk.FLAT).pack(side=tk.LEFT, padx=2)

        tk.Entry(tab, textvariable=self.v_outdir, bg=CARD, fg=FG, insertbackground=FG, relief=tk.FLAT).pack(fill=tk.X, padx=10, pady=2)

        tk.Button(tab, text="Export Barbershop Add-On Bundle (Non-Destructive)", command=self.export_strands_package, bg=GREEN, fg="#fff", relief=tk.FLAT, pady=7, font=("Segoe UI", 9, "bold")).pack(fill=tk.X, padx=10, pady=5)
        ex = tk.Frame(tab, bg=PANEL)
        ex.pack(fill=tk.X, padx=8, pady=2)
        tk.Button(ex, text="Export .obj", command=self.export_obj_preview, bg=CARD, fg=FG, relief=tk.FLAT, pady=4).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)
        tk.Button(ex, text="Save Preset", command=self.save_preset, bg=CARD, fg=FG, relief=tk.FLAT, pady=4).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)
        tk.Button(ex, text="Load Preset", command=self.load_preset, bg=CARD, fg=FG, relief=tk.FLAT, pady=4).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)

        self.log_box = tk.Text(tab, bg=CARD, fg=FG, font=("Consolas", 8), height=11, relief=tk.FLAT, padx=6, pady=6)
        self.log_box.pack(fill=tk.BOTH, expand=True, padx=10, pady=6)
        self.log_box.insert("1.0", "Non-destructive export: writes loose RSC8 v0x6A .strands (LOD0-LOD3).\npacks.rpf is NEVER modified.\n")

    # ── Data Loading & Transform ─────────────────────────────────────────────
    def load_character_and_default_hair(self, who: str) -> None:
        self.pause_physics()
        self.scalp0, self.scalp1 = DH.load_gta_scalp(who)
        fig = "G8M" if who == "Jason" else "G8F"
        self.v_name.set(f"ak_sharp_{who.lower()}")
        try:
            self.raw_chunks = DH.load_ak_sharp_npz(fig)
            self.source_label.set(f"Source: AK Sharp {fig} ({sum(len(c) for c in self.raw_chunks):,} strands)")
        except Exception as e:
            self.status_var.set(f"Loaded {who} scalp (default hair missing: {e})")
            self.raw_chunks = []
            self.guides_cm = None
            self.guides_rage = None
            self._schedule_redraw(interactive=False)
            return
        self.resample_guides(auto_fit=True)

    def import_daz_file(self) -> None:
        p = filedialog.askopenfilename(
            title="Import DAZ3D dForce Hair (.rar, .zip, .dsf, .duf, .obj)",
            filetypes=[("DAZ Hair & Curves", "*.rar *.zip *.dsf *.duf *.obj"), ("All files", "*.*")],
        )
        if not p:
            return
        fp = pathlib.Path(p)
        fig_hint = "G8M" if self.character.get() == "Jason" else "G8F"
        try:
            self.raw_chunks = DH.load_daz_archive(fp, figure_hint=fig_hint)
            self.source_label.set(f"Source: {fp.name} ({sum(len(c) for c in self.raw_chunks):,} strands)")
            self.v_name.set(f"{fp.stem}_{self.character.get().lower()}")
            self.resample_guides(auto_fit=True)
        except Exception as e:
            messagebox.showerror("Import Failed", str(e))

    def _apply_style_preset(self, length: float, puff: float, droop: float) -> None:
        self.v_len.set(length)
        self.v_puff.set(puff)
        self.v_droop.set(droop)
        self._apply_transform(interactive=False)

    def _nudge_brush_radius(self, delta: float) -> None:
        r = max(12.0, min(160.0, float(self.v_brush_r.get()) + delta))
        self.v_brush_r.set(r)
        self._update_brush_cursor(*self._last_mouse_xy)

    def toggle_physics(self) -> None:
        if self.sim_running:
            self.pause_physics()
        else:
            self.start_physics()

    def resample_guides(self, auto_fit: bool = False) -> None:
        if not self.raw_chunks:
            return
        self.pause_physics()
        sel = DH.select_clump_guides(self.raw_chunks, target_S=int(self.v_S.get()), target_K=int(self.v_K.get()))
        self.guides_cm = sel.guides_cm
        self.guide_member_counts = sel.member_counts
        self.guide_clump_radii_mm = sel.clump_radii_mm
        self.groom_profile = DH.analyze_daz_groom(self.raw_chunks)
        self.sculpt_delta = np.zeros_like(self.guides_cm)
        self.undo_stack.clear()
        self.redo_stack.clear()
        if auto_fit:
            self.run_auto_fit()
        else:
            self._apply_transform(interactive=False)

    def run_auto_fit(self) -> None:
        if self.guides_cm is None or self.scalp0 is None:
            return
        self.pause_physics()
        tf = DH.auto_fit_to_scalp(self.guides_cm, self.scalp0)
        if getattr(self, "groom_profile", None) is not None:
            tf = DH.apply_profile_to_transform(tf, self.groom_profile)
            if hasattr(self, "v_rad_mm"):
                self.v_rad_mm.set(round(tf.strand_radius_mm, 3))
            if hasattr(self, "v_root_w"):
                self.v_root_w.set(round(tf.root_width_scale, 2))
            if hasattr(self, "v_tip_w"):
                self.v_tip_w.set(round(tf.tip_width_scale, 2))
            if hasattr(self, "v_clump_str"):
                self.v_clump_str.set(round(tf.clump_strength, 2))
            if hasattr(self, "v_frizz"):
                self.v_frizz.set(round(tf.frizz_amp_mm, 2))
        self.v_ox.set(round(tf.offset_mm[0], 2))
        self.v_oy.set(round(tf.offset_mm[1], 2))
        self.v_oz.set(round(tf.offset_mm[2], 2))
        self.v_sx.set(round(tf.scale[0], 4))
        self.v_sy.set(round(tf.scale[1], 4))
        self.v_sz.set(round(tf.scale[2], 4))
        self.v_pitch.set(round(tf.rot_deg[0], 2))
        self.v_roll.set(round(tf.rot_deg[1], 2))
        self.v_yaw.set(round(tf.rot_deg[2], 2))
        self._apply_transform(interactive=False)

    def _on_scale_change(self, axis: str) -> None:
        if self.v_uniform.get():
            val = {"x": self.v_sx, "y": self.v_sy, "z": self.v_sz}[axis].get()
            for v in (self.v_sx, self.v_sy, self.v_sz):
                if abs(v.get() - val) > 1e-6:
                    v.set(val)
        self._apply_transform_fast()

    def _current_tf(self) -> DH.HairTransform:
        return DH.HairTransform(
            offset_mm=(float(self.v_ox.get()), float(self.v_oy.get()), float(self.v_oz.get())),
            scale=(float(self.v_sx.get()), float(self.v_sy.get()), float(self.v_sz.get())),
            rot_deg=(float(self.v_pitch.get()), float(self.v_roll.get()), float(self.v_yaw.get())),
            length_scale=float(self.v_len.get()),
            volume_puff=float(self.v_puff.get()),
            gravity_droop=float(self.v_droop.get()),
            curl_amp_mm=float(self.v_curl_amp.get()),
            curl_freq=float(self.v_curl_freq.get()),
            tip_flare=float(self.v_tip_flare.get()),
            snap_roots=bool(self.v_snap.get()),
            guide_count=int(self.v_S.get()),
            control_points=int(self.v_K.get()),
            strand_radius_mm=float(self.v_strand_rad.get()),
            root_width_scale=float(self.v_root_scale.get()),
            tip_width_scale=float(self.v_tip_scale.get()),
            clump_radius_mm=float(self.v_clump_rad.get()),
            frizz_amp_mm=float(self.v_frizz.get()),
            clump_strength=float(self.v_clump.get()),
            mobility_tip=float(self.v_mob.get()),
            stiffness_root=float(self.v_stiff_r.get()),
            stiffness_tip=float(self.v_stiff_t.get()),
        )

    def _apply_transform_fast(self) -> None:
        self._apply_transform(interactive=True)

    def _apply_transform(self, interactive: bool = False) -> None:
        if self.guides_cm is None or self.scalp0 is None:
            return
        self.tf = self._current_tf()
        pts = DH.daz_cm_to_rage_m(self.guides_cm, self.tf)
        if self.tf.snap_roots:
            bind0 = DH.bind_roots_to_scalp(pts[:, 0, :], self.scalp0, k_candidates=6 if interactive else 12)
            pts = pts + (bind0["anchors"] - pts[:, 0, :])[:, None, :]
        self._base_guides_rage = pts
        if self.sculpt_delta is not None and self.sculpt_delta.shape == pts.shape:
            self.guides_rage = pts + self.sculpt_delta
        else:
            self.guides_rage = pts.copy()
        self._cached_b4 = None
        self._tess_fast = None
        self._tess_hq = None
        self.sim = None
        self._schedule_redraw(interactive=interactive)

    def _apply_sculpt_only(self, interactive: bool = True) -> None:
        """Ultra-fast sculpt update: keeps _base_guides_rage, B4, and TessellationCache intact!"""
        if self._base_guides_rage is None or self.sculpt_delta is None:
            return
        self.guides_rage = self._base_guides_rage + self.sculpt_delta
        self.sim = None
        self._schedule_redraw(interactive=interactive)

    def relax_gravity_drape(self) -> None:
        """Run 24 frames of gentle XPBD gravity drape + 1 smooth pass to soften stiff DAZ hair without kinks."""
        if self.guides_rage is None or self.scalp0 is None or self.sculpt_delta is None:
            return
        self.pause_physics()
        self._build_sim()
        if self.sim is None:
            return
        self.undo_stack.append(self.sculpt_delta.copy())
        self.redo_stack.clear()
        self.sim.params.shape_stiffness = 0.55
        self.sim.params.damping = 0.85
        self.sim.params.gravity_z = -6.0
        for _ in range(24):
            self.sim.step(1.0 / 60.0)
        draped = self.sim.pos.copy()
        # One gentle Laplacian smoothing pass along each strand (keeps root & tip clean, removes any kinks)
        draped[:, 1:-1, :] = 0.25 * draped[:, :-2, :] + 0.50 * draped[:, 1:-1, :] + 0.25 * draped[:, 2:, :]
        delta = draped - self.guides_rage
        delta[:, 0, :] = 0.0
        self.sculpt_delta += delta
        self.sim = None
        self._apply_sculpt_only(interactive=False)
        self.status_var.set("Relaxed hair smoothly with gentle gravity drape (Ctrl+Z to undo)")

    # ── 3D Sculpting Brushes (Unified Exact Camera Projection!) ──────────────
    def _select_tool(self, mode: str) -> None:
        self.tool_mode.set(mode)
        self._on_tool_change()

    def _on_tool_change(self) -> None:
        if self.tool_mode.get() == "orbit":
            self.canvas.config(cursor="fleur")
            self._hide_brush_cursor()
        else:
            self.canvas.config(cursor="crosshair")

    def undo_sculpt(self) -> None:
        if self.undo_stack and self.sculpt_delta is not None:
            self.redo_stack.append(self.sculpt_delta.copy())
            self.sculpt_delta = self.undo_stack.pop()
            self._apply_transform(interactive=False)

    def redo_sculpt(self) -> None:
        if self.redo_stack and self.sculpt_delta is not None:
            self.undo_stack.append(self.sculpt_delta.copy())
            self.sculpt_delta = self.redo_stack.pop()
            self._apply_transform(interactive=False)

    def reset_sculpt(self) -> None:
        if self.sculpt_delta is not None:
            self.undo_stack.append(self.sculpt_delta.copy())
            self.redo_stack.clear()
            self.sculpt_delta.fill(0.0)
            self._apply_transform(interactive=False)

    def _apply_brush(self, mx: float, my: float, dx: float, dy: float) -> None:
        if self.guides_rage is None or self.sculpt_delta is None:
            return
        rig = HR.load_textured_head(self.character.get())
        tool = self.tool_mode.get()
        R_px = float(self.v_brush_r.get())
        strength = float(self.v_brush_str.get())
        S, K, _ = self.guides_rage.shape

        sx, sy, sz, rot_cam, cam_scale = HR.project_rage_to_screen(
            self.guides_rage[:, 1:, :], rig, self.canvas_w, self.canvas_h,
            (self.cam_yaw, self.cam_pitch), self.cam_zoom, tuple(self.cam_pan),
        )
        d2 = (sx - mx) ** 2 + (sy - my) ** 2
        # Only affect front-facing side of brush (depth near frontmost hit under brush)
        mask = d2 < (R_px * R_px)
        if not np.any(mask):
            return
        z_front = float(np.max(sz[mask]))
        mask &= (sz >= z_front - 0.14)
        if not np.any(mask):
            return

        falloff = (1.0 - np.sqrt(d2) / max(R_px, 1.0)) ** 2
        falloff = np.where(mask, falloff * strength, 0.0)
        t_k = np.linspace(0.12, 1.0, K - 1)[None, :]
        w = falloff * t_k  # (S, K-1)

        # Convert screen-space drag (dx, -dy) -> glTF Y-up world -> RAGE9 Z-up world!
        delta_cam_yup = np.array([dx / max(cam_scale, 1.0), -dy / max(cam_scale, 1.0), 0.0], dtype=np.float64)
        delta_world_yup = delta_cam_yup @ rot_cam
        move_rage = HR.gltf_yup_to_rage_zup_vec(delta_world_yup)

        delta = np.zeros_like(self.sculpt_delta)
        if tool == "comb":
            delta[:, 1:, :] = w[..., None] * move_rage[None, None, :]
        elif tool == "puff":
            center = self.guides_rage[:, 0, :].mean(axis=0)
            center[2] -= 0.04
            rad = self.guides_rage[:, 1:, :] - center
            rad /= np.maximum(np.linalg.norm(rad, axis=2, keepdims=True), 1e-6)
            sign = 1.0 if dy <= 0 else -1.0
            delta[:, 1:, :] = w[..., None] * rad * (sign * 0.0025)
        elif tool == "trim":
            dirs = self.guides_rage[:, 1:, :] - self.guides_rage[:, 0:1, :]
            sign = -1.0 if dy > 0 else 1.0
            delta[:, 1:, :] = w[..., None] * dirs * (sign * 0.04)
        elif tool == "smooth":
            pts = self.guides_rage
            avg = pts.copy()
            avg[:, 1:-1, :] = 0.5 * (pts[:, :-2, :] + pts[:, 2:, :])
            delta[:, 1:, :] = (avg[:, 1:, :] - pts[:, 1:, :]) * (w[..., None] * 0.40)
        elif tool == "clump":
            # Pull affected controls toward the weighted center of the brush stroke
            ws = w.sum()
            if ws > 1e-6:
                c_pt = np.sum(self.guides_rage[:, 1:, :] * w[..., None], axis=(0, 1)) / ws
                delta[:, 1:, :] = (c_pt[None, None, :] - self.guides_rage[:, 1:, :]) * (w[..., None] * 0.12)
        elif tool == "flatten":
            center = self.guides_rage[:, 0, :].mean(axis=0)
            center[2] -= 0.04
            rad = self.guides_rage[:, 1:, :] - center
            rad /= np.maximum(np.linalg.norm(rad, axis=2, keepdims=True), 1e-6)
            delta[:, 1:, :] = -w[..., None] * rad * 0.0025

        self.sculpt_delta += delta

        # Optional X-mirror symmetry
        if self.v_mirror.get():
            pts_m = self.guides_rage[:, 0, :].copy()
            # Find nearest mirrored guide for each moved guide
            moved = np.any(np.abs(delta[:, 1:, :]) > 1e-7, axis=(1, 2))
            if np.any(moved):
                from scipy.spatial import cKDTree
                tree = cKDTree(pts_m)
                mir_q = pts_m[moved].copy()
                mir_q[:, 0] = -mir_q[:, 0]
                _, mir_idx = tree.query(mir_q)
                mir_d = delta[moved].copy()
                mir_d[..., 0] = -mir_d[..., 0]
                for mi, md in zip(mir_idx, mir_d):
                    if not moved[mi]:
                        self.sculpt_delta[mi] += md

        self._apply_sculpt_only(interactive=True)

    # ── Look & Color Pickers ─────────────────────────────────────────────────
    def _clear_custom_colors_and_draw(self) -> None:
        self.custom_root_rgb = None
        self.custom_tip_rgb = None
        self._schedule_redraw(interactive=False)

    def pick_root_color(self) -> None:
        c, _ = colorchooser.askcolor(title="Pick Hair Root Color")
        if c:
            self.custom_root_rgb = (c[0] / 255.0, c[1] / 255.0, c[2] / 255.0)
            self._schedule_redraw(interactive=False)

    def pick_tip_color(self) -> None:
        c, _ = colorchooser.askcolor(title="Pick Hair Tip Color (Ombre)")
        if c:
            self.custom_tip_rgb = (c[0] / 255.0, c[1] / 255.0, c[2] / 255.0)
            self._schedule_redraw(interactive=False)

    def _invalidate_child_and_draw(self) -> None:
        self._tess_fast = None
        self._tess_hq = None
        self._schedule_redraw(interactive=True)

    def _current_render_opts(self, interactive: bool) -> HR.RenderOptions:
        # Derive exact visual ribbon width (mm) from in-game SYS+0xF0 radius & SYS+0x124/0x125 root/tip scales!
        base_d = float(self.v_strand_rad.get()) * 4.2  # scaled for crisp preview visibility
        root_mm = max(0.18, base_d * float(self.v_root_scale.get()))
        tip_mm = max(0.08, base_d * max(0.10, float(self.v_tip_scale.get())))
        return HR.RenderOptions(
            hair_color=self.v_color.get(),
            custom_root_rgb=self.custom_root_rgb,
            custom_tip_rgb=self.custom_tip_rgb,
            gpu_strands=2000 if interactive else int(self.v_gpu_strands.get()),
            root_width_mm=root_mm * (1.22 if interactive else 1.0),
            tip_width_mm=tip_mm * (1.22 if interactive else 1.0),
            clump_strength=float(self.v_clump.get()),
            frizz_mm=float(self.v_frizz.get()),
            specular_sheen=float(self.v_sheen.get()),
            roughness=float(self.v_rough.get()),
            root_darkness=float(self.v_root_dk.get()),
            cast_shadow=0.0 if interactive else float(self.v_cast_sh.get()),
            crevice_ao=0.0 if interactive else float(self.v_crev_ao.get()),
            light_angle_deg=float(self.v_light.get()),
            bg_theme=self.v_bg.get(),
            show_head=bool(self.v_show_head.get()),
            show_eyes=bool(self.v_show_eyes.get()),
            show_roots_debug=bool(self.v_dbg_roots.get()),
            show_b4_debug=bool(self.v_dbg_b4.get()),
            ssaa=1 if interactive else int(self.v_ssaa.get()),
        )

    def _get_stock_strands(self, who: str) -> List[np.ndarray]:
        if who in self._stock_strands_cache:
            return self._stock_strands_cache[who]
        recs = json.loads((ROOT / "work/hair_research/ak_sharp_v15_native_roundtrip.json").read_text(encoding="utf-8"))["reference_native_resources"]
        rsc8s = []
        for r in recs:
            if r["character"] == who and r["link_LOD_ordinal"] == 0:
                raw = (ROOT / r["research_exact_twin_path"]).read_bytes()
                sy, gfx = raw[:r["original_SYS_bytes"]], raw[r["original_SYS_bytes"]:]
                rsc8s.append(HS.pack_rsc8_header(len(sy), len(gfx), HS.STRANDS_RSC8_VER) + sy + gfx)
        out = HR.tessellate_from_rsc8_list(rsc8s, target_total_strands=16000, clump_strength=0.45, frizz_mm=1.0)
        self._stock_strands_cache[who] = out
        return out

    def save_turntable_sheet(self) -> None:
        if self.guides_rage is None:
            return
        p = filedialog.asksaveasfilename(defaultextension=".png", filetypes=[("PNG Image", "*.png")], initialfile=f"{self.v_name.get()}_turntable.png")
        if not p:
            return
        self.status_var.set("Rendering 4-angle HQ turntable sheet...")
        self.root.update_idletasks()
        opt = self._current_render_opts(interactive=False)
        chunks = self._get_render_chunks(self.guides_rage, interactive=False)
        views = [("FRONT", (0, 5)), ("3/4", (32, 8)), ("SIDE", (88, 5)), ("BACK", (180, 8))]
        sheet = Image.new("RGB", (960, 1080), (16, 18, 22))
        for idx, (lbl, ang) in enumerate(views):
            im = HR.render_hair_on_head(self.character.get(), chunks, 480, 540, angles=ang, zoom=1.18, options=opt, hud_lines=[f"{self.v_name.get()} - {lbl}"])
            sheet.paste(im, ((idx % 2) * 480, (idx // 2) * 540))
        sheet.save(p)
        self.status_var.set(f"Saved HQ 4-angle sheet to {p}")

    # ── Physics Controls ─────────────────────────────────────────────────────
    def _build_sim(self) -> None:
        if self.guides_rage is None or self.scalp0 is None:
            return
        self.tf = self._current_tf()
        asset, _ = DH.build_strands_asset(self.guides_rage, self.character.get(), self.tf, name=self.v_name.get())
        rsc8, _, _ = HS.compile_strands(asset)
        col = HP.HeadCollider.from_head_positions(self.scalp0.pos)
        self.sim = HP.HairPhysicsSim.from_rsc8(rsc8, collider=col)
        self._sync_phys_params()

    def _sync_phys_params(self) -> None:
        if self.sim is None:
            return
        self.sim.params.shape_stiffness = float(self.v_shape_k.get())
        self.sim.params.damping = float(self.v_damp.get())
        self.sim.params.gravity_z = float(self.v_grav.get())
        self.sim.params.wind_xyz = (float(self.v_wind.get()), 0.0, 0.0)

    def start_physics(self) -> None:
        if self.sim is None:
            self._build_sim()
        if self.sim is None:
            return
        self.sim_running = True
        self._tick_physics()

    def pause_physics(self) -> None:
        self.sim_running = False

    def reset_physics(self) -> None:
        self.sim_running = False
        self.sim_shake = False
        self.btn_shake.config(text="Head Shake: OFF", bg=CARD)
        self.sim_frame = 0
        if self.sim is not None:
            self.sim.reset()
        self._schedule_redraw(interactive=False)

    def toggle_shake(self) -> None:
        self.sim_shake = not self.sim_shake
        self.btn_shake.config(text=f"Head Shake: {'ON' if self.sim_shake else 'OFF'}", bg=ACCENT if self.sim_shake else CARD)
        if self.sim_shake and not self.sim_running:
            self.start_physics()

    def bake_physics_to_rest(self) -> None:
        if self.sim is None or self.guides_rage is None or self.sculpt_delta is None:
            return
        self.pause_physics()
        self.undo_stack.append(self.sculpt_delta.copy())
        self.redo_stack.clear()
        delta = self.sim.pos - self.guides_rage
        delta[:, 0, :] = 0.0
        self.sculpt_delta += delta
        self.sim = None
        self._apply_transform(interactive=False)
        self.status_var.set("Baked current physics pose into rest hairstyle!")

    def _tick_physics(self) -> None:
        if not self.sim_running or self.sim is None:
            return
        self.sim_frame += 1
        if self.sim_shake:
            t = self.sim_frame / 60.0
            self.sim.set_head_pose(yaw_deg=32.0 * math.sin(2 * math.pi * 1.6 * t), pitch_deg=10.0 * math.sin(2 * math.pi * 1.1 * t))
        else:
            self.sim.set_head_pose(0.0, 0.0, 0.0)
        self.sim.step(1.0 / 60.0)
        self._render_now(interactive=True)
        self.root.after(16, self._tick_physics)

    def run_automated_physics_tests(self) -> None:
        self.pause_physics()
        self._build_sim()
        if self.sim is None:
            return
        lines = [f"=== Physics Test Report ({self.character.get()} / {self.v_name.get()}) ==="]
        self.sim.reset()
        t0 = time.perf_counter()
        for _ in range(90):
            self.sim.step(1.0 / 60.0)
        ms = (time.perf_counter() - t0) / 90.0 * 1000.0
        m1 = self.sim.metrics()
        ok1 = (not m1["has_nan"]) and m1["max_root_drift_mm"] < 1e-5 and m1["p95_stretch_pct"] < 1.5 and m1["max_head_penetration_mm"] < 0.5
        lines.append(f"[{'PASS' if ok1 else 'FAIL'}] Gravity Settle (90f, {ms:.2f}ms/f): drift={m1['max_root_drift_mm']:.5f}mm stretch={m1['p95_stretch_pct']:.3f}% pen={m1['max_head_penetration_mm']:.3f}mm")

        self.sim.reset()
        max_tip, max_drift = 0.0, 0.0
        for f in range(60):
            t = f / 60.0
            self.sim.set_head_pose(yaw_deg=35.0 * math.sin(4 * math.pi * t), pitch_deg=10.0 * math.sin(3 * math.pi * t))
            self.sim.step(1.0 / 60.0)
            m = self.sim.metrics()
            max_tip = max(max_tip, m["med_tip_disp_mm"])
            max_drift = max(max_drift, m["max_root_drift_mm"])
        ok2 = (not m["has_nan"]) and max_drift < 1e-5 and max_tip > 0.5
        lines.append(f"[{'PASS' if ok2 else 'FAIL'}] Head Shake (±35°, 60f): drift={max_drift:.5f}mm peak_tip={max_tip:.2f}mm")

        self.sim.reset()
        old_w = self.sim.params.wind_xyz
        self.sim.params.wind_xyz = (10.0, 0.0, 0.0)
        for _ in range(30):
            self.sim.step(1.0 / 60.0)
        dx = float(np.mean(self.sim.pos[:, -1, 0] - self.sim.rest_xyz[:, -1, 0])) * 1000.0
        self.sim.params.wind_xyz = old_w
        ok3 = dx > 2.0
        lines.append(f"[{'PASS' if ok3 else 'FAIL'}] Wind Gust (+10 m/s², 30f): X_deflect={dx:.2f}mm")

        self.sim.reset()
        self.log_box.delete("1.0", tk.END)
        self.log_box.insert("1.0", "\n".join(lines) + "\n")
        self.status_var.set(f"Physics Tests: {'ALL PASSED' if (ok1 and ok2 and ok3) else 'CHECK LOG'}")

    # ── Export & Presets ─────────────────────────────────────────────────────
    def export_strands_package(self) -> None:
        if self.guides_rage is None:
            return
        name = self.v_name.get().strip() or "custom_hair"
        out_dir = pathlib.Path(self.v_outdir.get().strip() or str(DEFAULT_OUT)) / name
        self.tf = self._current_tf()
        summary = DH.export_barbershop_addon_package(
            self.guides_rage,
            self.character.get(),
            self.tf,
            out_dir,
            base_name=name,
            display_name=self.v_display_name.get().strip() or name,
            category=self.v_shop_cat.get(),
            price_usd=int(self.v_price.get()),
            member_counts=getattr(self, "guide_member_counts", None),
            clump_radii_mm=getattr(self, "guide_clump_radii_mm", None),
        )
        m = summary["lod0_metrics"]
        ad = summary["addon"]
        lines = [
            f"Exported Barbershop Add-On Bundle to:\n  {out_dir}",
            f"Shop: {ad['character']} {ad['shop']['category_name']} ({ad['shop']['category_node_hex']}) | \"{ad['display_name']}\" ${ad['price_usd']}",
            f"Kit: {ad['identity']['kit_hash_hex']} | Root={self.tf.root_width_scale:.2f} Tip={self.tf.tip_width_scale:.2f} Rad={self.tf.strand_radius_mm:.2f}mm",
            f"LOD0 snap max={m['post_snap_f16_max_mm']:.4f}mm | LOD1 p95={m['lod1_bind_p95_mm']:.2f}mm",
        ]
        for lr in summary["lods"]:
            lines.append(f"  LOD{lr['lod']}: S={lr['S']} T={lr['T']} K={lr['K']} ({lr['bytes']:,} B) {lr['murmur64_hex']}")
        self.log_box.delete("1.0", tk.END)
        self.log_box.insert("1.0", "\n".join(lines) + "\n")
        self.status_var.set(f"Exported {name} Barbershop Add-On -> {out_dir}")

    def export_obj_preview(self) -> None:
        if self.guides_rage is None:
            return
        p = filedialog.asksaveasfilename(defaultextension=".obj", filetypes=[("Wavefront OBJ", "*.obj")])
        if not p:
            return
        pts = self.guides_rage
        S, K, _ = pts.shape
        with open(p, "w", encoding="utf-8") as f:
            f.write(f"# GTA VI Hair Studio ({self.character.get()}, S={S}, K={K})\n")
            for s in range(S):
                for k in range(K):
                    x, y, z = pts[s, k]
                    f.write(f"v {x:.6f} {y:.6f} {z:.6f}\n")
            for s in range(S):
                base = s * K + 1
                f.write("l " + " ".join(str(base + k) for k in range(K)) + "\n")
        self.status_var.set(f"Exported OBJ curves to {p}")

    def save_preset(self) -> None:
        p = filedialog.asksaveasfilename(defaultextension=".json", filetypes=[("JSON Preset", "*.json")])
        if not p:
            return
        data = {
            "character": self.character.get(),
            "name": self.v_name.get(),
            "transform": self._current_tf().__dict__,
            "color": self.v_color.get(),
            "custom_root_rgb": self.custom_root_rgb,
            "custom_tip_rgb": self.custom_tip_rgb,
        }
        pathlib.Path(p).write_text(json.dumps(data, indent=2), encoding="utf-8")
        self.status_var.set(f"Saved preset to {p}")

    def load_preset(self) -> None:
        p = filedialog.askopenfilename(filetypes=[("JSON Preset", "*.json")])
        if not p:
            return
        data = json.loads(pathlib.Path(p).read_text(encoding="utf-8"))
        tf = data.get("transform", {})
        if "offset_mm" in tf:
            self.v_ox.set(tf["offset_mm"][0]); self.v_oy.set(tf["offset_mm"][1]); self.v_oz.set(tf["offset_mm"][2])
        if "scale" in tf:
            self.v_sx.set(tf["scale"][0]); self.v_sy.set(tf["scale"][1]); self.v_sz.set(tf["scale"][2])
        if "rot_deg" in tf:
            self.v_pitch.set(tf["rot_deg"][0]); self.v_roll.set(tf["rot_deg"][1]); self.v_yaw.set(tf["rot_deg"][2])
        if "length_scale" in tf: self.v_len.set(tf["length_scale"])
        if "volume_puff" in tf: self.v_puff.set(tf["volume_puff"])
        if "gravity_droop" in tf: self.v_droop.set(tf["gravity_droop"])
        if "color" in data: self.v_color.set(data["color"])
        self.custom_root_rgb = tuple(data["custom_root_rgb"]) if data.get("custom_root_rgb") else None
        self.custom_tip_rgb = tuple(data["custom_tip_rgb"]) if data.get("custom_tip_rgb") else None
        self._apply_transform(interactive=False)

    # ── Fast, Natural Camera & Mouse Handling ────────────────────────────────
    def _set_cam(self, yaw: float, pitch: float, reset_pan: bool = False) -> None:
        self.cam_yaw = float(yaw)
        self.cam_pitch = float(pitch)
        if reset_pan:
            self.cam_pan = [0.0, 0.02]
            self.cam_zoom = 1.15
        self._schedule_redraw(interactive=False)

    def _on_resize(self, e) -> None:
        self.canvas_w = max(int(e.width), 64)
        self.canvas_h = max(int(e.height), 64)
        self._schedule_redraw(interactive=True)

    def _hide_brush_cursor(self) -> None:
        if self._brush_oval is not None:
            self.canvas.delete(self._brush_oval)
            self._brush_oval = None

    def _update_brush_cursor(self, x: float, y: float) -> None:
        if self.tool_mode.get() == "orbit":
            self._hide_brush_cursor()
            return
        r = float(self.v_brush_r.get())
        if self._brush_oval is None:
            self._brush_oval = self.canvas.create_oval(x - r, y - r, x + r, y + r, outline=ACCENT, width=2)
        else:
            self.canvas.coords(self._brush_oval, x - r, y - r, x + r, y + r)
            self.canvas.tag_raise(self._brush_oval)

    def _on_motion(self, e) -> None:
        self._last_mouse_xy = (e.x, e.y)
        self._update_brush_cursor(e.x, e.y)

    def _on_lmb_down(self, e) -> None:
        self._drag_start = (e.x, e.y)
        alt_held = bool(e.state & 0x20000) or bool(e.state & 0x0008)
        if self.tool_mode.get() == "orbit" or alt_held:
            self._drag_mode = "orbit"
        else:
            self._drag_mode = "brush"
            if self.sculpt_delta is not None:
                self.undo_stack.append(self.sculpt_delta.copy())
                self.redo_stack.clear()
                if len(self.undo_stack) > 30:
                    self.undo_stack.pop(0)

    def _on_lmb_drag(self, e) -> None:
        if self._drag_start is None:
            return
        dx, dy = e.x - self._drag_start[0], e.y - self._drag_start[1]
        self._drag_start = (e.x, e.y)
        if self._drag_mode == "orbit":
            # Natural turntable orbit: mouse right -> head turns right; mouse down -> tilts down
            self.cam_yaw = (self.cam_yaw + dx * 0.45) % 360.0
            self.cam_pitch = max(-80.0, min(80.0, self.cam_pitch + dy * 0.45))
            self._schedule_redraw(interactive=True)
        elif self._drag_mode == "brush":
            self._update_brush_cursor(e.x, e.y)
            self._apply_brush(e.x, e.y, dx, dy)

    def _on_pan_down(self, e) -> None:
        self._drag_start = (e.x, e.y)
        self._drag_mode = "pan"

    def _on_pan_drag(self, e) -> None:
        if self._drag_start is None:
            return
        dx, dy = e.x - self._drag_start[0], e.y - self._drag_start[1]
        self._drag_start = (e.x, e.y)
        self.cam_pan[0] += dx / max(self.canvas_w, 1)
        self.cam_pan[1] += dy / max(self.canvas_h, 1)
        self._schedule_redraw(interactive=True)

    def _on_mouse_up(self, _e) -> None:
        self._drag_start = None
        self._drag_mode = None
        # Snap to crisp full-res HQ beauty frame on release
        self._schedule_hq_snap(delay_ms=90)

    def _on_canvas_wheel(self, e) -> None:
        factor = 1.12 if e.delta > 0 else (1.0 / 1.12)
        self.cam_zoom = max(0.45, min(3.2, self.cam_zoom * factor))
        self._schedule_redraw(interactive=True)

    # ── Coalesced 60 FPS Scheduler + Idle HQ Snap ────────────────────────────
    def _schedule_redraw(self, interactive: bool = True) -> None:
        if self._hq_job is not None:
            self.root.after_cancel(self._hq_job)
            self._hq_job = None
        if interactive:
            if self._draw_job is None:
                self._draw_job = self.root.after(16, self._run_interactive_draw)
            self._schedule_hq_snap(delay_ms=160)
        else:
            if self._draw_job is not None:
                self.root.after_cancel(self._draw_job)
                self._draw_job = None
            self._render_now(interactive=False)

    def _schedule_hq_snap(self, delay_ms: int = 140) -> None:
        if self._hq_job is not None:
            self.root.after_cancel(self._hq_job)
        self._hq_job = self.root.after(delay_ms, self._run_hq_draw)

    def _run_interactive_draw(self) -> None:
        self._draw_job = None
        self._render_now(interactive=True)

    def _run_hq_draw(self) -> None:
        self._hq_job = None
        if not self.sim_running and self._drag_mode is None:
            self._render_now(interactive=False)

    def _get_render_chunks(self, strands: Optional[np.ndarray], interactive: bool) -> List[np.ndarray]:
        if self.v_show_stock.get():
            return self._get_stock_strands(self.character.get())
        if strands is None or len(strands) == 0:
            return []
        if self.v_guides_only.get():
            return [strands]
        if self._cached_b4 is None:
            self._cached_b4, _ = DH.triangulate_roots_b4(strands[:, 0, :].astype(np.float64))
        clump = float(self.v_clump.get())
        frizz = float(self.v_frizz.get())
        if interactive:
            if self._tess_fast is None or self._tess_fast.S != len(strands):
                self._tess_fast = HR.TessellationCache((strands.shape[0], strands.shape[1]), self._cached_b4, target_strands=2000, clump_strength=clump, frizz_mm=frizz)
            return [self._tess_fast.evaluate(strands)]
        else:
            if self._tess_hq is None or self._tess_hq.S != len(strands):
                self._tess_hq = HR.TessellationCache((strands.shape[0], strands.shape[1]), self._cached_b4, target_strands=int(self.v_gpu_strands.get()), clump_strength=clump, frizz_mm=frizz)
            return [self._tess_hq.evaluate(strands)]

    def _render_now(self, interactive: bool) -> None:
        t0 = time.perf_counter()
        strands = self.sim.pos if (self.sim is not None and (self.sim_running or self.sim.sim_time > 0)) else self.guides_rage
        opt = self._current_render_opts(interactive=interactive)
        chunks = self._get_render_chunks(strands, interactive=interactive)

        cw, ch = max(self.canvas_w, 64), max(self.canvas_h, 64)
        if interactive:
            scale = min(1.0, 340.0 / max(cw, ch))
            rw, rh = max(64, int(cw * scale)), max(64, int(ch * scale))
        else:
            rw, rh = cw, ch

        head_rot = (0.0, 0.0, 0.0)
        if self.sim is not None and self.sim_shake:
            t = self.sim_frame / 60.0
            head_rot = (10.0 * math.sin(2 * math.pi * 1.1 * t), 0.0, 32.0 * math.sin(2 * math.pi * 1.6 * t))

        tag = "FAST" if interactive else f"HQ {opt.ssaa}x"
        n_drawn = sum(len(c) for c in chunks)
        hud = [f"GTA VI Hair Studio | {self.character.get()} | {self.v_color.get()} | {n_drawn:,} strands ({tag})"]
        if self.sim is not None and (self.sim_running or self.sim.sim_time > 0):
            m = self.sim.metrics()
            hud.append(f"SIM t={m['sim_time_s']:.2f}s | Drift={m['max_root_drift_mm']:.4f}mm | Stretch={m['p95_stretch_pct']:.2f}% | Tip={m['med_tip_disp_mm']:.1f}mm")

        img = HR.render_hair_on_head(
            self.character.get(), chunks, rw, rh,
            angles=(self.cam_yaw, self.cam_pitch),
            zoom=self.cam_zoom, pan=tuple(self.cam_pan),
            head_rot_deg=head_rot, hud_lines=hud, options=opt,
            debug_guides=strands, debug_b4=self._cached_b4,
        )
        if (rw, rh) != (cw, ch):
            img = img.resize((cw, ch), Image.Resampling.BILINEAR)

        self.last_render_ms = (time.perf_counter() - t0) * 1000.0
        self._photo = ImageTk.PhotoImage(img)
        if self._img_item is None:
            self._img_item = self.canvas.create_image(0, 0, anchor="nw", image=self._photo)
        else:
            self.canvas.itemconfigure(self._img_item, image=self._photo)
        if self._brush_oval is not None:
            self.canvas.tag_raise(self._brush_oval)
        self.status_var.set(f"{self.character.get()} | {tag} {self.last_render_ms:.1f} ms | Yaw {self.cam_yaw:.0f}° Pitch {self.cam_pitch:.0f}° Zoom {self.cam_zoom:.2f}x")


def run_self_check() -> int:
    """Headless verification + speed benchmark of interactive vs HQ rendering."""
    scalp0, _ = DH.load_gta_scalp("Lucia")
    chunks = DH.load_ak_sharp_npz("G8F")
    guides_cm = DH.select_ordered_guides(chunks, target_S=600, target_K=16)
    tf = DH.auto_fit_to_scalp(guides_cm, scalp0)
    guides_rage = DH.daz_cm_to_rage_m(guides_cm, tf)
    bind0 = DH.bind_roots_to_scalp(guides_rage[:, 0, :], scalp0, k_candidates=8)
    guides_rage = guides_rage + (bind0["anchors"] - guides_rage[:, 0, :])[:, None, :]
    tris, _ = DH.triangulate_roots_b4(guides_rage[:, 0, :])

    # Benchmark interactive fast frame (380px, 2600 strands, ssaa=1)
    fast_child = HR.tessellate_strands_gpu(guides_rage, tris, target_strands=2600)
    opt_fast = HR.RenderOptions(ssaa=1, root_width_mm=1.05, tip_width_mm=0.30)
    # Warmup
    HR.render_hair_on_head("Lucia", [fast_child], 380, 340, options=opt_fast)
    t0 = time.perf_counter()
    for _ in range(10):
        HR.render_hair_on_head("Lucia", [fast_child], 380, 340, options=opt_fast)
    fast_ms = (time.perf_counter() - t0) / 10.0 * 1000.0

    # Render HQ beauty frame (640x560, 20k strands, 2x SSAA)
    hq_child = HR.tessellate_strands_gpu(guides_rage, tris, target_strands=20000)
    opt_hq = HR.RenderOptions(ssaa=2, hair_color="Dark Espresso")
    t1 = time.perf_counter()
    img = HR.render_hair_on_head("Lucia", [hq_child], 640, 560, angles=(28, 8), zoom=1.18, options=opt_hq,
                                 hud_lines=[f"Hair Studio v2 OK | Interactive: {fast_ms:.1f}ms ({1000/fast_ms:.0f} FPS) | HQ 20k 2xSSAA"])
    hq_ms = (time.perf_counter() - t1) * 1000.0
    out_png = DEFAULT_OUT / "hair_studio_preview_lucia.png"
    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png)
    print(f"Hair Studio self-check OK -> interactive={fast_ms:.1f}ms ({1000/fast_ms:.0f} FPS), HQ={hq_ms:.0f}ms -> {out_png}")
    return 0


if __name__ == "__main__":
    if "--check" in sys.argv:
        raise SystemExit(run_self_check())
    root = tk.Tk()
    app = HairStudioApp(root)
    root.mainloop()
