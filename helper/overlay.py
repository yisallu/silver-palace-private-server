"""Always-on-top compact translucent HUD overlay for in-game control."""

from __future__ import annotations

import ctypes
from typing import Callable, List
import tkinter as tk

from config import ConfigManager, Waypoint
from story_skipper import SkipperStats

GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080


class FloatingOverlay:
    """Compact draggable top-most HUD pill bar."""

    def __init__(
        self,
        root: tk.Tk,
        cfg: ConfigManager,
        on_quest_rush: Callable[[], None],
        on_toggle_skip: Callable[[], None],
        on_oneshot_skip: Callable[[], None],
        on_teleport_id: Callable[[str], None],
        on_show_main: Callable[[], None],
        get_waypoints: Callable[[], List[Waypoint]],
    ) -> None:
        self.root = root
        self.cfg = cfg
        self.on_quest_rush = on_quest_rush
        self.on_toggle_skip = on_toggle_skip
        self.on_oneshot_skip = on_oneshot_skip
        self.on_teleport_id = on_teleport_id
        self.on_show_main = on_show_main
        self.get_waypoints = get_waypoints

        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        alpha = float(cfg.get("ui", "overlay_alpha", default=0.88))
        self.win.attributes("-alpha", max(0.45, min(1.0, alpha)))
        self.win.configure(bg="#0f172a")

        ox = int(cfg.get("ui", "overlay_x", default=24))
        oy = int(cfg.get("ui", "overlay_y", default=24))
        self.win.geometry(f"+{ox}+{oy}")

        self._drag_x = 0
        self._drag_y = 0

        self._build_ui()
        self.win.update_idletasks()
        self._apply_noactivate()

        if not cfg.get("ui", "show_overlay", default=True):
            self.win.withdraw()

    def _apply_noactivate(self) -> None:
        try:
            hwnd = ctypes.windll.user32.GetParent(self.win.winfo_id())
            if not hwnd:
                hwnd = self.win.winfo_id()
            style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            ctypes.windll.user32.SetWindowLongW(
                hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
            )
        except Exception:
            pass

    def _build_ui(self) -> None:
        outer = tk.Frame(
            self.win,
            bg="#0f172a",
            highlightbackground="#334155",
            highlightthickness=1,
            padx=6,
            pady=4,
        )
        outer.pack(fill="both", expand=True)

        drag = tk.Label(
            outer,
            text="⋮⋮",
            bg="#0f172a",
            fg="#64748b",
            font=("Segoe UI", 10, "bold"),
            cursor="fleur",
            padx=3,
        )
        drag.pack(side="left")
        drag.bind("<ButtonPress-1>", self._start_drag)
        drag.bind("<B1-Motion>", self._on_drag)
        drag.bind("<ButtonRelease-1>", self._end_drag)

        self.dot = tk.Label(
            outer, text="●", bg="#0f172a", fg="#64748b", font=("Segoe UI", 10)
        )
        self.dot.pack(side="left", padx=(2, 3))

        self.status_lbl = tk.Label(
            outer,
            text="待机",
            bg="#0f172a",
            fg="#e2e8f0",
            font=("Microsoft YaHei UI", 9, "bold"),
            width=12,
            anchor="w",
        )
        self.status_lbl.pack(side="left", padx=(0, 6))
        self.status_lbl.bind("<ButtonPress-1>", self._start_drag)
        self.status_lbl.bind("<B1-Motion>", self._on_drag)
        self.status_lbl.bind("<ButtonRelease-1>", self._end_drag)

        btn_style = dict(
            relief="flat",
            bd=0,
            cursor="hand2",
            font=("Microsoft YaHei UI", 8, "bold"),
            padx=8,
            pady=3,
        )

        self.btn_quest = tk.Button(
            outer,
            text="任务传送 F7",
            bg="#0e7490",
            fg="#ffffff",
            activebackground="#0891b2",
            activeforeground="white",
            command=self.on_quest_rush,
            **btn_style,
        )
        self.btn_quest.pack(side="left", padx=2)

        self.btn_skip = tk.Button(
            outer,
            text="跳过 F8",
            bg="#1e293b",
            fg="#38bdf8",
            activebackground="#0284c7",
            activeforeground="white",
            command=self.on_toggle_skip,
            **btn_style,
        )
        self.btn_skip.pack(side="left", padx=2)

        self.btn_once = tk.Button(
            outer,
            text="快跳 F9",
            bg="#1e293b",
            fg="#fbbf24",
            activebackground="#d97706",
            activeforeground="white",
            command=self.on_oneshot_skip,
            **btn_style,
        )
        self.btn_once.pack(side="left", padx=2)

        self.btn_tp = tk.Button(
            outer,
            text="备用地点 ▾",
            bg="#1e293b",
            fg="#a7f3d0",
            activebackground="#059669",
            activeforeground="white",
            command=self._show_tp_menu,
            **btn_style,
        )
        self.btn_tp.pack(side="left", padx=2)

        self.btn_main = tk.Button(
            outer,
            text="主控",
            bg="#1e293b",
            fg="#cbd5e1",
            activebackground="#475569",
            activeforeground="white",
            command=self.on_show_main,
            **btn_style,
        )
        self.btn_main.pack(side="left", padx=(2, 0))

    def _start_drag(self, event: tk.Event) -> None:
        self._drag_x = event.x_root - self.win.winfo_x()
        self._drag_y = event.y_root - self.win.winfo_y()

    def _on_drag(self, event: tk.Event) -> None:
        nx = event.x_root - self._drag_x
        ny = event.y_root - self._drag_y
        self.win.geometry(f"+{nx}+{ny}")

    def _end_drag(self, _event: tk.Event) -> None:
        self.cfg.set("ui", "overlay_x", self.win.winfo_x())
        self.cfg.set("ui", "overlay_y", self.win.winfo_y())

    def _show_tp_menu(self) -> None:
        menu = tk.Menu(
            self.win,
            tearoff=0,
            bg="#1e293b",
            fg="#f1f5f9",
            activebackground="#0284c7",
            activeforeground="white",
            font=("Microsoft YaHei UI", 9),
        )
        wps = self.get_waypoints()
        if not wps:
            menu.add_command(label="(暂无保存的传送点，请在主界面录制/添加)", state="disabled")
        else:
            for wp in wps[:20]:
                hk = f"  [{wp.hotkey.upper()}]" if wp.hotkey else ""
                menu.add_command(
                    label=f"📍 {wp.name}{hk}",
                    command=lambda wid=wp.id: self.on_teleport_id(wid),
                )
        bx = self.btn_tp.winfo_rootx()
        by = self.btn_tp.winfo_rooty() + self.btn_tp.winfo_height() + 2
        try:
            menu.tk_popup(bx, by)
        finally:
            menu.grab_release()

    def update_stats(self, st: SkipperStats) -> None:
        if st.active:
            self.dot.configure(fg="#22c55e")
            txt = f"跳过中 ×{st.skip_clicks}" if st.skip_clicks > 0 else "跳过运行中"
            self.status_lbl.configure(text=txt, fg="#86efac")
            self.btn_skip.configure(text="暂停 F8", bg="#166534", fg="#ffffff")
        else:
            self.dot.configure(fg="#64748b" if not st.game_found else "#38bdf8")
            txt = "已连接游戏" if st.game_found else "等待游戏"
            if st.mode == "hold":
                txt = "按住触发待机"
            self.status_lbl.configure(text=txt, fg="#cbd5e1")
            self.btn_skip.configure(text="跳过 F8", bg="#1e293b", fg="#38bdf8")

    def set_status_flash(self, text: str, color: str = "#38bdf8") -> None:
        self.dot.configure(fg=color)
        self.status_lbl.configure(text=text[:12], fg=color)

    def set_alpha(self, alpha: float) -> None:
        self.win.attributes("-alpha", max(0.45, min(1.0, alpha)))

    def set_visible(self, visible: bool) -> None:
        if visible:
            self.win.deiconify()
            self.win.attributes("-topmost", True)
            self._apply_noactivate()
        else:
            self.win.withdraw()

    def is_visible(self) -> bool:
        return bool(self.win.winfo_viewable())

    def toggle(self) -> bool:
        vis = not self.is_visible()
        self.set_visible(vis)
        self.cfg.set("ui", "show_overlay", vis)
        return vis
