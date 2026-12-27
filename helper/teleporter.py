"""Waypoint fast-travel executor and interactive macro recorder for Silver Palace."""

from __future__ import annotations

import math
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from pynput import keyboard as pynput_kb
from pynput import mouse as pynput_mouse

from config import ConfigManager, Waypoint, WaypointManager
from vision import DetectionResult, VisionDetector
from win32_helper import (
    ScreenCapturer,
    WindowInfo,
    click_screen,
    drag_screen,
    find_game_window,
    focus_window,
    scroll_wheel,
    send_key,
)

LogCallback = Callable[[str], None]
StatusCallback = Callable[[str], None]


def _pynput_key_to_name(key: Any) -> Optional[str]:
    if isinstance(key, pynput_kb.KeyCode):
        if key.char and len(key.char) == 1:
            return key.char.lower()
        return None
    if isinstance(key, pynput_kb.Key):
        name = key.name or ""
        mapping = {
            "space": "space",
            "enter": "enter",
            "esc": "esc",
            "tab": "tab",
            "backspace": "backspace",
            "up": "up",
            "down": "down",
            "left": "left",
            "right": "right",
        }
        return mapping.get(name.lower())
    return None


class WaypointRecorder:
    """Records normalized mouse clicks, drags, scrolls, and keystrokes inside the game window."""

    def __init__(
        self,
        win: WindowInfo,
        on_step: Optional[Callable[[Dict[str, Any], int], None]] = None,
    ) -> None:
        self.win = win
        self.on_step = on_step
        self.steps: List[Dict[str, Any]] = []
        self._recording = False
        self._last_ts = 0.0
        self._mouse_down_pos: Optional[Tuple[int, int, float]] = None
        self._mouse_listener: Optional[pynput_mouse.Listener] = None
        self._kb_listener: Optional[pynput_kb.Listener] = None
        self._lock = threading.Lock()

    @property
    def is_recording(self) -> bool:
        return self._recording

    def _inside_game(self, x: int, y: int) -> bool:
        return (
            self.win.left <= x <= self.win.left + self.win.width
            and self.win.top <= y <= self.win.top + self.win.height
        )

    def _compute_delay_ms(self, now: float) -> int:
        if not self.steps or self._last_ts <= 0:
            return 250
        raw = int(round((now - self._last_ts) * 1000))
        return max(120, min(1400, raw))

    def _append(self, step: Dict[str, Any], now: float) -> None:
        with self._lock:
            if not self._recording:
                return
            self.steps.append(step)
            self._last_ts = now
            count = len(self.steps)
        if self.on_step:
            try:
                self.on_step(step, count)
            except Exception:
                pass

    def start(self) -> None:
        if self._recording:
            return
        self.steps.clear()
        self._recording = True
        self._last_ts = time.monotonic()
        self._mouse_down_pos = None

        self._mouse_listener = pynput_mouse.Listener(
            on_click=self._on_click,
            on_scroll=self._on_scroll,
        )
        self._kb_listener = pynput_kb.Listener(on_press=self._on_key_press)
        self._mouse_listener.start()
        self._kb_listener.start()

    def stop(self) -> List[Dict[str, Any]]:
        self._recording = False
        if self._mouse_listener:
            try:
                self._mouse_listener.stop()
            except Exception:
                pass
            self._mouse_listener = None
        if self._kb_listener:
            try:
                self._kb_listener.stop()
            except Exception:
                pass
            self._kb_listener = None
        return list(self.steps)

    def _on_click(self, x: int, y: int, button: Any, pressed: bool) -> None:
        if not self._recording:
            return
        if button not in (pynput_mouse.Button.left, pynput_mouse.Button.right):
            return
        btn_name = "left" if button == pynput_mouse.Button.left else "right"
        now = time.monotonic()

        if pressed:
            if self._inside_game(x, y):
                self._mouse_down_pos = (x, y, now)
            else:
                self._mouse_down_pos = None
            return

        # Released
        if self._mouse_down_pos is None:
            return
        x1, y1, t_down = self._mouse_down_pos
        self._mouse_down_pos = None
        if not self._inside_game(x, y):
            return

        dist = math.hypot(x - x1, y - y1)
        delay = self._compute_delay_ms(t_down)
        rx1, ry1 = self.win.screen_to_rel(x1, y1)
        rx2, ry2 = self.win.screen_to_rel(x, y)

        if dist >= 18:
            dur = max(120, min(900, int(round((now - t_down) * 1000))))
            self._append(
                {
                    "action": "drag",
                    "button": btn_name,
                    "rx": round(rx1, 5),
                    "ry": round(ry1, 5),
                    "rx2": round(rx2, 5),
                    "ry2": round(ry2, 5),
                    "duration_ms": dur,
                    "delay_ms": delay,
                },
                now,
            )
        else:
            self._append(
                {
                    "action": "click",
                    "button": btn_name,
                    "rx": round(rx2, 5),
                    "ry": round(ry2, 5),
                    "delay_ms": delay,
                },
                now,
            )

    def _on_scroll(self, x: int, y: int, dx: int, dy: int) -> None:
        if not self._recording or dy == 0 or not self._inside_game(x, y):
            return
        now = time.monotonic()
        rx, ry = self.win.screen_to_rel(x, y)
        # Merge rapid consecutive scroll ticks into one step
        with self._lock:
            if (
                self.steps
                and self.steps[-1]["action"] == "scroll"
                and (now - self._last_ts) < 0.25
            ):
                self.steps[-1]["delta"] += int(dy)
                self._last_ts = now
                return
        self._append(
            {
                "action": "scroll",
                "rx": round(rx, 5),
                "ry": round(ry, 5),
                "delta": int(dy),
                "delay_ms": self._compute_delay_ms(now),
            },
            now,
        )

    def _on_key_press(self, key: Any) -> None:
        if not self._recording:
            return
        name = _pynput_key_to_name(key)
        if not name:
            return
        # Ignore function hotkeys (F8/F9/F10/F12) so stopping/toggling isn't recorded
        if name.startswith("f") and len(name) > 1 and name[1:].isdigit():
            return
        now = time.monotonic()
        self._append(
            {
                "action": "key",
                "key": name,
                "delay_ms": self._compute_delay_ms(now),
            },
            now,
        )


