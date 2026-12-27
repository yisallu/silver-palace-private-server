"""SilverPalaceHelper - Main GUI Application & Global Hotkey Manager.

Non-invasive desktop companion for Silver Palace (白银之城):
1. One-click Quest Rush (F7): Auto-locate active quest on map -> Teleport to nearest anchor -> Auto-start Story Skipper
2. One-click Story & Dialogue Skipper (F8 / F9 / Hold Key): Dual-engine Windows Native OCR + OpenCV Template Matching + Turbo Advance
3. Backup Custom Waypoints & Macro Teleporter: Record or pin favorite map locations
"""

from __future__ import annotations

import datetime
import os
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
from typing import Any, Dict, List, Optional

import cv2
import keyboard
from PIL import Image, ImageTk

from config import ConfigManager, TEMPLATES_DIR, Waypoint, WaypointManager, template_path
from overlay import FloatingOverlay
from quest_rusher import QuestMapAnalysis, QuestRusher
from snipper import SnipResult, open_snipper
from story_skipper import SkipperStats, StorySkipper
from teleporter import TeleporterEngine, WaypointRecorder
from vision import VisionDetector
from win32_helper import ScreenCapturer, find_game_window, focus_window, is_admin

# --- Dark Silver-Palace Theme Palette ---
BG = "#0f141e"
CARD = "#171f2e"
CARD_ALT = "#1e293b"
BORDER = "#2b374b"
TEXT = "#f1f5f9"
TEXT_DIM = "#94a3b8"
ACCENT = "#38bdf8"
ACCENT_DARK = "#0284c7"
TEAL = "#0e7490"
GREEN = "#22c55e"
GREEN_DARK = "#15803d"
AMBER = "#f59e0b"
RED = "#ef4444"
FONT = "Microsoft YaHei UI"


