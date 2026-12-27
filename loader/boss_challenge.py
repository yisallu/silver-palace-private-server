#!/usr/bin/env python3
"""白银之城 (1.0.1.11) 私服 — Boss战 / 副本一键挑战工具"""
import ctypes
import json
import os
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
import urllib.error
import urllib.parse
import urllib.request

ROZE_DIR = os.path.dirname(os.path.abspath(__file__))
CATALOG_PATH = os.path.join(ROZE_DIR, "boss_catalog.json")
BRIDGE_BASE = "http://127.0.0.1:30004"

# Enable crisp DPI scaling on Windows
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass

QUICK_BOSSES = [
    ("🔥 火葬场周本 Lv80\n告别与焚毁·六阶", 202016, "#9B2C2C"),
    ("✈️ 飞艇空战周本 Lv80\n永恒与瞬息·六阶", 202026, "#8B2635"),
    ("⚔️ 心境深渊 Lv80\n心境突破·六", 207009, "#553C9A"),
    ("👁️ 高难深渊 Lv70\n督察的管制(深渊)", 310008, "#4C51BF"),
    ("🐺 世界Boss Lv80\n狼王的狩猎·六阶", 204016, "#B7791F"),
    ("🛡️ 世界Boss Lv80\n骑士的决斗·六阶", 204066, "#975A16"),
    ("💥 世界Boss Lv80\n乱党的骚动·六阶", 204036, "#9C4221"),
    ("🦅 世界Boss Lv80\n督察的管制·六阶", 204026, "#2B6CB0"),
]

CATEGORIES = [
    "全部",
    "周本Boss战",
    "世界Boss战",
    "心境深渊/高难Boss",
    "大世界侵蚀/尸潮",
    "养成/圣核/材料副本",
    "角色试玩/训练",
    "其他副本",
]