class TeleporterEngine:
    """Executes saved map-point or recorded macro teleports reliably."""

    def __init__(
        self,
        cfg: ConfigManager,
        waypoints: WaypointManager,
        vision: VisionDetector,
        capturer: ScreenCapturer,
        on_log: Optional[LogCallback] = None,
        on_status: Optional[StatusCallback] = None,
    ) -> None:
        self.cfg = cfg
        self.waypoints = waypoints
        self.vision = vision
        self.capturer = capturer
        self.on_log = on_log
        self.on_status = on_status

        self._busy_lock = threading.Lock()
        self._cancel_event = threading.Event()
        self.is_running = False

    def _log(self, msg: str) -> None:
        if self.on_log:
            try:
                self.on_log(msg)
            except Exception:
                pass

    def _status(self, msg: str) -> None:
        if self.on_status:
            try:
                self.on_status(msg)
            except Exception:
                pass

    def cancel(self) -> None:
        self._cancel_event.set()

    def _sleep_cancelable(self, ms: int) -> bool:
        """Sleep for `ms` milliseconds; return False if cancelled."""
        end = time.monotonic() + max(0, ms) / 1000.0
        while time.monotonic() < end:
            if self._cancel_event.is_set():
                return False
            time.sleep(0.02)
        return not self._cancel_event.is_set()

    def _get_game_win(self) -> Optional[WindowInfo]:
        return find_game_window(
            self.cfg.get("target_process_names", default=[]),
            self.cfg.get("target_window_keywords", default=[]),
        )

    def teleport_async(self, wp_id: str) -> bool:
        wp = self.waypoints.get_by_id(wp_id)
        if wp is None:
            self._log("⚠ 找不到该传送点配置")
            return False
        if self.is_running:
            self._log("⚠ 正在执行传送任务，请稍候或按 F12 中断")
            return False
        t = threading.Thread(
            target=self.execute_waypoint, args=(wp,), name="Teleporter", daemon=True
        )
        t.start()
        return True

    def execute_waypoint(self, wp: Waypoint) -> bool:
        if not self._busy_lock.acquire(blocking=False):
            return False
        self.is_running = True
        self._cancel_event.clear()
        try:
            win = self._get_game_win()
            if not win:
                self._log(f"⚠ 传送【{wp.name}】失败：未检测到《白银之城》窗口")
                self._status("未检测到游戏窗口")
                return False

            self._log(f"🗺 开始传送至【{wp.name}】...")
            self._status(f"正在传送：{wp.name}")
            focus_window(win.hwnd)
            if not self._sleep_cancelable(160):
                self._log("⏹ 传送已中断")
                return False

            if wp.mode == "macro":
                ok = self._run_macro_steps(win, wp.steps)
            else:
                ok = self._run_map_point(win, wp)

            if ok:
                self._log(f"✅ 已完成【{wp.name}】传送操作")
                self._status(f"传送完成：{wp.name}")
            else:
                self._log(f"⏹ 【{wp.name}】传送未完成或被取消")
                self._status("传送已中断")
            return ok
        except Exception as exc:
            self._log(f"⚠ 传送异常: {exc}")
            self._status("传送出错")
            return False
        finally:
            self.is_running = False
            self._busy_lock.release()

    def _run_map_point(self, win: WindowInfo, wp: Waypoint) -> bool:
        tcfg = self.cfg.get("teleport", default={})
        jitter = bool(self.cfg.get("story_skip", "human_jitter", default=True))
        thresh = float(self.cfg.get("story_skip", "template_threshold", default=0.78))

        # 1. Open Map
        map_key = tcfg.get("map_key", "m")
        send_key(map_key, hold_ms=42, jitter=jitter)
        if not self._sleep_cancelable(int(tcfg.get("map_open_delay_ms", 750))):
            return False

        # 2. Optional pan/zoom/tab sub-steps
        if wp.pan_steps:
            if not self._run_macro_steps(win, wp.pan_steps):
                return False

        # 3. Locate landmark via template (if available) or direct relative map coordinates
        target_xy: Optional[Tuple[int, int]] = None
        if wp.template_name and self.vision.templates.has_template(wp.template_name):
            frame = self.capturer.grab_window(win)
            if frame is not None:
                det = self.vision.find_target(
                    frame,
                    roi=[0.0, 0.0, 1.0, 1.0],
                    template_name=wp.template_name,
                    keywords=None,
                    use_template=True,
                    use_ocr=False,
                    threshold=max(0.70, thresh - 0.04),
                )
                if det.found:
                    target_xy = (win.left + det.cx, win.top + det.cy)
                    self._log(
                        f"🎯 视觉识别到地标【{wp.name}】(置信度 {det.confidence:.2f})"
                    )

        if target_xy is None:
            target_xy = win.rel_to_screen(wp.map_rx, wp.map_ry)
            self._log(f"📍 使用预设地图坐标 ({wp.map_rx:.3f}, {wp.map_ry:.3f})")

        click_screen(target_xy[0], target_xy[1], hold_ms=42, jitter=jitter, restore_cursor=False)
        if not self._sleep_cancelable(int(tcfg.get("point_click_delay_ms", 420))):
            return False

        # 4. Find & click "传送 / Teleport" button
        frame = self.capturer.grab_window(win)
        det_tp = DetectionResult(False)
        if frame is not None:
            det_tp = self.vision.find_target(
                frame,
                roi=tcfg.get("roi_teleport_btn", [0.55, 0.65, 1.0, 1.0]),
                template_name="teleport_btn",
                keywords=tcfg.get("teleport_keywords", ["传送", "Teleport"]),
                use_template=bool(tcfg.get("use_template_teleport_btn", True)),
                use_ocr=bool(tcfg.get("use_ocr_teleport_btn", True)),
                threshold=thresh,
            )

        if det_tp.found:
            tx, ty = win.left + det_tp.cx, win.top + det_tp.cy
            self._log(f"🚀 点击传送按钮 ({det_tp.source}:{det_tp.label})")
        else:
            rx, ry = tcfg.get("teleport_btn_pos", [0.875, 0.905])
            tx, ty = win.rel_to_screen(rx, ry)
            self._log(f"🚀 点击预设传送按钮坐标 ({rx:.3f}, {ry:.3f})")

        click_screen(tx, ty, hold_ms=45, jitter=jitter, restore_cursor=False)
        if not self._sleep_cancelable(int(tcfg.get("after_teleport_delay_ms", 350))):
            return False

        # 5. Optional confirm popup (e.g. cross-region confirmation)
        frame2 = self.capturer.grab_window(win)
        if frame2 is not None:
            scfg = self.cfg.get("story_skip", default={})
            cdet = self.vision.find_target(
                frame2,
                roi=scfg.get("roi_confirm", [0.28, 0.35, 0.74, 0.76]),
                template_name="confirm_btn",
                keywords=scfg.get("confirm_keywords", ["确认", "确定", "Confirm"]),
                use_template=True,
                use_ocr=True,
                threshold=thresh,
            )
            if cdet.found:
                click_screen(
                    win.left + cdet.cx,
                    win.top + cdet.cy,
                    hold_ms=40,
                    jitter=jitter,
                    restore_cursor=False,
                )
                self._log(f"✅ 已确认传送弹窗 ({cdet.source}:{cdet.label})")
        return True

    def _run_macro_steps(self, win: WindowInfo, steps: List[Dict[str, Any]]) -> bool:
        jitter = bool(self.cfg.get("story_skip", "human_jitter", default=True))
        for idx, step in enumerate(steps):
            if self._cancel_event.is_set():
                return False
            delay_ms = int(step.get("delay_ms", 200))
            if idx > 0 and delay_ms > 0:
                if not self._sleep_cancelable(delay_ms):
                    return False

            act = step.get("action", "")
            if act == "key":
                send_key(str(step.get("key", "")), hold_ms=40, jitter=jitter)
            elif act == "click":
                sx, sy = win.rel_to_screen(float(step.get("rx", 0.5)), float(step.get("ry", 0.5)))
                click_screen(
                    sx,
                    sy,
                    button=str(step.get("button", "left")),
                    hold_ms=42,
                    jitter=jitter,
                    restore_cursor=False,
                )
            elif act == "drag":
                x1, y1 = win.rel_to_screen(float(step.get("rx", 0.5)), float(step.get("ry", 0.5)))
                x2, y2 = win.rel_to_screen(float(step.get("rx2", 0.5)), float(step.get("ry2", 0.5)))
                drag_screen(
                    x1,
                    y1,
                    x2,
                    y2,
                    duration_ms=int(step.get("duration_ms", 260)),
                    button=str(step.get("button", "left")),
                )
            elif act == "scroll":
                sx, sy = win.rel_to_screen(float(step.get("rx", 0.5)), float(step.get("ry", 0.5)))
                scroll_wheel(int(step.get("delta", 0)), sx, sy)
            elif act == "wait":
                if not self._sleep_cancelable(int(step.get("duration_ms", 500))):
                    return False
        return not self._cancel_event.is_set()

    def create_macro_waypoint(
        self,
        name: str,
        steps: List[Dict[str, Any]],
        category: str = "录制传送点",
        hotkey: str = "",
        notes: str = "",
    ) -> Waypoint:
        wp = Waypoint(
            id=uuid.uuid4().hex[:8],
            name=name.strip() or "未命名传送点",
            category=category.strip() or "录制传送点",
            mode="macro",
            hotkey=hotkey.strip().lower(),
            steps=steps,
            notes=notes.strip(),
        )
        self.waypoints.add(wp)
        return wp

    def create_map_point_waypoint(
        self,
        name: str,
        map_rx: float,
        map_ry: float,
        template_name: str = "",
        category: str = "视觉地标",
        hotkey: str = "",
        notes: str = "",
    ) -> Waypoint:
        wp = Waypoint(
            id=uuid.uuid4().hex[:8],
            name=name.strip() or "未命名地标",
            category=category.strip() or "视觉地标",
            mode="map_point",
            hotkey=hotkey.strip().lower(),
            map_rx=round(map_rx, 5),
            map_ry=round(map_ry, 5),
            template_name=template_name,
            notes=notes.strip(),
        )
        self.waypoints.add(wp)
        return wp