class SilverPalaceHelperApp:
    def __init__(self) -> None:
        self.cfg = ConfigManager()
        self.waypoints = WaypointManager()
        self.capturer = ScreenCapturer()
        self.vision = VisionDetector()

        self.root = tk.Tk()
        self.root.title("白银之城 · 任务速通与一键跳过剧情助手 v1.1")
        self.root.geometry("920x700")
        self.root.minsize(860, 640)
        self.root.configure(bg=BG)

        self._style_ttk()

        # Core engines
        self.skipper = StorySkipper(
            self.cfg,
            self.vision,
            self.capturer,
            on_log=self._log_threadsafe,
            on_stats=self._on_skipper_stats_threadsafe,
        )
        self.teleporter = TeleporterEngine(
            self.cfg,
            self.waypoints,
            self.vision,
            self.capturer,
            on_log=self._log_threadsafe,
            on_status=self._on_action_status_threadsafe,
        )
        self.quest_rusher = QuestRusher(
            self.cfg,
            self.vision,
            self.capturer,
            self.skipper,
            on_log=self._log_threadsafe,
            on_status=self._on_action_status_threadsafe,
        )

        self._recorder: Optional[WaypointRecorder] = None
        self._registered_hotkeys: List[Any] = []
        self._thumb_refs: Dict[str, ImageTk.PhotoImage] = {}
        self._calib_cards: Dict[str, Dict[str, Any]] = {}

        # Build main UI + floating HUD
        self._build_header()
        self._build_notebook()

        self.overlay = FloatingOverlay(
            root=self.root,
            cfg=self.cfg,
            on_quest_rush=self._trigger_quest_rush,
            on_toggle_skip=self._trigger_toggle_skip,
            on_oneshot_skip=self._trigger_oneshot_skip,
            on_teleport_id=self._trigger_waypoint_tp,
            on_show_main=self._restore_main_window,
            get_waypoints=lambda: self.waypoints.waypoints,
        )

        # Warm up OCR engine in background so first F7/F8 hit is instant (~10ms)
        threading.Thread(target=self._warmup_ocr, daemon=True).start()

        self.skipper.start_daemon()
        self._register_all_hotkeys()
        self._refresh_waypoint_tree()
        self._refresh_calibration_cards()
        self._poll_status_periodic()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _style_ttk(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("TNotebook", background=BG, borderwidth=0)
        style.configure(
            "TNotebook.Tab",
            background=CARD,
            foreground=TEXT_DIM,
            padding=(16, 9),
            font=(FONT, 9, "bold"),
            borderwidth=0,
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", CARD_ALT)],
            foreground=[("selected", ACCENT)],
        )
        style.configure(
            "Dark.Treeview",
            background=CARD,
            foreground=TEXT,
            fieldbackground=CARD,
            rowheight=28,
            borderwidth=0,
            font=(FONT, 9),
        )
        style.configure(
            "Dark.Treeview.Heading",
            background=CARD_ALT,
            foreground=ACCENT,
            font=(FONT, 9, "bold"),
            borderwidth=0,
        )
        style.map("Dark.Treeview", background=[("selected", "#0369a1")])

    # ------------------------------------------------------------------
    # Header Bar
    # ------------------------------------------------------------------
    def _build_header(self) -> None:
        hdr = tk.Frame(self.root, bg="#0b1018", padx=16, pady=10)
        hdr.pack(fill="x")

        left = tk.Frame(hdr, bg="#0b1018")
        left.pack(side="left", fill="y")
        tk.Label(
            left,
            text="✦ 白银之城 · 任务速通与跳过剧情助手",
            bg="#0b1018",
            fg=TEXT,
            font=(FONT, 13, "bold"),
        ).pack(anchor="w")
        tk.Label(
            left,
            text="纯外部视觉OCR + 键鼠辅助（不读写内存、不改游戏文件，安全防封）",
            bg="#0b1018",
            fg=TEXT_DIM,
            font=(FONT, 8),
        ).pack(anchor="w")

        right = tk.Frame(hdr, bg="#0b1018")
        right.pack(side="right")

        self.badge_admin = tk.Label(
            right,
            text="✓ 管理员权限" if is_admin() else "⚠ 非管理员(可能无法向游戏发键)",
            bg="#14532d" if is_admin() else "#7c2d12",
            fg="#bbf7d0" if is_admin() else "#fed7aa",
            font=(FONT, 8, "bold"),
            padx=8,
            pady=3,
        )
        self.badge_admin.pack(side="right", padx=(6, 0))

        self.badge_ocr = tk.Label(
            right,
            text="OCR 初始化中...",
            bg=CARD_ALT,
            fg=TEXT_DIM,
            font=(FONT, 8, "bold"),
            padx=8,
            pady=3,
        )
        self.badge_ocr.pack(side="right", padx=(6, 0))

        self.badge_game = tk.Label(
            right,
            text="● 等待《白银之城》",
            bg=CARD_ALT,
            fg=TEXT_DIM,
            font=(FONT, 8, "bold"),
            padx=8,
            pady=3,
        )
        self.badge_game.pack(side="right")

    def _build_notebook(self) -> None:
        self.nb = ttk.Notebook(self.root)
        self.nb.pack(fill="both", expand=True, padx=12, pady=(8, 12))

        self.tab_main = tk.Frame(self.nb, bg=BG)
        self.tab_calib = tk.Frame(self.nb, bg=BG)
        self.tab_backup_tp = tk.Frame(self.nb, bg=BG)
        self.tab_settings = tk.Frame(self.nb, bg=BG)

        self.nb.add(self.tab_main, text="⚡ 任务速通 & 跳过剧情")
        self.nb.add(self.tab_calib, text="🎯 任务锚点 & 视觉标定")
        self.nb.add(self.tab_backup_tp, text="🗺 备用：指定地点传送")
        self.nb.add(self.tab_settings, text="⚙ 快捷键与高级设置")

        self._build_main_tab()
        self._build_calib_tab()
        self._build_backup_tp_tab()
        self._build_settings_tab()

    # ------------------------------------------------------------------
    # TAB 1: Quest Rush + One-Click Story Skipper
    # ------------------------------------------------------------------
    def _build_main_tab(self) -> None:
        top_card = tk.Frame(
            self.tab_main, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=12
        )
        top_card.pack(fill="x", padx=6, pady=(8, 6))

        # Hero Action Row: F7 Quest Rush | F8 Toggle Skip | F9 Oneshot Skip | F12 Stop
        hero = tk.Frame(top_card, bg=CARD)
        hero.pack(fill="x")

        self.btn_hero_quest = tk.Button(
            hero,
            text="🎯 一键传送当前任务点 + 跳过 (F7)",
            bg=TEAL,
            fg="white",
            activebackground="#0891b2",
            activeforeground="white",
            relief="flat",
            cursor="hand2",
            font=(FONT, 11, "bold"),
            padx=16,
            pady=11,
            command=self._trigger_quest_rush,
        )
        self.btn_hero_quest.pack(side="left", fill="x", expand=True, padx=(0, 8))

        self.btn_hero_skip = tk.Button(
            hero,
            text="▶ 开启一键跳过剧情 (F8)",
            bg=ACCENT_DARK,
            fg="white",
            activebackground="#0369a1",
            activeforeground="white",
            relief="flat",
            cursor="hand2",
            font=(FONT, 11, "bold"),
            padx=16,
            pady=11,
            command=self._trigger_toggle_skip,
        )
        self.btn_hero_skip.pack(side="left", fill="x", expand=True, padx=(0, 8))

        tk.Button(
            hero,
            text="⚡ 单次快跳 (F9)",
            bg="#b45309",
            fg="white",
            activebackground="#d97706",
            activeforeground="white",
            relief="flat",
            cursor="hand2",
            font=(FONT, 10, "bold"),
            padx=12,
            pady=11,
            command=self._trigger_oneshot_skip,
        ).pack(side="left", padx=(0, 6))

        tk.Button(
            hero,
            text="⏹ 急停 (F12)",
            bg="#7f1d1d",
            fg="#fecaca",
            activebackground="#dc2626",
            activeforeground="white",
            relief="flat",
            cursor="hand2",
            font=(FONT, 10, "bold"),
            padx=10,
            pady=11,
            command=self._trigger_emergency_stop,
        ).pack(side="left")

        # Live stats bar
        stat_row = tk.Frame(top_card, bg=CARD)
        stat_row.pack(fill="x", pady=(10, 0))

        self.lbl_live_status = tk.Label(
            stat_row,
            text="状态：待机（进入剧情按 F8，要做任务直接按 F7 自动传送到任务最近锚点并开跳过）",
            bg=CARD,
            fg=ACCENT,
            font=(FONT, 9, "bold"),
            anchor="w",
        )
        self.lbl_live_status.pack(side="left", fill="x", expand=True)

        self.lbl_counters = tk.Label(
            stat_row,
            text="跳过:0 | 确认:0 | 选项:0 | 推进:0",
            bg=CARD,
            fg=TEXT_DIM,
            font=("Consolas", 9),
        )
        self.lbl_counters.pack(side="right")

        # Two-column settings area: Left = Quest Rush Settings, Right = Story Skip Settings
        cols = tk.Frame(self.tab_main, bg=BG)
        cols.pack(fill="x", padx=6, pady=4)
        cols.columnconfigure(0, weight=1)
        cols.columnconfigure(1, weight=1)

        # --- Left Card: Quest Rush (传送到任务要求的地点) ---
        qcard = tk.Frame(
            cols, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=12, pady=10
        )
        qcard.grid(row=0, column=0, sticky="nsew", padx=(0, 5))

        tk.Label(
            qcard,
            text="🎯 任务目标自动传送设置 (F7)",
            bg=CARD,
            fg="#7dd3fc",
            font=(FONT, 10, "bold"),
        ).pack(anchor="w", pady=(0, 6))

        self.var_locate_mode = tk.StringVar(
            value=self.cfg.get("quest_rush", "locate_mode", default="quest_menu")
        )
        for val, label in [
            ("quest_menu", "方式1：按任务键(J) → 自动点「前往/定位」→ 传最近锚点（推荐）"),
            ("map_direct", "方式2：直接按地图键(M) → 找地图任务标 → 传最近锚点"),
            ("hud_tracker", "方式3：Alt+点击左侧任务追踪栏 → 居中任务 → 传最近锚点"),
        ]:
            tk.Radiobutton(
                qcard,
                text=label,
                variable=self.var_locate_mode,
                value=val,
                bg=CARD,
                fg=TEXT,
                selectcolor=CARD_ALT,
                activebackground=CARD,
                activeforeground=ACCENT,
                font=(FONT, 8),
                anchor="w",
                command=self._save_quest_rush_ui,
            ).pack(fill="x", pady=1)

        qrow1 = tk.Frame(qcard, bg=CARD)
        qrow1.pack(fill="x", pady=(6, 2))
        tk.Label(qrow1, text="任务键:", bg=CARD, fg=TEXT_DIM, font=(FONT, 8)).pack(side="left")
        self.var_quest_key = tk.StringVar(value=self.cfg.get("quest_rush", "quest_key", default="j"))
        e_qk = tk.Entry(
            qrow1, textvariable=self.var_quest_key, width=5, bg=CARD_ALT, fg=TEXT, insertbackground=TEXT, relief="flat"
        )
        e_qk.pack(side="left", padx=(4, 12))
        e_qk.bind("<FocusOut>", lambda _e: self._save_quest_rush_ui())

        tk.Label(qrow1, text="读条等待(ms):", bg=CARD, fg=TEXT_DIM, font=(FONT, 8)).pack(side="left")
        self.var_tp_wait = tk.IntVar(value=int(self.cfg.get("quest_rush", "tp_load_wait_ms", default=3200)))
        sp_wait = tk.Spinbox(
            qrow1, from_=500, to=12000, increment=200, textvariable=self.var_tp_wait,
            width=6, bg=CARD_ALT, fg=TEXT, relief="flat", command=self._save_quest_rush_ui
        )
        sp_wait.pack(side="left", padx=4)

        self.var_auto_skip_after_tp = tk.BooleanVar(
            value=bool(self.cfg.get("quest_rush", "auto_start_skip_after_tp", default=True))
        )
        tk.Checkbutton(
            qcard,
            text="传送到任务锚点后，自动开启【一键跳过剧情】",
            variable=self.var_auto_skip_after_tp,
            bg=CARD,
            fg="#86efac",
            selectcolor=CARD_ALT,
            activebackground=CARD,
            activeforeground="#86efac",
            font=(FONT, 8, "bold"),
            command=self._save_quest_rush_ui,
        ).pack(anchor="w", pady=(4, 2))

        self.var_color_quest_fb = tk.BooleanVar(
            value=bool(self.cfg.get("quest_rush", "use_color_quest_fallback", default=True))
        )
        tk.Checkbutton(
            qcard,
            text="未标定任务图标时，启用金色任务标识别 + 地图中心回退",
            variable=self.var_color_quest_fb,
            bg=CARD,
            fg=TEXT_DIM,
            selectcolor=CARD_ALT,
            activebackground=CARD,
            activeforeground=TEXT,
            font=(FONT, 8),
            command=self._save_quest_rush_ui,
        ).pack(anchor="w")

        qbtn_row = tk.Frame(qcard, bg=CARD)
        qbtn_row.pack(fill="x", pady=(8, 0))
        tk.Button(
            qbtn_row,
            text="🎯 仅传送任务点(不自动开跳过)",
            bg=CARD_ALT,
            fg=ACCENT,
            relief="flat",
            cursor="hand2",
            font=(FONT, 8, "bold"),
            padx=8,
            pady=4,
            command=lambda: self.quest_rusher.rush_async(auto_skip_override=False),
        ).pack(side="left", padx=(0, 6))
        tk.Button(
            qbtn_row,
            text="🔍 去标定锚点图标",
            bg=CARD_ALT,
            fg="#fbbf24",
            relief="flat",
            cursor="hand2",
            font=(FONT, 8, "bold"),
            padx=8,
            pady=4,
            command=lambda: self.nb.select(self.tab_calib),
        ).pack(side="left")

        # --- Right Card: Story Skipper Settings (一键跳过剧情) ---
        scard = tk.Frame(
            cols, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=12, pady=10
        )
        scard.grid(row=0, column=1, sticky="nsew", padx=(5, 0))

        tk.Label(
            scard,
            text="⚡ 一键跳过剧情引擎设置 (F8)",
            bg=CARD,
            fg="#7dd3fc",
            font=(FONT, 10, "bold"),
        ).pack(anchor="w", pady=(0, 6))

        self.var_skip_mode = tk.StringVar(
            value=self.cfg.get("story_skip", "mode", default="smart")
        )
        mode_row = tk.Frame(scard, bg=CARD)
        mode_row.pack(fill="x")
        for val, lbl in [
            ("smart", "智能视觉+OCR(推荐)"),
            ("turbo", "极速狂暴连点"),
            ("hold", "按住触发(侧键/热键)"),
        ]:
            tk.Radiobutton(
                mode_row,
                text=lbl,
                variable=self.var_skip_mode,
                value=val,
                bg=CARD,
                fg=TEXT,
                selectcolor=CARD_ALT,
                activebackground=CARD,
                activeforeground=ACCENT,
                font=(FONT, 8),
                command=self._save_skip_ui,
            ).pack(side="left", padx=(0, 6))

        # Advance keys
        krow = tk.Frame(scard, bg=CARD)
        krow.pack(fill="x", pady=(6, 2))
        tk.Label(krow, text="推进对话:", bg=CARD, fg=TEXT_DIM, font=(FONT, 8)).pack(side="left")
        self.var_send_space = tk.BooleanVar(value=bool(self.cfg.get("story_skip", "send_space", default=True)))
        self.var_send_f = tk.BooleanVar(value=bool(self.cfg.get("story_skip", "send_f", default=True)))
        self.var_send_click = tk.BooleanVar(
            value=bool(self.cfg.get("story_skip", "send_click_advance", default=False))
        )
        for v, t in [
            (self.var_send_space, "Space"),
            (self.var_send_f, "F键"),
            (self.var_send_click, "安全区点击"),
        ]:
            tk.Checkbutton(
                krow,
                text=t,
                variable=v,
                bg=CARD,
                fg=TEXT,
                selectcolor=CARD_ALT,
                activebackground=CARD,
                activeforeground=TEXT,
                font=(FONT, 8),
                command=self._save_skip_ui,
            ).pack(side="left", padx=4)

        # Behavior toggles
        brow1 = tk.Frame(scard, bg=CARD)
        brow1.pack(fill="x", pady=2)
        self.var_auto_confirm = tk.BooleanVar(
            value=bool(self.cfg.get("story_skip", "auto_click_confirm", default=True))
        )
        self.var_auto_choice = tk.BooleanVar(
            value=bool(self.cfg.get("story_skip", "auto_click_dialogue_choice", default=True))
        )
        self.var_choice_sweep = tk.BooleanVar(
            value=bool(self.cfg.get("story_skip", "dialogue_choice_fallback_clicks", default=False))
        )
        for v, t in [
            (self.var_auto_confirm, "自动点确认弹窗"),
            (self.var_auto_choice, "识别对话选项"),
            (self.var_choice_sweep, "盲点右侧选项区"),
        ]:
            tk.Checkbutton(
                brow1,
                text=t,
                variable=v,
                bg=CARD,
                fg=TEXT,
                selectcolor=CARD_ALT,
                activebackground=CARD,
                activeforeground=TEXT,
                font=(FONT, 8),
                command=self._save_skip_ui,
            ).pack(side="left", padx=(0, 6))

        brow2 = tk.Frame(scard, bg=CARD)
        brow2.pack(fill="x", pady=2)
        self.var_hold_skip = tk.BooleanVar(
            value=bool(self.cfg.get("story_skip", "hold_skip_button", default=False))
        )
        tk.Checkbutton(
            brow2,
            text="长按跳过按钮",
            variable=self.var_hold_skip,
            bg=CARD,
            fg=TEXT,
            selectcolor=CARD_ALT,
            activebackground=CARD,
            activeforeground=TEXT,
            font=(FONT, 8),
            command=self._save_skip_ui,
        ).pack(side="left")
        self.var_hold_skip_ms = tk.IntVar(
            value=int(self.cfg.get("story_skip", "hold_skip_ms", default=1150))
        )
        tk.Spinbox(
            brow2, from_=300, to=3000, increment=100, textvariable=self.var_hold_skip_ms,
            width=5, bg=CARD_ALT, fg=TEXT, relief="flat", command=self._save_skip_ui
        ).pack(side="left", padx=(2, 10))

        self.var_only_focused = tk.BooleanVar(
            value=bool(self.cfg.get("story_skip", "only_when_game_focused", default=True))
        )
        tk.Checkbutton(
            brow2,
            text="仅游戏前台生效",
            variable=self.var_only_focused,
            bg=CARD,
            fg=TEXT_DIM,
            selectcolor=CARD_ALT,
            activebackground=CARD,
            activeforeground=TEXT,
            font=(FONT, 8),
            command=self._save_skip_ui,
        ).pack(side="left")

        # Speed sliders
        srow = tk.Frame(scard, bg=CARD)
        srow.pack(fill="x", pady=(4, 0))
        tk.Label(srow, text="推进间隔(ms):", bg=CARD, fg=TEXT_DIM, font=(FONT, 8)).pack(side="left")
        self.var_adv_ms = tk.IntVar(
            value=int(self.cfg.get("story_skip", "advance_interval_ms", default=110))
        )
        tk.Scale(
            srow, from_=50, to=300, orient="horizontal", variable=self.var_adv_ms,
            bg=CARD, fg=TEXT, troughcolor=CARD_ALT, highlightthickness=0, length=110,
            command=lambda _v: self._save_skip_ui(),
        ).pack(side="left", padx=(2, 10))

        tk.Label(srow, text="识别间隔(ms):", bg=CARD, fg=TEXT_DIM, font=(FONT, 8)).pack(side="left")
        self.var_scan_ms = tk.IntVar(
            value=int(self.cfg.get("story_skip", "scan_interval_ms", default=140))
        )
        tk.Scale(
            srow, from_=80, to=400, orient="horizontal", variable=self.var_scan_ms,
            bg=CARD, fg=TEXT, troughcolor=CARD_ALT, highlightthickness=0, length=110,
            command=lambda _v: self._save_skip_ui(),
        ).pack(side="left")

        # Activity Log Panel
        log_card = tk.Frame(
            self.tab_main, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=10, pady=8
        )
        log_card.pack(fill="both", expand=True, padx=6, pady=(6, 6))

        lhdr = tk.Frame(log_card, bg=CARD)
        lhdr.pack(fill="x", pady=(0, 4))
        tk.Label(lhdr, text="📋 实时运行日志", bg=CARD, fg=TEXT_DIM, font=(FONT, 9, "bold")).pack(
            side="left"
        )
        tk.Button(
            lhdr,
            text="清空日志",
            bg=CARD_ALT,
            fg=TEXT_DIM,
            relief="flat",
            cursor="hand2",
            font=(FONT, 8),
            padx=8,
            command=self._clear_log,
        ).pack(side="right")

        self.txt_log = tk.Text(
            log_card,
            bg="#0b1018",
            fg="#cbd5e1",
            insertbackground=TEXT,
            relief="flat",
            font=("Consolas", 9),
            height=9,
            state="disabled",
            wrap="word",
        )
        self.txt_log.pack(fill="both", expand=True)

    # ------------------------------------------------------------------
    # TAB 2: Quest Anchor & Vision Calibration
    # ------------------------------------------------------------------
    def _build_calib_tab(self) -> None:
        tip = tk.Frame(
            self.tab_calib, bg="#0c2638", highlightbackground="#0369a1", highlightthickness=1, padx=12, pady=8
        )
        tip.pack(fill="x", padx=6, pady=(8, 6))
        tk.Label(
            tip,
            text=(
                "💡 使用说明：「跳过 / 确认 / 传送 / 前往」文字按钮已内置 Windows 原生中英文 OCR，开箱即用！\n"
                "   若要让【F7 自动找离任务最近的传送锚点】百发百中，只需打开游戏大地图，框选一次【传送锚点图标】即可（10秒搞定）！"
            ),
            bg="#0c2638",
            fg="#bae6fd",
            font=(FONT, 8),
            justify="left",
            anchor="w",
        ).pack(fill="x")

        grid = tk.Frame(self.tab_calib, bg=BG)
        grid.pack(fill="x", padx=6, pady=2)
        grid.columnconfigure(0, weight=1)
        grid.columnconfigure(1, weight=1)

        items = [
            ("anchor_icon", "⭐ 传送锚点图标（主）", "打开大地图，框选一个【已解锁】的传送锚点图标（F7 必选！）", None, None),
            ("anchor_icon_2", "⭐ 传送锚点图标（副/事务所）", "可选：若大地图有第二种传送图标（如事务所/大锚点）可再框选一个", None, None),
            ("quest_marker", "🎯 地图任务目标图标", "可选：框选大地图上的主线/支线任务图标（不框也会自动用金色识别+居中）", None, None),
            ("quest_locate_btn", "🧭 任务面板「前往/定位」按钮", "可选：打开任务面板(J)后框选右下角追踪/定位按钮（OCR已支持免标定）", ("quest_rush", "quest_locate_btn_pos"), ("quest_rush", "roi_quest_locate")),
            ("skip_btn", "⚡ 剧情「跳过」按钮", "可选：进入剧情后框选右上角跳过按钮（OCR已支持，标定后识别快10倍）", ("story_skip", "skip_pos"), ("story_skip", "roi_skip")),
            ("confirm_btn", "✅ 「确认跳过」弹窗按钮", "可选：弹出确认框时框选确认按钮（OCR已支持免标定）", ("story_skip", "confirm_pos"), ("story_skip", "roi_confirm")),
            ("dialog_choice", "💬 对话分支选项图标", "可选：遇到对话选项时框选选项左侧小图标，实现全自动选选项不卡壳", None, ("story_skip", "roi_choice")),
            ("teleport_btn", "🚀 地图「传送」按钮", "可选：选中锚点后框选右下角「传送」按钮（OCR已支持免标定）", ("teleport", "teleport_btn_pos"), ("teleport", "roi_teleport_btn")),
        ]

        for idx, (tpl_name, title, desc, pos_key, roi_key) in enumerate(items):
            r, c = divmod(idx, 2)
            card = tk.Frame(
                grid, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=10, pady=8
            )
            card.grid(row=r, column=c, sticky="nsew", padx=4, pady=4)

            top_r = tk.Frame(card, bg=CARD)
            top_r.pack(fill="x")
            tk.Label(top_r, text=title, bg=CARD, fg=TEXT, font=(FONT, 9, "bold")).pack(side="left")
            st_lbl = tk.Label(top_r, text="未标定", bg=CARD, fg=TEXT_DIM, font=(FONT, 8))
            st_lbl.pack(side="right")

            tk.Label(
                card, text=desc, bg=CARD, fg=TEXT_DIM, font=(FONT, 7), anchor="w", justify="left", wraplength=390
            ).pack(fill="x", pady=(2, 6))

            bot = tk.Frame(card, bg=CARD)
            bot.pack(fill="x")

            thumb = tk.Label(bot, text="无预览", bg="#0b1018", fg="#475569", width=10, height=2, font=(FONT, 7))
            thumb.pack(side="left", padx=(0, 8))

            tk.Button(
                bot,
                text="✂ 框选标定",
                bg=ACCENT_DARK,
                fg="white",
                relief="flat",
                cursor="hand2",
                font=(FONT, 8, "bold"),
                padx=10,
                pady=4,
                command=lambda n=tpl_name, t=title, pk=pos_key, rk=roi_key: self._start_calibration_snip(
                    n, t, pk, rk
                ),
            ).pack(side="left", padx=(0, 6))

            tk.Button(
                bot,
                text="清除",
                bg=CARD_ALT,
                fg="#fca5a5",
                relief="flat",
                cursor="hand2",
                font=(FONT, 8),
                padx=8,
                pady=4,
                command=lambda n=tpl_name: self._clear_template(n),
            ).pack(side="left")

            self._calib_cards[tpl_name] = {"status": st_lbl, "thumb": thumb}

        # Diagnostic & Map Preview Action Bar
        diag_bar = tk.Frame(
            self.tab_calib, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=12, pady=10
        )
        diag_bar.pack(fill="both", expand=True, padx=10, pady=(6, 6))

        btn_row = tk.Frame(diag_bar, bg=CARD)
        btn_row.pack(fill="x", pady=(0, 6))

        tk.Button(
            btn_row,
            text="🗺 测试地图【任务目标 & 最近锚点】识别（弹窗画框预览）",
            bg=TEAL,
            fg="white",
            relief="flat",
            cursor="hand2",
            font=(FONT, 9, "bold"),
            padx=12,
            pady=6,
            command=self._run_map_preview_popup,
        ).pack(side="left", padx=(0, 8))

        tk.Button(
            btn_row,
            text="🔍 测试剧情跳过/确认/传送 OCR 与模板识别",
            bg=CARD_ALT,
            fg=ACCENT,
            relief="flat",
            cursor="hand2",
            font=(FONT, 9, "bold"),
            padx=12,
            pady=6,
            command=self._run_vision_diagnostics,
        ).pack(side="left", padx=(0, 8))

        tk.Button(
            btn_row,
            text="📌 框选左侧任务追踪栏坐标",
            bg=CARD_ALT,
            fg="#fbbf24",
            relief="flat",
            cursor="hand2",
            font=(FONT, 8, "bold"),
            padx=10,
            pady=6,
            command=self._snip_hud_tracker_pos,
        ).pack(side="left")

        self.txt_diag = tk.Text(
            diag_bar,
            bg="#0b1018",
            fg="#a5f3fc",
            relief="flat",
            font=("Consolas", 9),
            height=5,
            state="disabled",
        )
        self.txt_diag.pack(fill="both", expand=True)

    # ------------------------------------------------------------------
    # TAB 3: Backup Custom Location Teleporter
    # ------------------------------------------------------------------
    def _build_backup_tp_tab(self) -> None:
        info = tk.Frame(self.tab_backup_tp, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=12, pady=8)
        info.pack(fill="x", padx=6, pady=(8, 6))
        tk.Label(
            info,
            text="🗺 备用功能：收藏/录制任意常用指定地点（如事务所、副本入口、日常刷怪点），一键或快捷键直达。",
            bg=CARD,
            fg=TEXT_DIM,
            font=(FONT, 8),
            anchor="w",
        ).pack(side="left", fill="x", expand=True)

        bar = tk.Frame(self.tab_backup_tp, bg=BG)
        bar.pack(fill="x", padx=6, pady=4)

        self.btn_record = tk.Button(
            bar,
            text="🔴 录制新传送点（自由操作全记录）",
            bg="#991b1b",
            fg="white",
            relief="flat",
            cursor="hand2",
            font=(FONT, 9, "bold"),
            padx=12,
            pady=6,
            command=self._toggle_record_waypoint,
        )
        self.btn_record.pack(side="left", padx=(0, 6))

        tk.Button(
            bar,
            text="🎯 框选地图地标添加",
            bg=TEAL,
            fg="white",
            relief="flat",
            cursor="hand2",
            font=(FONT, 9, "bold"),
            padx=10,
            pady=6,
            command=self._add_visual_waypoint,
        ).pack(side="left", padx=(0, 6))

        tk.Button(
            bar,
            text="🚀 立即传送选中地点",
            bg=GREEN_DARK,
            fg="white",
            relief="flat",
            cursor="hand2",
            font=(FONT, 9, "bold"),
            padx=12,
            pady=6,
            command=self._teleport_selected_waypoint,
        ).pack(side="left", padx=(0, 6))

        tk.Button(
            bar,
            text="✏ 编辑/热键",
            bg=CARD_ALT,
            fg=TEXT,
            relief="flat",
            cursor="hand2",
            font=(FONT, 8),
            padx=10,
            pady=6,
            command=self._edit_selected_waypoint,
        ).pack(side="left", padx=(0, 6))

        tk.Button(
            bar,
            text="🗑 删除",
            bg=CARD_ALT,
            fg="#fca5a5",
            relief="flat",
            cursor="hand2",
            font=(FONT, 8),
            padx=10,
            pady=6,
            command=self._delete_selected_waypoint,
        ).pack(side="left")

        self.lbl_rec_status = tk.Label(self.tab_backup_tp, text="", bg=BG, fg=AMBER, font=(FONT, 9, "bold"))
        self.lbl_rec_status.pack(fill="x", padx=8)

        # Waypoint Treeview
        tree_wrap = tk.Frame(self.tab_backup_tp, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        tree_wrap.pack(fill="both", expand=True, padx=6, pady=4)

        cols = ("name", "category", "mode", "hotkey", "detail")
        self.tree_wp = ttk.Treeview(tree_wrap, columns=cols, show="headings", style="Dark.Treeview")
        self.tree_wp.heading("name", text="地点名称")
        self.tree_wp.heading("category", text="分组")
        self.tree_wp.heading("mode", text="类型")
        self.tree_wp.heading("hotkey", text="快捷键")
        self.tree_wp.heading("detail", text="坐标/步骤信息")
        self.tree_wp.column("name", width=180)
        self.tree_wp.column("category", width=110)
        self.tree_wp.column("mode", width=95)
        self.tree_wp.column("hotkey", width=110)
        self.tree_wp.column("detail", width=310)
        self.tree_wp.pack(fill="both", expand=True)
        self.tree_wp.bind("<Double-1>", lambda _e: self._teleport_selected_waypoint())

        # Map timing settings footer
        mfoot = tk.Frame(self.tab_backup_tp, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=12, pady=8)
        mfoot.pack(fill="x", padx=6, pady=(4, 6))
        tk.Label(mfoot, text="地图按键:", bg=CARD, fg=TEXT_DIM, font=(FONT, 8)).pack(side="left")
        self.var_map_key = tk.StringVar(value=self.cfg.get("teleport", "map_key", default="m"))
        e_mk = tk.Entry(mfoot, textvariable=self.var_map_key, width=4, bg=CARD_ALT, fg=TEXT, relief="flat")
        e_mk.pack(side="left", padx=(4, 12))
        e_mk.bind("<FocusOut>", lambda _e: self._save_map_settings())

        tk.Label(mfoot, text="开图延迟(ms):", bg=CARD, fg=TEXT_DIM, font=(FONT, 8)).pack(side="left")
        self.var_map_delay = tk.IntVar(value=int(self.cfg.get("teleport", "map_open_delay_ms", default=750)))
        tk.Spinbox(
            mfoot, from_=200, to=2500, increment=50, textvariable=self.var_map_delay,
            width=6, bg=CARD_ALT, fg=TEXT, relief="flat", command=self._save_map_settings
        ).pack(side="left", padx=(4, 12))

        tk.Label(mfoot, text="选点延迟(ms):", bg=CARD, fg=TEXT_DIM, font=(FONT, 8)).pack(side="left")
        self.var_pt_delay = tk.IntVar(value=int(self.cfg.get("teleport", "point_click_delay_ms", default=420)))
        tk.Spinbox(
            mfoot, from_=150, to=2000, increment=50, textvariable=self.var_pt_delay,
            width=6, bg=CARD_ALT, fg=TEXT, relief="flat", command=self._save_map_settings
        ).pack(side="left", padx=(4, 12))

        tk.Label(mfoot, text="提示：双击列表任意行即可直接传送", bg=CARD, fg=TEXT_DIM, font=(FONT, 8)).pack(side="right")

    # ------------------------------------------------------------------
    # TAB 4: Hotkeys & Advanced Settings
    # ------------------------------------------------------------------
    def _build_settings_tab(self) -> None:
        hk_card = tk.Frame(
            self.tab_settings, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=12
        )
        hk_card.pack(fill="x", padx=6, pady=(8, 6))

        tk.Label(hk_card, text="⌨ 全局快捷键设置", bg=CARD, fg=ACCENT, font=(FONT, 10, "bold")).pack(
            anchor="w", pady=(0, 8)
        )

        self._hk_vars: Dict[str, tk.StringVar] = {}
        hk_fields = [
            ("quest_rush", "一键传送任务最近锚点 + 跳过剧情"),
            ("toggle_skip", "一键开关跳过剧情"),
            ("oneshot_skip", "单次快速跳过（点跳过+确认）"),
            ("hold_skip_key", "按住触发键（支持 x1鼠标后退侧键 / x2前进侧键 / caps lock / `）"),
            ("toggle_overlay", "显示/隐藏游戏内悬浮条"),
            ("emergency_stop", "全局紧急停止所有任务/跳过"),
        ]
        for key, label in hk_fields:
            row = tk.Frame(hk_card, bg=CARD)
            row.pack(fill="x", pady=3)
            tk.Label(row, text=label, bg=CARD, fg=TEXT, font=(FONT, 9), width=48, anchor="w").pack(side="left")
            var = tk.StringVar(value=self.cfg.get("hotkeys", key, default=""))
            self._hk_vars[key] = var
            tk.Entry(
                row, textvariable=var, width=18, bg=CARD_ALT, fg=ACCENT, insertbackground=TEXT,
                relief="flat", font=("Consolas", 9, "bold")
            ).pack(side="left", padx=6)

        tk.Button(
            hk_card,
            text="💾 保存并重新绑定快捷键",
            bg=ACCENT_DARK,
            fg="white",
            relief="flat",
            cursor="hand2",
            font=(FONT, 9, "bold"),
            padx=14,
            pady=6,
            command=self._save_hotkeys,
        ).pack(anchor="w", pady=(10, 0))

        # Overlay & Misc settings
        misc = tk.Frame(
            self.tab_settings, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=12
        )
        misc.pack(fill="x", padx=6, pady=6)

        tk.Label(misc, text="🎛 悬浮窗与防检测细节", bg=CARD, fg=ACCENT, font=(FONT, 10, "bold")).pack(
            anchor="w", pady=(0, 8)
        )

        r1 = tk.Frame(misc, bg=CARD)
        r1.pack(fill="x", pady=3)
        self.var_show_overlay = tk.BooleanVar(value=bool(self.cfg.get("ui", "show_overlay", default=True)))
        tk.Checkbutton(
            r1,
            text="显示游戏内顶置极简悬浮条 (F10 切换)",
            variable=self.var_show_overlay,
            bg=CARD,
            fg=TEXT,
            selectcolor=CARD_ALT,
            activebackground=CARD,
            activeforeground=TEXT,
            font=(FONT, 9),
            command=self._toggle_overlay_from_cb,
        ).pack(side="left", padx=(0, 16))

        self.var_restore_cursor = tk.BooleanVar(
            value=bool(self.cfg.get("story_skip", "restore_cursor", default=True))
        )
        tk.Checkbutton(
            r1,
            text="自动点击后还原鼠标原位",
            variable=self.var_restore_cursor,
            bg=CARD,
            fg=TEXT,
            selectcolor=CARD_ALT,
            activebackground=CARD,
            activeforeground=TEXT,
            font=(FONT, 9),
            command=self._save_misc_ui,
        ).pack(side="left", padx=(0, 16))

        self.var_jitter = tk.BooleanVar(value=bool(self.cfg.get("story_skip", "human_jitter", default=True)))
        tk.Checkbutton(
            r1,
            text="拟人微随机坐标与延迟",
            variable=self.var_jitter,
            bg=CARD,
            fg=TEXT,
            selectcolor=CARD_ALT,
            activebackground=CARD,
            activeforeground=TEXT,
            font=(FONT, 9),
            command=self._save_misc_ui,
        ).pack(side="left")

        r2 = tk.Frame(misc, bg=CARD)
        r2.pack(fill="x", pady=(8, 2))
        tk.Label(r2, text="锚点模板匹配阈值:", bg=CARD, fg=TEXT_DIM, font=(FONT, 8)).pack(side="left")
        self.var_anchor_th = tk.DoubleVar(value=float(self.cfg.get("quest_rush", "anchor_threshold", default=0.74)))
        tk.Scale(
            r2, from_=0.55, to=0.92, resolution=0.02, orient="horizontal",
            variable=self.var_anchor_th, bg=CARD, fg=TEXT, troughcolor=CARD_ALT,
            highlightthickness=0, length=150, command=lambda _v: self._save_misc_ui()
        ).pack(side="left", padx=(4, 18))

        tk.Label(r2, text="悬浮条透明度:", bg=CARD, fg=TEXT_DIM, font=(FONT, 8)).pack(side="left")
        self.var_alpha = tk.DoubleVar(value=float(self.cfg.get("ui", "overlay_alpha", default=0.88)))
        tk.Scale(
            r2, from_=0.45, to=1.0, resolution=0.05, orient="horizontal",
            variable=self.var_alpha, bg=CARD, fg=TEXT, troughcolor=CARD_ALT,
            highlightthickness=0, length=140, command=lambda _v: self._on_alpha_change()
        ).pack(side="left", padx=4)

        r3 = tk.Frame(misc, bg=CARD)
        r3.pack(fill="x", pady=(10, 0))
        tk.Button(
            r3,
            text="📂 打开模板图片目录",
            bg=CARD_ALT,
            fg=ACCENT,
            relief="flat",
            cursor="hand2",
            font=(FONT, 8, "bold"),
            padx=10,
            pady=5,
            command=lambda: os.startfile(TEMPLATES_DIR),
        ).pack(side="left", padx=(0, 8))

    # ------------------------------------------------------------------
    # Actions & Triggers
    # ------------------------------------------------------------------
    def _warmup_ocr(self) -> None:
        ok = self.vision.ocr.ensure_started()
        tag = self.vision.ocr.language_tag if ok else "不可用"
        self.root.after(
            0,
            lambda: self.badge_ocr.configure(
                text=f"✓ OCR就绪({tag})" if ok else "⚠ OCR不可用(仅模板)",
                bg="#14532d" if ok else "#7c2d12",
                fg="#bbf7d0" if ok else "#fed7aa",
            ),
        )
        if ok:
            self._log_threadsafe(f"✅ Windows 原生 OCR 引擎就绪 ({tag})，已支持免标定识别「跳过 / 确认 / 传送 / 前往」")

    def _trigger_quest_rush(self) -> None:
        self.quest_rusher.rush_async()

    def _trigger_toggle_skip(self) -> None:
        if self.cfg.get("story_skip", "mode") == "hold":
            self._log_threadsafe("ℹ 当前处于【按住触发模式】，请按住设定的侧键/按键跳过，或切回【智能视觉+OCR模式】用 F8 开关")
            return
        self.skipper.toggle()

    def _trigger_oneshot_skip(self) -> None:
        threading.Thread(target=self.skipper.oneshot_skip, daemon=True).start()

    def _trigger_emergency_stop(self) -> None:
        self.skipper.set_enabled(False)
        self.quest_rusher.cancel()
        self.teleporter.cancel()
        if self._recorder and self._recorder.is_recording:
            self._recorder.stop()
            self._recorder = None
            self.root.after(0, lambda: self.btn_record.configure(text="🔴 录制新传送点（自由操作全记录）", bg="#991b1b"))
        self._log_threadsafe("⏹ 已紧急停止所有跳过与传送操作 (F12)")
        self.root.after(0, lambda: self.overlay.set_status_flash("已急停", RED))

    def _trigger_waypoint_tp(self, wp_id: str) -> None:
        self.teleporter.teleport_async(wp_id)

    def _restore_main_window(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    # ------------------------------------------------------------------
    # Calibration & Map Preview
    # ------------------------------------------------------------------
    def _start_calibration_snip(
        self,
        tpl_name: str,
        title: str,
        pos_key: Optional[tuple],
        roi_key: Optional[tuple],
    ) -> None:
        win = self.skipper.get_game_window(force=True)
        if win:
            focus_window(win.hwnd)
        self.root.iconify()
        self.overlay.set_visible(False)

        def launch() -> None:
            open_snipper(
                self.root,
                self.capturer,
                win,
                f"框选【{title}】",
                lambda res: self._finish_calibration_snip(tpl_name, title, pos_key, roi_key, res),
            )

        self.root.after(260, launch)

    def _finish_calibration_snip(
        self,
        tpl_name: str,
        title: str,
        pos_key: Optional[tuple],
        roi_key: Optional[tuple],
        res: Optional[SnipResult],
    ) -> None:
        self.root.deiconify()
        if self.cfg.get("ui", "show_overlay", default=True):
            self.overlay.set_visible(True)
        if res is None:
            self._log_threadsafe(f"已取消框选【{title}】")
            return
        try:
            self.vision.save_template_from_crop(tpl_name, res.crop_bgr)
            if pos_key:
                self.cfg.set(pos_key[0], pos_key[1], [res.cx_rel, res.cy_rel])
            if roi_key:
                self.cfg.set(roi_key[0], roi_key[1], list(res.roi_norm))
            self._log_threadsafe(
                f"✅ 已标定【{title}】({res.crop_w}x{res.crop_h}px, 相对中心 {res.cx_rel:.3f},{res.cy_rel:.3f})"
            )
            self._refresh_calibration_cards()
        except Exception as exc:
            messagebox.showerror("保存失败", f"无法保存模板: {exc}")

    def _snip_hud_tracker_pos(self) -> None:
        win = self.skipper.get_game_window(force=True)
        if win:
            focus_window(win.hwnd)
        self.root.iconify()
        self.overlay.set_visible(False)

        def done(res: Optional[SnipResult]) -> None:
            self.root.deiconify()
            if self.cfg.get("ui", "show_overlay", default=True):
                self.overlay.set_visible(True)
            if res is None:
                return
            self.cfg.set("quest_rush", "hud_tracker_pos", [res.cx_rel, res.cy_rel])
            self._log_threadsafe(f"✅ 已标定左侧任务追踪栏点击位置 ({res.cx_rel:.3f}, {res.cy_rel:.3f})")

        self.root.after(
            260,
            lambda: open_snipper(
                self.root, self.capturer, win, "框选主界面左侧的任务追踪条目", done
            ),
        )

    def _clear_template(self, tpl_name: str) -> None:
        p = template_path(tpl_name)
        if os.path.exists(p):
            try:
                os.remove(p)
                self._log_threadsafe(f"🗑 已清除模板 {tpl_name}.png")
            except Exception as exc:
                messagebox.showerror("删除失败", str(exc))
        self._refresh_calibration_cards()

    def _refresh_calibration_cards(self) -> None:
        for tpl_name, widgets in self._calib_cards.items():
            p = template_path(tpl_name)
            if os.path.exists(p):
                widgets["status"].configure(text="✓ 已标定", fg=GREEN)
                try:
                    img = Image.open(p)
                    img.thumbnail((88, 36))
                    tk_img = ImageTk.PhotoImage(img)
                    self._thumb_refs[tpl_name] = tk_img
                    widgets["thumb"].configure(image=tk_img, text="", width=88, height=36)
                except Exception:
                    pass
            else:
                widgets["status"].configure(text="未标定(OCR兜底)" if tpl_name not in ("anchor_icon", "anchor_icon_2", "dialog_choice") else "未标定", fg=TEXT_DIM)
                widgets["thumb"].configure(image="", text="无预览", width=10, height=2)

    def _run_vision_diagnostics(self) -> None:
        self._set_diag_text("正在截取游戏画面并运行 OCR + 模板识别测试，请稍候...")

        def worker() -> None:
            res = self.skipper.run_diagnostics()
            self.root.after(0, lambda: self._set_diag_text(res))

        threading.Thread(target=worker, daemon=True).start()

    def _run_map_preview_popup(self) -> None:
        self._set_diag_text("正在扫描游戏大地图中的任务目标与所有传送锚点...")

        def worker() -> None:
            analysis = self.quest_rusher.preview_current_map()
            self.root.after(0, lambda: self._show_map_analysis_result(analysis))

        threading.Thread(target=worker, daemon=True).start()

    def _show_map_analysis_result(self, analysis: Optional[QuestMapAnalysis]) -> None:
        if analysis is None:
            self._set_diag_text("未检测到《白银之城》游戏窗口。请先打开游戏并进入大地图(M)再点测试。")
            return
        lines = [
            f"任务目标定位: {analysis.quest_source} @ ({analysis.quest_pos[0]}, {analysis.quest_pos[1]})",
            f"共识别到已解锁锚点: {len(analysis.anchors)} 个",
        ]
        if analysis.nearest_anchor:
            na = analysis.nearest_anchor
            lines.append(
                f"最近传送锚点: {na.label} @ ({na.cx}, {na.cy}) | 距离任务 {analysis.nearest_dist_px:.0f}px | 置信度 {na.confidence:.2f}"
            )
        else:
            lines.append("⚠ 未识别到任何传送锚点！请先点击上方【传送锚点图标（主）-> 框选标定】。")
        self._set_diag_text("\n".join(lines))

        # Show annotated map preview window
        pop = tk.Toplevel(self.root)
        pop.title("地图识别预览：绿十字=任务目标 | 蓝圈=所有锚点 | 黄线+青圈=选中最近锚点")
        pop.configure(bg=BG)
        rgb = cv2.cvtColor(analysis.annotated_bgr, cv2.COLOR_BGR2RGB)
        pil = Image.fromarray(rgb)
        pil.thumbnail((1120, 660))
        tk_img = ImageTk.PhotoImage(pil)
        lbl = tk.Label(pop, image=tk_img, bg=BG)
        lbl.image = tk_img  # keep ref
        lbl.pack(padx=8, pady=8)

    def _set_diag_text(self, text: str) -> None:
        self.txt_diag.configure(state="normal")
        self.txt_diag.delete("1.0", "end")
        self.txt_diag.insert("end", text)
        self.txt_diag.configure(state="disabled")

    # ------------------------------------------------------------------
    # Backup Custom Waypoints (Record / Snip / Manage)
    # ------------------------------------------------------------------
    def _refresh_waypoint_tree(self) -> None:
        for item in self.tree_wp.get_children():
            self.tree_wp.delete(item)
        for wp in self.waypoints.waypoints:
            mode_str = "录制步骤宏" if wp.mode == "macro" else "视觉地标"
            detail = (
                f"{len(wp.steps)} 步录制操作"
                if wp.mode == "macro"
                else f"({wp.map_rx:.3f}, {wp.map_ry:.3f})" + (f" [模板:{wp.template_name}]" if wp.template_name else "")
            )
            self.tree_wp.insert(
                "",
                "end",
                iid=wp.id,
                values=(wp.name, wp.category, mode_str, wp.hotkey.upper() if wp.hotkey else "-", detail),
            )

    def _toggle_record_waypoint(self) -> None:
        if self._recorder is not None and self._recorder.is_recording:
            steps = self._recorder.stop()
            self._recorder = None
            self.btn_record.configure(text="🔴 录制新传送点（自由操作全记录）", bg="#991b1b")
            self.lbl_rec_status.configure(text="")
            if not steps:
                messagebox.showinfo("未录制到步骤", "没有在游戏窗口内录制到有效操作。")
                return
            name = simpledialog.askstring("保存传送点", f"已录制 {len(steps)} 个操作步骤，请输入地点名称：", parent=self.root)
            if not name:
                return
            cat = simpledialog.askstring("地点分组", "请输入分组名称（可直接回车默认）：", initialvalue="常用地点", parent=self.root) or "常用地点"
            hk = simpledialog.askstring("绑定快捷键（可选）", "例如 ctrl+alt+1（留空则不绑定）：", initialvalue="", parent=self.root) or ""
            wp = self.teleporter.create_macro_waypoint(name=name, steps=steps, category=cat, hotkey=hk)
            self._refresh_waypoint_tree()
            self._register_all_hotkeys()
            self._log_threadsafe(f"✅ 已保存备用传送点【{wp.name}】({len(steps)}步)")
            return

        win = self.skipper.get_game_window(force=True)
        if not win:
            messagebox.showwarning("未检测到游戏", "请先打开《白银之城》游戏窗口后再开始录制。")
            return

        def on_step(step: Dict[str, Any], count: int) -> None:
            self.root.after(
                0,
                lambda: self.lbl_rec_status.configure(
                    text=f"🔴 录制中... 已记录 {count} 步（最新：{step.get('action')}）— 完成后请点击上方【停止并保存】"
                ),
            )

        self._recorder = WaypointRecorder(win, on_step=on_step)
        self._recorder.start()
        self.btn_record.configure(text="⏹ 停止录制并保存地点", bg=GREEN_DARK)
        self.lbl_rec_status.configure(
            text="🔴 录制已开始！请切回游戏：按 M 开地图 → 拖动/选点 → 点击传送 → 回来点【停止录制并保存】"
        )
        focus_window(win.hwnd)

    def _add_visual_waypoint(self) -> None:
        win = self.skipper.get_game_window(force=True)
        if not win:
            messagebox.showwarning("未检测到游戏", "请先打开《白银之城》大地图后再框选地标。")
            return
        focus_window(win.hwnd)
        self.root.iconify()
        self.overlay.set_visible(False)

        def done(res: Optional[SnipResult]) -> None:
            self.root.deiconify()
            if self.cfg.get("ui", "show_overlay", default=True):
                self.overlay.set_visible(True)
            if res is None:
                return
            name = simpledialog.askstring("地标名称", "请输入这个地图地标的名称：", parent=self.root)
            if not name:
                return
            tpl_id = f"wp_{abs(hash(name)) % 100000}"
            self.vision.save_template_from_crop(tpl_id, res.crop_bgr)
            hk = simpledialog.askstring("绑定快捷键（可选）", "例如 ctrl+alt+2（留空跳过）：", initialvalue="", parent=self.root) or ""
            wp = self.teleporter.create_map_point_waypoint(
                name=name, map_rx=res.cx_rel, map_ry=res.cy_rel, template_name=tpl_id, hotkey=hk
            )
            self._refresh_waypoint_tree()
            self._register_all_hotkeys()
            self._log_threadsafe(f"✅ 已添加视觉地标传送点【{wp.name}】")

        self.root.after(
            260,
            lambda: open_snipper(self.root, self.capturer, win, "框选大地图上的目标传送地标图标", done),
        )

    def _teleport_selected_waypoint(self) -> None:
        sel = self.tree_wp.selection()
        if not sel:
            messagebox.showinfo("提示", "请先在列表中选择一个备用传送点。")
            return
        self.teleporter.teleport_async(sel[0])

    def _edit_selected_waypoint(self) -> None:
        sel = self.tree_wp.selection()
        if not sel:
            return
        wp = self.waypoints.get_by_id(sel[0])
        if not wp:
            return
        new_name = simpledialog.askstring("修改名称", "地点名称：", initialvalue=wp.name, parent=self.root)
        if new_name:
            wp.name = new_name.strip()
        new_hk = simpledialog.askstring(
            "修改快捷键", "快捷键（如 ctrl+alt+1，留空取消）：", initialvalue=wp.hotkey, parent=self.root
        )
        if new_hk is not None:
            wp.hotkey = new_hk.strip().lower()
        self.waypoints.update(wp)
        self._refresh_waypoint_tree()
        self._register_all_hotkeys()

    def _delete_selected_waypoint(self) -> None:
        sel = self.tree_wp.selection()
        if not sel:
            return
        wp = self.waypoints.get_by_id(sel[0])
        if not wp:
            return
        if messagebox.askyesno("确认删除", f"确定要删除传送点【{wp.name}】吗？"):
            self.waypoints.remove(wp.id)
            self._refresh_waypoint_tree()
            self._register_all_hotkeys()

    # ------------------------------------------------------------------
    # Config Persistence & Global Hotkeys
    # ------------------------------------------------------------------
    def _save_quest_rush_ui(self) -> None:
        self.cfg.set("quest_rush", "locate_mode", self.var_locate_mode.get())
        self.cfg.set("quest_rush", "quest_key", self.var_quest_key.get().strip().lower() or "j")
        self.cfg.set("quest_rush", "tp_load_wait_ms", int(self.var_tp_wait.get()))
        self.cfg.set("quest_rush", "auto_start_skip_after_tp", bool(self.var_auto_skip_after_tp.get()))
        self.cfg.set("quest_rush", "use_color_quest_fallback", bool(self.var_color_quest_fb.get()))

    def _save_skip_ui(self) -> None:
        self.cfg.set("story_skip", "mode", self.var_skip_mode.get())
        self.cfg.set("story_skip", "send_space", bool(self.var_send_space.get()))
        self.cfg.set("story_skip", "send_f", bool(self.var_send_f.get()))
        self.cfg.set("story_skip", "send_click_advance", bool(self.var_send_click.get()))
        self.cfg.set("story_skip", "auto_click_confirm", bool(self.var_auto_confirm.get()))
        self.cfg.set("story_skip", "auto_click_dialogue_choice", bool(self.var_auto_choice.get()))
        self.cfg.set("story_skip", "dialogue_choice_fallback_clicks", bool(self.var_choice_sweep.get()))
        self.cfg.set("story_skip", "hold_skip_button", bool(self.var_hold_skip.get()))
        self.cfg.set("story_skip", "hold_skip_ms", int(self.var_hold_skip_ms.get()))
        self.cfg.set("story_skip", "only_when_game_focused", bool(self.var_only_focused.get()))
        self.cfg.set("story_skip", "advance_interval_ms", int(self.var_adv_ms.get()))
        self.cfg.set("story_skip", "scan_interval_ms", int(self.var_scan_ms.get()))

    def _save_map_settings(self) -> None:
        self.cfg.set("teleport", "map_key", self.var_map_key.get().strip().lower() or "m")
        self.cfg.set("teleport", "map_open_delay_ms", int(self.var_map_delay.get()))
        self.cfg.set("teleport", "point_click_delay_ms", int(self.var_pt_delay.get()))

    def _save_misc_ui(self) -> None:
        self.cfg.set("story_skip", "restore_cursor", bool(self.var_restore_cursor.get()))
        self.cfg.set("story_skip", "human_jitter", bool(self.var_jitter.get()))
        self.cfg.set("quest_rush", "anchor_threshold", round(float(self.var_anchor_th.get()), 2))

    def _toggle_overlay_from_cb(self) -> None:
        vis = bool(self.var_show_overlay.get())
        self.overlay.set_visible(vis)
        self.cfg.set("ui", "show_overlay", vis)

    def _on_alpha_change(self) -> None:
        a = round(float(self.var_alpha.get()), 2)
        self.overlay.set_alpha(a)
        self.cfg.set("ui", "overlay_alpha", a)

    def _save_hotkeys(self) -> None:
        for k, var in self._hk_vars.items():
            self.cfg.set("hotkeys", k, var.get().strip().lower())
        self._register_all_hotkeys()
        self._log_threadsafe("✅ 快捷键已更新并生效")

    def _register_all_hotkeys(self) -> None:
        for h in self._registered_hotkeys:
            try:
                keyboard.remove_hotkey(h)
            except Exception:
                pass
        self._registered_hotkeys.clear()

        def bind(hk: str, cb: Any) -> None:
            hk = (hk or "").strip().lower()
            if not hk or hk in ("x1", "x2"):
                return
            try:
                handle = keyboard.add_hotkey(hk, cb, suppress=False)
                self._registered_hotkeys.append(handle)
            except Exception as exc:
                self._log_threadsafe(f"⚠ 快捷键 [{hk}] 绑定失败: {exc}")

        bind(self.cfg.get("hotkeys", "quest_rush", default="f7"), self._trigger_quest_rush)
        bind(self.cfg.get("hotkeys", "toggle_skip", default="f8"), self._trigger_toggle_skip)
        bind(self.cfg.get("hotkeys", "oneshot_skip", default="f9"), self._trigger_oneshot_skip)
        bind(
            self.cfg.get("hotkeys", "toggle_overlay", default="f10"),
            lambda: self.root.after(0, self._toggle_overlay_hotkey),
        )
        bind(self.cfg.get("hotkeys", "emergency_stop", default="f12"), self._trigger_emergency_stop)

        for wp in self.waypoints.waypoints:
            if wp.hotkey:
                bind(wp.hotkey, lambda wid=wp.id: self._trigger_waypoint_tp(wid))

    def _toggle_overlay_hotkey(self) -> None:
        vis = self.overlay.toggle()
        self.var_show_overlay.set(vis)

    # ------------------------------------------------------------------
    # Live UI Updates & Shutdown
    # ------------------------------------------------------------------
    def _log_threadsafe(self, msg: str) -> None:
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}\n"

        def append() -> None:
            self.txt_log.configure(state="normal")
            self.txt_log.insert("end", line)
            self.txt_log.see("end")
            # Cap log length
            if int(self.txt_log.index("end-1c").split(".")[0]) > 400:
                self.txt_log.delete("1.0", "100.0")
            self.txt_log.configure(state="disabled")

        try:
            self.root.after(0, append)
        except Exception:
            pass

    def _clear_log(self) -> None:
        self.txt_log.configure(state="normal")
        self.txt_log.delete("1.0", "end")
        self.txt_log.configure(state="disabled")

    def _on_skipper_stats_threadsafe(self, st: SkipperStats) -> None:
        try:
            self.root.after(0, lambda: self._apply_skipper_stats(st))
        except Exception:
            pass

    def _apply_skipper_stats(self, st: SkipperStats) -> None:
        self.lbl_counters.configure(
            text=f"跳过:{st.skip_clicks} | 确认:{st.confirm_clicks} | 选项:{st.choice_clicks} | 推进:{st.advance_count}"
        )
        if st.active:
            self.btn_hero_skip.configure(text="⏸ 暂停跳过剧情 (F8)", bg=GREEN_DARK)
            self.lbl_live_status.configure(text=f"状态：运行中 — {st.last_action}", fg=GREEN)
        else:
            self.btn_hero_skip.configure(text="▶ 开启一键跳过剧情 (F8)", bg=ACCENT_DARK)
            self.lbl_live_status.configure(text=f"状态：{st.last_action}", fg=ACCENT)
        self.overlay.update_stats(st)

    def _on_action_status_threadsafe(self, text: str) -> None:
        try:
            self.root.after(0, lambda: self._apply_action_status(text))
        except Exception:
            pass

    def _apply_action_status(self, text: str) -> None:
        self.lbl_live_status.configure(text=f"状态：{text}", fg="#7dd3fc")
        self.overlay.set_status_flash(text, "#38bdf8")

    def _poll_status_periodic(self) -> None:
        win = self.skipper.get_game_window(force=False)
        if win:
            self.badge_game.configure(
                text=f"● 已连接 {win.width}x{win.height}", bg="#14532d", fg="#bbf7d0"
            )
        else:
            self.badge_game.configure(
                text="● 等待《白银之城》", bg=CARD_ALT, fg=TEXT_DIM
            )
        self.overlay.update_stats(self.skipper.stats)
        self.root.after(1000, self._poll_status_periodic)

    def _on_close(self) -> None:
        self.skipper.shutdown()
        self.quest_rusher.cancel()
        self.teleporter.cancel()
        if self._recorder and self._recorder.is_recording:
            self._recorder.stop()
        try:
            keyboard.unhook_all()
        except Exception:
            pass
        self.vision.close()
        try:
            self.overlay.win.destroy()
        except Exception:
            pass
        self.root.destroy()

    def run(self) -> None:
        self._log_threadsafe("✦ 白银之城辅助工具已启动！常用热键：F7=任务定位传送+跳过 | F8=开关跳过剧情 | F9=单次快跳 | F10=悬浮条 | F12=急停")
        self.root.mainloop()


if __name__ == "__main__":
    app = SilverPalaceHelperApp()
    app.run()
