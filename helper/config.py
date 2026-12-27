"""Configuration and persistent storage for SilverPalaceHelper."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
WAYPOINTS_PATH = os.path.join(BASE_DIR, "waypoints.json")
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")

os.makedirs(TEMPLATES_DIR, exist_ok=True)


DEFAULT_CONFIG: Dict[str, Any] = {
    "target_process_names": [
        "SilverPalaceClient-Win64-Shipping.exe",
        "SilverPalaceClient.exe",
    ],
    "target_window_keywords": [
        "SilverPalace",
        "Silver Palace",
        "白银之城",
    ],
    "hotkeys": {
        "quest_rush": "f7",
        "toggle_skip": "f8",
        "oneshot_skip": "f9",
        "hold_skip_key": "x1",  # "x1" (Mouse Side Back), "x2" (Mouse Side Forward), or key name like "caps lock" / "`"
        "toggle_overlay": "f10",
        "emergency_stop": "f12",
    },
    "quest_rush": {
        "locate_mode": "quest_menu",  # "quest_menu" (J->定位->最近锚点) | "map_direct" (M->找任务标->最近锚点) | "hud_tracker" (Alt+点左侧任务栏->最近锚点)
        "quest_key": "j",
        "quest_open_delay_ms": 720,
        "after_locate_delay_ms": 850,
        "quest_locate_keywords": [
            "前往", "定位", "追踪", "查看地图", "跳转", "地图查看",
            "Navigate", "Track", "Locate", "View Map", "Go",
        ],
        "roi_quest_locate": [0.45, 0.68, 1.00, 1.00],
        "quest_locate_btn_pos": [0.86, 0.88],
        "hud_tracker_pos": [0.095, 0.305],
        "use_alt_for_hud_click": True,
        "map_center_as_quest_fallback": True,
        "use_color_quest_fallback": True,
        "auto_zoom_out_retries": 2,
        "zoom_out_ticks": -4,
        "anchor_threshold": 0.74,
        "quest_marker_threshold": 0.74,
        "map_safe_margin": [0.10, 0.10, 0.90, 0.88],
        "auto_start_skip_after_tp": True,
        "tp_load_wait_ms": 3200,
    },
    "story_skip": {
        "mode": "smart",  # "smart" (OCR+Template+Advance), "turbo" (Blind+Hotspot), "hold" (Hold key)
        "use_ocr": True,
        "use_template": True,
        "template_threshold": 0.78,
        "scan_interval_ms": 140,
        "advance_interval_ms": 110,
        "send_space": True,
        "send_f": True,
        "send_click_advance": False,
        "advance_click_pos": [0.50, 0.88],  # safe bottom-center dialogue area
        "hold_skip_button": False,  # long-press skip button instead of single click
        "hold_skip_ms": 1150,
        "auto_click_confirm": True,
        "auto_click_dialogue_choice": True,
        "dialogue_choice_fallback_clicks": False,  # sweep right-side choice area in turbo mode
        "dialogue_choice_points": [
            [0.74, 0.60],
            [0.74, 0.67],
            [0.74, 0.74],
        ],
        "restore_cursor": True,
        "human_jitter": True,
        "only_when_game_focused": True,
        # Fallback normalized positions (used in turbo mode or if calibrated manually)
        "skip_pos": [0.935, 0.058],
        "confirm_pos": [0.585, 0.615],
        # Search ROIs [x1, y1, x2, y2] in normalized client coords
        "roi_skip": [0.76, 0.00, 1.00, 0.16],
        "roi_confirm": [0.28, 0.35, 0.74, 0.76],
        "roi_choice": [0.55, 0.42, 0.96, 0.86],
        # OCR keywords
        "skip_keywords": ["跳过", "Skip", "SKIP", "略过", "长按跳过"],
        "confirm_keywords": ["确认", "确定", "Confirm", "CONFIRM", "OK"],
    },
    "teleport": {
        "map_key": "m",
        "map_open_delay_ms": 750,
        "point_click_delay_ms": 420,
        "after_teleport_delay_ms": 350,
        "use_ocr_teleport_btn": True,
        "use_template_teleport_btn": True,
        "teleport_keywords": ["传送", "快速传送", "前往", "Teleport", "Fast Travel", "Travel"],
        "roi_teleport_btn": [0.55, 0.65, 1.00, 1.00],
        "teleport_btn_pos": [0.875, 0.905],
    },
    "ui": {
        "show_overlay": True,
        "overlay_x": 24,
        "overlay_y": 24,
        "overlay_alpha": 0.88,
    },
}


def deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    result = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = deep_merge(result[k], v)
        else:
            result[k] = v
    return result


class ConfigManager:
    def __init__(self, path: str = CONFIG_PATH) -> None:
        self.path = path
        self.data: Dict[str, Any] = self.load()

    def load(self) -> Dict[str, Any]:
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                return deep_merge(DEFAULT_CONFIG, loaded)
            except Exception:
                pass
        return deep_merge(DEFAULT_CONFIG, {})

    def save(self) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def get(self, *keys: str, default: Any = None) -> Any:
        cur: Any = self.data
        for k in keys:
            if isinstance(cur, dict) and k in cur:
                cur = cur[k]
            else:
                return default
        return cur

    def set(self, *keys_and_value: Any) -> None:
        *keys, value = keys_and_value
        cur = self.data
        for k in keys[:-1]:
            if k not in cur or not isinstance(cur[k], dict):
                cur[k] = {}
            cur = cur[k]
        cur[keys[-1]] = value
        self.save()


@dataclass
class WaypointStep:
    """Single recorded step in a teleport sequence."""

    action: str  # "key", "click", "drag", "scroll", "wait", "click_template", "click_teleport_btn"
    rx: float = 0.0
    ry: float = 0.0
    rx2: float = 0.0
    ry2: float = 0.0
    key: str = ""
    delta: int = 0
    delay_ms: int = 250
    template: str = ""


@dataclass
class Waypoint:
    id: str
    name: str
    category: str = "默认分组"
    mode: str = "map_point"  # "map_point" | "macro"
    hotkey: str = ""  # e.g. "ctrl+alt+1"
    # For map_point mode:
    map_rx: float = 0.5
    map_ry: float = 0.5
    template_name: str = ""  # optional landmark PNG in templates/
    pan_steps: List[Dict[str, Any]] = field(default_factory=list)
    # For macro mode:
    steps: List[Dict[str, Any]] = field(default_factory=list)
    notes: str = ""


class WaypointManager:
    def __init__(self, path: str = WAYPOINTS_PATH) -> None:
        self.path = path
        self.waypoints: List[Waypoint] = self.load()

    def load(self) -> List[Waypoint]:
        if not os.path.exists(self.path):
            return []
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            result: List[Waypoint] = []
            for item in raw:
                result.append(Waypoint(**item))
            return result
        except Exception:
            return []

    def save(self) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump([asdict(w) for w in self.waypoints], f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def add(self, wp: Waypoint) -> None:
        self.waypoints.append(wp)
        self.save()

    def update(self, wp: Waypoint) -> None:
        for i, existing in enumerate(self.waypoints):
            if existing.id == wp.id:
                self.waypoints[i] = wp
                self.save()
                return
        self.add(wp)

    def remove(self, wp_id: str) -> None:
        self.waypoints = [w for w in self.waypoints if w.id != wp_id]
        self.save()

    def get_by_id(self, wp_id: str) -> Optional[Waypoint]:
        for w in self.waypoints:
            if w.id == wp_id:
                return w
        return None


def template_path(name: str) -> str:
    if not name.lower().endswith(".png"):
        name = f"{name}.png"
    return os.path.join(TEMPLATES_DIR, name)