def http_get_json(url: str, timeout: float = 3.0):
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class BossChallengeApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("白银之城私服 — Boss战 / 副本一键挑战工具 (v1.0.1.11)")
        self.root.geometry("1080x760")
        self.root.minsize(920, 660)
        self.root.configure(bg="#151821")

        self.catalog = self._load_catalog()
        self.by_id = {item["id"]: item for item in self.catalog}
        self.filtered = []
        self.selected_item = None
        self.current_category = tk.StringVar(value="周本Boss战")
        self.search_var = tk.StringVar()
        self.connected = False
        self._last_action_ts = 0.0

        self._setup_style()
        self._build_ui()
        self._apply_filter()
        self._poll_status()

    def _load_catalog(self):
        if not os.path.exists(CATALOG_PATH):
            return []
        try:
            with open(CATALOG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            # Sort: 周本 -> 心境深渊 -> 竞技场 -> 世界Boss -> others, descending level
            cat_order = {c: i for i, c in enumerate(CATEGORIES)}
            data.sort(key=lambda x: (cat_order.get(x.get("category", ""), 99), -x.get("level", 0), x.get("id", 0)))
            return data
        except Exception as e:
            messagebox.showerror("加载失败", f"无法读取副本目录 {CATALOG_PATH}:\n{e}")
            return []

    def _setup_style(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(
            "Treeview",
            background="#1E222D",
            foreground="#E2E8F0",
            fieldbackground="#1E222D",
            rowheight=28,
            font=("Microsoft YaHei UI", 10),
            borderwidth=0,
        )
        style.configure(
            "Treeview.Heading",
            background="#282D3B",
            foreground="#F6AD55",
            font=("Microsoft YaHei UI", 10, "bold"),
            borderwidth=0,
        )
        style.map("Treeview", background=[("selected", "#3B4A6B")], foreground=[("selected", "#FFFFFF")])

    def _build_ui(self):
        # Top Header Bar
        top = tk.Frame(self.root, bg="#1C202B", padx=16, pady=12)
        top.pack(fill="x")

        title_lbl = tk.Label(
            top,
            text="⚔️ 白银之城 · Boss战与副本一键直达",
            font=("Microsoft YaHei UI", 15, "bold"),
            fg="#F6E05E",
            bg="#1C202B",
        )
        title_lbl.pack(side="left")

        right_top = tk.Frame(top, bg="#1C202B")
        right_top.pack(side="right")

        self.status_lbl = tk.Label(
            right_top,
            text="● 正在检测私服连接...",
            font=("Microsoft YaHei UI", 10, "bold"),
            fg="#A0AEC0",
            bg="#1C202B",
        )
        self.status_lbl.pack(side="left", padx=(0, 12))

        tk.Button(
            right_top,
            text="💚 全队满血复活",
            font=("Microsoft YaHei UI", 9, "bold"),
            bg="#2F855A",
            fg="#FFFFFF",
            activebackground="#38A169",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=10,
            pady=5,
            cursor="hand2",
            command=self._heal_all,
        ).pack(side="left", padx=(0, 8))

        tk.Button(
            right_top,
            text="🏠 退出副本 / 回大世界",
            font=("Microsoft YaHei UI", 9, "bold"),
            bg="#2D3748",
            fg="#E2E8F0",
            activebackground="#4A5568",
            activeforeground="#FFFFFF",
            relief="flat",
            padx=10,
            pady=5,
            cursor="hand2",
            command=self._return_world,
        ).pack(side="left")

        # Quick Boss Launch Panel
        quick_frame = tk.LabelFrame(
            self.root,
            text=" 🔥 热门 Boss 一键直达（进入游戏大世界后直接点击开打） ",
            font=("Microsoft YaHei UI", 10, "bold"),
            fg="#F6AD55",
            bg="#151821",
            bd=1,
            relief="groove",
            padx=10,
            pady=8,
        )
        quick_frame.pack(fill="x", padx=14, pady=(10, 6))

        for i, (label, did, color) in enumerate(QUICK_BOSSES):
            r, c = divmod(i, 4)
            btn = tk.Button(
                quick_frame,
                text=label,
                font=("Microsoft YaHei UI", 9, "bold"),
                bg=color,
                fg="#FFFFFF",
                activebackground="#D69E2E",
                activeforeground="#1A202C",
                relief="flat",
                pady=7,
                cursor="hand2",
                command=lambda d=did: self._trigger_enter_dungeon(d),
            )
            btn.grid(row=r, column=c, sticky="ew", padx=5, pady=4)
            quick_frame.columnconfigure(c, weight=1)

        # Filter & Search Bar
        filter_bar = tk.Frame(self.root, bg="#151821", padx=14, pady=4)
        filter_bar.pack(fill="x")

        cat_frame = tk.Frame(filter_bar, bg="#151821")
        cat_frame.pack(side="left", fill="x", expand=True)

        self.cat_buttons = {}
        for cat in CATEGORIES:
            b = tk.Button(
                cat_frame,
                text=cat,
                font=("Microsoft YaHei UI", 9),
                relief="flat",
                padx=8,
                pady=4,
                cursor="hand2",
                command=lambda c=cat: self._select_category(c),
            )
            b.pack(side="left", padx=2, pady=2)
            self.cat_buttons[cat] = b

        search_frame = tk.Frame(self.root, bg="#151821", padx=14, pady=4)
        search_frame.pack(fill="x")

        tk.Label(
            search_frame,
            text="🔍 搜索 Boss / 副本名 / ID：",
            font=("Microsoft YaHei UI", 10),
            fg="#CBD5E0",
            bg="#151821",
        ).pack(side="left")

        search_entry = tk.Entry(
            search_frame,
            textvariable=self.search_var,
            font=("Microsoft YaHei UI", 10),
            bg="#232836",
            fg="#FFFFFF",
            insertbackground="#FFFFFF",
            relief="flat",
            width=36,
        )
        search_entry.pack(side="left", padx=8, ipady=4)
        self.search_var.trace_add("write", lambda *_: self._apply_filter())

        self.count_lbl = tk.Label(
            search_frame,
            text="",
            font=("Microsoft YaHei UI", 9),
            fg="#A0AEC0",
            bg="#151821",
        )
        self.count_lbl.pack(side="right")

        # Main Treeview Table
        table_frame = tk.Frame(self.root, bg="#151821", padx=14, pady=4)
        table_frame.pack(fill="both", expand=True)

        cols = ("id", "category", "group", "name", "level", "map_type")
        self.tree = ttk.Treeview(table_frame, columns=cols, show="headings", selectmode="browse")
        self.tree.heading("id", text="副本 ID")
        self.tree.heading("category", text="分类")
        self.tree.heading("group", text=" Boss/副本组 ")
        self.tree.heading("name", text="挑战名称")
        self.tree.heading("level", text="等级")
        self.tree.heading("map_type", text="战斗场景")

        self.tree.column("id", width=95, anchor="center")
        self.tree.column("category", width=135, anchor="center")
        self.tree.column("group", width=145, anchor="w")
        self.tree.column("name", width=215, anchor="w")
        self.tree.column("level", width=70, anchor="center")
        self.tree.column("map_type", width=250, anchor="w")

        vsb = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", lambda _e: self._on_enter_selected())

        # Bottom Detail & Action Bar
        bottom = tk.Frame(self.root, bg="#1C202B", padx=16, pady=12)
        bottom.pack(fill="x", side="bottom")

        left_info = tk.Frame(bottom, bg="#1C202B")
        left_info.pack(side="left", fill="both", expand=True, padx=(0, 14))

        self.detail_title = tk.Label(
            left_info,
            text="请选择一个 Boss 或副本（双击列表行也可直接进入挑战）",
            font=("Microsoft YaHei UI", 11, "bold"),
            fg="#F6E05E",
            bg="#1C202B",
            anchor="w",
        )
        self.detail_title.pack(fill="x")

        self.detail_desc = tk.Label(
            left_info,
            text="提示：周本/心境深渊直接切入独立 Boss 战场景；世界Boss与大世界副本双击/点击后会自动先传送至Boss入口并在加载完成后自动开战（约3-5秒，请勿连点）。",
            font=("Microsoft YaHei UI", 9),
            fg="#CBD5E0",
            bg="#1C202B",
            anchor="w",
            justify="left",
            wraplength=680,
        )
        self.detail_desc.pack(fill="x", pady=(4, 0))

        self.feedback_lbl = tk.Label(
            left_info,
            text="",
            font=("Microsoft YaHei UI", 9, "bold"),
            fg="#68D391",
            bg="#1C202B",
            anchor="w",
        )
        self.feedback_lbl.pack(fill="x", pady=(6, 0))

        btn_box = tk.Frame(bottom, bg="#1C202B")
        btn_box.pack(side="right")

        self.tp_btn = tk.Button(
            btn_box,
            text="📍 传送到Boss入口",
            font=("Microsoft YaHei UI", 10, "bold"),
            bg="#2B6CB0",
            fg="#FFFFFF",
            activebackground="#3182CE",
            relief="flat",
            padx=14,
            pady=10,
            cursor="hand2",
            state="disabled",
            command=self._on_teleport_selected,
        )
        self.tp_btn.pack(side="left", padx=(0, 8))

        self.enter_btn = tk.Button(
            btn_box,
            text="⚔️ 立即进入挑战",
            font=("Microsoft YaHei UI", 11, "bold"),
            bg="#C53030",
            fg="#FFFFFF",
            activebackground="#E53E3E",
            relief="flat",
            padx=20,
            pady=10,
            cursor="hand2",
            command=self._on_enter_selected,
        )
        self.enter_btn.pack(side="left")

        self._update_category_button_styles()

    def _select_category(self, cat: str):
        self.current_category.set(cat)
        self._update_category_button_styles()
        self._apply_filter()

    def _update_category_button_styles(self):
        cur = self.current_category.get()
        for cat, btn in self.cat_buttons.items():
            if cat == cur:
                btn.configure(bg="#D69E2E", fg="#1A202C", font=("Microsoft YaHei UI", 9, "bold"))
            else:
                btn.configure(bg="#262B38", fg="#CBD5E0", font=("Microsoft YaHei UI", 9))

    def _apply_filter(self):
        cat = self.current_category.get()
        kw = self.search_var.get().strip().lower()
        self.filtered = []
        for item in self.catalog:
            if cat != "全部" and item.get("category") != cat:
                continue
            if kw:
                hay = f"{item['id']} {item.get('group_name','')} {item.get('name','')} {item.get('category','')} {item.get('level_path','')}".lower()
                if kw not in hay:
                    continue
            self.filtered.append(item)

        self.tree.delete(*self.tree.get_children())
        for item in self.filtered:
            scene = item.get("level_path", "").split("/")[-1].split(".")[0]
            if item.get("is_open_world"):
                scene_str = f"大世界 ({scene})"
            else:
                scene_str = f"独立Boss场 ({scene})"
            self.tree.insert(
                "",
                "end",
                iid=str(item["id"]),
                values=(
                    item["id"],
                    item.get("category", ""),
                    item.get("group_name", ""),
                    item.get("name", ""),
                    f"Lv.{item.get('level', 0)}",
                    scene_str,
                ),
            )
        self.count_lbl.configure(text=f"共 {len(self.filtered)} 项")

    def _on_select(self, _event=None):
        sel = self.tree.selection()
        if not sel:
            self.selected_item = None
            self.tp_btn.configure(state="disabled")
            return
        did = int(sel[0])
        item = self.by_id.get(did)
        self.selected_item = item
        if not item:
            return
        tp_id = item.get("teleport_id", 0)
        self.detail_title.configure(
            text=f"[{item['id']}] {item.get('group_name','')} — {item.get('name','')}  (推荐 Lv.{item.get('level',0)})"
        )
        desc = (item.get("desc") or "").replace("\n", " ").strip()
        if not desc:
            desc = f"场景地图: {item.get('level_path','')} | MapID: {item.get('map_id')}"
        self.detail_desc.configure(text=desc)
        self.tp_btn.configure(state="normal" if tp_id else "disabled")

    def _on_enter_selected(self):
        if not self.selected_item:
            self._set_feedback("请先在列表中选中一个 Boss 或副本！", error=True)
            return
        self._trigger_enter_dungeon(self.selected_item["id"])

    def _check_cooldown(self) -> bool:
        now = time.monotonic()
        if now - self._last_action_ts < 2.5:
            remain = round(2.5 - (now - self._last_action_ts), 1)
            self._set_feedback(f"⏳ 正在切换场景，请 {remain} 秒后再点击...", error=False)
            return False
        self._last_action_ts = now
        return True

    def _on_teleport_selected(self):
        if not self.selected_item:
            return
        tp_id = self.selected_item.get("teleport_id", 0)
        if not tp_id:
            return
        if not self._check_cooldown():
            return
        name = self.selected_item.get("name", "")
        self._set_feedback(f"正在传送到「{name}」附近传送点 (TP={tp_id})...", error=False)

        def worker():
            try:
                res = http_get_json(f"{BRIDGE_BASE}/teleport?teleport_id={tp_id}")
                if res.get("ok"):
                    self.root.after(0, lambda: self._set_feedback(f"✅ 已触发传送至「{name}」(TP={tp_id})，请切回游戏查看！", error=False))
                else:
                    err = res.get("error", "未知错误")
                    self.root.after(0, lambda: self._set_feedback(f"❌ 传送失败：{err}", error=True))
            except urllib.error.HTTPError as exc:
                try:
                    msg = json.loads(exc.read().decode("utf-8")).get("error", str(exc))
                except Exception:
                    msg = str(exc)
                self.root.after(0, lambda: self._set_feedback(f"❌ {msg}", error=True))
            except Exception as exc:
                self.root.after(0, lambda: self._set_feedback(f"❌ 无法连接私服网关：{exc}", error=True))

        threading.Thread(target=worker, daemon=True).start()

    def _trigger_enter_dungeon(self, dungeon_id: int):
        if not self._check_cooldown():
            return
        item = self.by_id.get(dungeon_id)
        label = f"{item['name']} (ID={dungeon_id})" if item else f"副本 ID={dungeon_id}"
        is_ow = bool(item and item.get("is_open_world"))
        self._set_feedback(f"正在向游戏发送进入指令：{label}...", error=False)

        def worker():
            try:
                res = http_get_json(f"{BRIDGE_BASE}/enter_dungeon?id={dungeon_id}&times=1")
                if res.get("ok"):
                    if is_ow:
                        ok_msg = f"✅ 已触发「{label}」：将自动传送至世界Boss入口并在加载后自动开战，请切回游戏！"
                    else:
                        ok_msg = f"✅ 已发送进入「{label}」指令！请立即切回游戏窗口开始战斗！"
                    self.root.after(0, lambda: self._set_feedback(ok_msg, error=False))
                else:
                    err = res.get("error", "未知错误")
                    self.root.after(0, lambda: self._set_feedback(f"❌ 进入失败：{err}", error=True))
            except urllib.error.HTTPError as exc:
                try:
                    msg = json.loads(exc.read().decode("utf-8")).get("error", str(exc))
                except Exception:
                    msg = str(exc)
                self.root.after(0, lambda: self._set_feedback(f"❌ {msg}", error=True))
            except Exception as exc:
                self.root.after(0, lambda: self._set_feedback(f"❌ 无法连接私服网关 (请确认私服已启动)：{exc}", error=True))

        threading.Thread(target=worker, daemon=True).start()

    def _heal_all(self):
        self._set_feedback("正在复活并恢复全部角色至满血...", error=False)

        def worker():
            try:
                res = http_get_json(f"{BRIDGE_BASE}/heal_all")
                if res.get("ok"):
                    self.root.after(0, lambda: self._set_feedback("✅ 已复活并恢复全部角色满血！请切回游戏查看！", error=False))
                else:
                    err = res.get("error", "未知错误")
                    self.root.after(0, lambda: self._set_feedback(f"❌ 复活失败：{err}", error=True))
            except urllib.error.HTTPError as exc:
                try:
                    msg = json.loads(exc.read().decode("utf-8")).get("error", str(exc))
                except Exception:
                    msg = str(exc)
                self.root.after(0, lambda: self._set_feedback(f"❌ {msg}", error=True))
            except Exception as exc:
                self.root.after(0, lambda: self._set_feedback(f"❌ 操作失败：{exc}", error=True))

        threading.Thread(target=worker, daemon=True).start()

    def _return_world(self):
        if not self._check_cooldown():
            return
        self._set_feedback("正在发送退出副本并返回大世界指令...", error=False)

        def worker():
            try:
                res = http_get_json(f"{BRIDGE_BASE}/leave_dungeon")
                if res.get("ok"):
                    self.root.after(0, lambda: self._set_feedback("✅ 已发送返回大世界指令，请切回游戏查看！", error=False))
                else:
                    err = res.get("error", "未知错误")
                    self.root.after(0, lambda: self._set_feedback(f"❌ 返回失败：{err}", error=True))
            except urllib.error.HTTPError as exc:
                try:
                    msg = json.loads(exc.read().decode("utf-8")).get("error", str(exc))
                except Exception:
                    msg = str(exc)
                self.root.after(0, lambda: self._set_feedback(f"❌ {msg}", error=True))
            except Exception as exc:
                self.root.after(0, lambda: self._set_feedback(f"❌ 操作失败：{exc}", error=True))

        threading.Thread(target=worker, daemon=True).start()

    def _set_feedback(self, text: str, error: bool = False):
        self.feedback_lbl.configure(text=text, fg="#FC8181" if error else "#68D391")

    def _poll_status(self):
        def worker():
            connected = False
            bridge_up = False
            try:
                st = http_get_json(f"{BRIDGE_BASE}/status", timeout=1.5)
                bridge_up = True
                gates = st.get("active_gate_sessions") or []
                connected = any(g.get("handshake_ok") for g in gates)
            except Exception:
                pass
            self.root.after(0, lambda: self._update_status_ui(bridge_up, connected))

        threading.Thread(target=worker, daemon=True).start()
        self.root.after(2000, self._poll_status)

    def _update_status_ui(self, bridge_up: bool, connected: bool):
        self.connected = connected
        if connected:
            self.status_lbl.configure(text="● 游戏已在线 (随时可一键挑战)", fg="#68D391")
        elif bridge_up:
            self.status_lbl.configure(text="● 私服已启动 · 等待游戏进入大世界", fg="#F6AD55")
        else:
            self.status_lbl.configure(text="● 私服未启动 (请先运行 2_一键启动新版白银之城私服.bat)", fg="#FC8181")


def main():
    root = tk.Tk()
    app = BossChallengeApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
