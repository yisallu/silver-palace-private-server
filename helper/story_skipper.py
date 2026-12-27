"""One-click smart story & dialogue skipper engine for Silver Palace."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from config import ConfigManager
from vision import DetectionResult, VisionDetector
from win32_helper import (
    ScreenCapturer,
    WindowInfo,
    click_screen,
    find_game_window,
    focus_window,
    is_vk_pressed,
    is_window_focused,
    send_key,
)


@dataclass
class SkipperStats:
    active: bool = False
    holding: bool = False
    mode: str = "smart"
    game_found: bool = False
    game_focused: bool = False
    window_desc: str = "未检测到游戏窗口"
    skip_clicks: int = 0
    confirm_clicks: int = 0
    choice_clicks: int = 0
    advance_count: int = 0
    last_action: str = "待机"


LogCallback = Callable[[str], None]
StatsCallback = Callable[[SkipperStats], None]


class StorySkipper:
    """Background worker that automatically skips cutscenes, confirms popups, picks choices, and advances dialogue."""

    def __init__(
        self,
        cfg: ConfigManager,
        vision: VisionDetector,
        capturer: ScreenCapturer,
        on_log: Optional[LogCallback] = None,
        on_stats: Optional[StatsCallback] = None,
    ) -> None:
        self.cfg = cfg
        self.vision = vision
        self.capturer = capturer
        self.on_log = on_log
        self.on_stats = on_stats

        self._stop_event = threading.Event()
        self._enabled = False
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self.stats = SkipperStats()

        self._last_skip_ts = 0.0
        self._last_confirm_ts = 0.0
        self._last_choice_ts = 0.0
        self._last_advance_ts = 0.0
        self._last_scan_ts = 0.0
        self._last_win_refresh_ts = 0.0
        self._cached_win: Optional[WindowInfo] = None
        self._choice_idx = 0
        self._advance_toggle = 0

    def _log(self, msg: str) -> None:
        if self.on_log:
            try:
                self.on_log(msg)
            except Exception:
                pass

    def _emit_stats(self) -> None:
        if self.on_stats:
            try:
                self.on_stats(SkipperStats(**self.stats.__dict__))
            except Exception:
                pass

    def start_daemon(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="StorySkipper", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._enabled = False
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)

    @property
    def is_enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            if self._enabled == enabled:
                return
            self._enabled = enabled
            self.stats.active = enabled
            if enabled:
                self.stats.last_action = "已开启一键跳过"
                self._log("▶ 已开启一键跳过剧情")
            else:
                self.stats.last_action = "已暂停"
                self._log("⏸ 已暂停跳过剧情")
        self._emit_stats()

    def toggle(self) -> bool:
        self.set_enabled(not self._enabled)
        return self._enabled

    def reset_counters(self) -> None:
        self.stats.skip_clicks = 0
        self.stats.confirm_clicks = 0
        self.stats.choice_clicks = 0
        self.stats.advance_count = 0
        self._emit_stats()

    def get_game_window(self, force: bool = False) -> Optional[WindowInfo]:
        now = time.monotonic()
        if force or (now - self._last_win_refresh_ts > 0.8) or self._cached_win is None:
            self._cached_win = find_game_window(
                self.cfg.get("target_process_names", default=[]),
                self.cfg.get("target_window_keywords", default=[]),
            )
            self._last_win_refresh_ts = now
            if self._cached_win:
                w = self._cached_win
                self.stats.game_found = True
                self.stats.window_desc = f"{w.exe_name} ({w.width}x{w.height})"
            else:
                self.stats.game_found = False
                self.stats.window_desc = "未检测到白银之城窗口"
        return self._cached_win

    def oneshot_skip(self) -> bool:
        """One-shot macro (F9): immediately find & click Skip, then confirm popup."""
        win = self.get_game_window(force=True)
        if not win:
            self._log("⚠ 单次跳过失败：未检测到白银之城游戏窗口")
            return False

        if not is_window_focused(win.hwnd):
            focus_window(win.hwnd)
            time.sleep(0.12)

        scfg = self.cfg.get("story_skip", default={})
        jitter = bool(scfg.get("human_jitter", True))
        restore = bool(scfg.get("restore_cursor", True))
        use_tpl = bool(scfg.get("use_template", True))
        use_ocr = bool(scfg.get("use_ocr", True))
        thresh = float(scfg.get("template_threshold", 0.78))

        frame = self.capturer.grab_window(win)
        det = DetectionResult(False)
        if frame is not None:
            det = self.vision.find_target(
                frame,
                roi=scfg.get("roi_skip", [0.76, 0.0, 1.0, 0.16]),
                template_name="skip_btn",
                keywords=scfg.get("skip_keywords", ["跳过", "Skip"]),
                use_template=use_tpl,
                use_ocr=use_ocr,
                threshold=thresh,
            )

        if det.found:
            sx, sy = win.left + det.cx, win.top + det.cy
            src = f"{det.source}:{det.label}"
        else:
            rx, ry = scfg.get("skip_pos", [0.935, 0.058])
            sx, sy = win.rel_to_screen(rx, ry)
            src = "预设坐标"

        hold_ms = int(scfg.get("hold_skip_ms", 1150)) if (
            scfg.get("hold_skip_button", False) or ("长按" in det.label)
        ) else 45
        click_screen(sx, sy, hold_ms=hold_ms, jitter=jitter, restore_cursor=restore)
        self.stats.skip_clicks += 1
        self.stats.last_action = f"单次点击跳过 ({src})"
        self._log(f"⚡ 单次跳过：点击跳过按钮 ({src}) @ ({sx},{sy})")

        # Wait briefly and handle confirmation popup if present
        time.sleep(0.28)
        frame2 = self.capturer.grab_window(win)
        if frame2 is not None and scfg.get("auto_click_confirm", True):
            cdet = self.vision.find_target(
                frame2,
                roi=scfg.get("roi_confirm", [0.28, 0.35, 0.74, 0.76]),
                template_name="confirm_btn",
                keywords=scfg.get("confirm_keywords", ["确认", "确定", "Confirm"]),
                use_template=use_tpl,
                use_ocr=use_ocr,
                threshold=thresh,
            )
            if cdet.found:
                cx, cy = win.left + cdet.cx, win.top + cdet.cy
                click_screen(cx, cy, hold_ms=40, jitter=jitter, restore_cursor=restore)
                self.stats.confirm_clicks += 1
                self.stats.last_action = f"单次确认跳过 ({cdet.source}:{cdet.label})"
                self._log(f"✅ 自动确认跳过弹窗 ({cdet.source}:{cdet.label})")
        self._emit_stats()
        return True

    def run_diagnostics(self) -> str:
        """Capture game window once and test all vision detectors (for Calibration tab)."""
        win = self.get_game_window(force=True)
        if not win:
            return "未检测到游戏窗口（请先启动《白银之城》后再测试）。"
        frame = self.capturer.grab_window(win)
        if frame is None:
            return "截屏失败：无法读取游戏画面。"

        scfg = self.cfg.get("story_skip", default={})
        tcfg = self.cfg.get("teleport", default={})
        use_tpl = bool(scfg.get("use_template", True))
        use_ocr = bool(scfg.get("use_ocr", True))
        thresh = float(scfg.get("template_threshold", 0.78))

        checks = [
            ("跳过按钮", scfg.get("roi_skip"), "skip_btn", scfg.get("skip_keywords")),
            ("确认弹窗", scfg.get("roi_confirm"), "confirm_btn", scfg.get("confirm_keywords")),
            ("对话选项", scfg.get("roi_choice"), "dialog_choice", None),
            ("传送按钮", tcfg.get("roi_teleport_btn"), "teleport_btn", tcfg.get("teleport_keywords")),
        ]
        lines = [
            f"窗口: {win.exe_name} | 客户区: {win.width}x{win.height} @ ({win.left},{win.top})",
            f"OCR 引擎: {'就绪 (' + self.vision.ocr.language_tag + ')' if self.vision.ocr.is_available else '不可用'}",
            "-" * 48,
        ]
        for title, roi, tpl, kws in checks:
            res = self.vision.find_target(
                frame,
                roi=roi,
                template_name=tpl,
                keywords=kws,
                use_template=use_tpl,
                use_ocr=use_ocr,
                threshold=thresh,
            )
            if res.found:
                lines.append(
                    f"[命中] {title}: 方式={res.source} 标签={res.label} 置信度={res.confidence:.2f} 相对坐标=({res.rx:.3f}, {res.ry:.3f})"
                )
            else:
                has_t = "已标定模板" if self.vision.templates.has_template(tpl) else "未标定模板"
                lines.append(f"[未发现] {title} ({has_t})")
        return "\n".join(lines)

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            scfg = self.cfg.get("story_skip", default={})
            mode = scfg.get("mode", "smart")
            self.stats.mode = mode

            win = self.get_game_window(force=False)
            focused = bool(win and is_window_focused(win.hwnd))
            self.stats.game_focused = focused

            # Determine whether skipping should actively fire right now
            should_run = False
            if mode == "hold":
                hold_key = self.cfg.get("hotkeys", "hold_skip_key", default="x1")
                holding = is_vk_pressed(hold_key)
                if holding != self.stats.holding:
                    self.stats.holding = holding
                    self.stats.active = holding
                    self.stats.last_action = f"按住触发中 ({hold_key})" if holding else "按住触发待机"
                    self._emit_stats()
                should_run = holding
            else:
                self.stats.holding = False
                should_run = self._enabled

            if not should_run:
                time.sleep(0.03)
                continue

            if not win:
                time.sleep(0.25)
                continue

            if scfg.get("only_when_game_focused", True) and not focused:
                time.sleep(0.08)
                continue

            try:
                if mode == "turbo":
                    self._tick_turbo(win, scfg)
                else:
                    # Both "smart" and "hold" use smart vision + fast advance
                    self._tick_smart(win, scfg)
            except Exception as exc:
                self._log(f"⚠ 跳过引擎异常: {exc}")
                time.sleep(0.15)

            time.sleep(0.015)

    def _do_advance(self, win: WindowInfo, scfg: dict, now: float) -> None:
        adv_interval = max(40, int(scfg.get("advance_interval_ms", 110))) / 1000.0
        if now - self._last_advance_ts < adv_interval:
            return
        self._last_advance_ts = now

        jitter = bool(scfg.get("human_jitter", True))
        restore = bool(scfg.get("restore_cursor", True))

        actions = []
        if scfg.get("send_space", True):
            actions.append("space")
        if scfg.get("send_f", True):
            actions.append("f")
        if scfg.get("send_click_advance", False):
            actions.append("click")

        if not actions:
            return

        act = actions[self._advance_toggle % len(actions)]
        self._advance_toggle += 1

        if act == "click":
            rx, ry = scfg.get("advance_click_pos", [0.50, 0.88])
            sx, sy = win.rel_to_screen(rx, ry)
            click_screen(sx, sy, hold_ms=28, jitter=jitter, restore_cursor=restore)
        else:
            send_key(act, hold_ms=28, jitter=jitter)

        self.stats.advance_count += 1
        if self.stats.advance_count % 5 == 1:
            self._emit_stats()

    def _tick_smart(self, win: WindowInfo, scfg: dict) -> None:
        now = time.monotonic()
        scan_interval = max(60, int(scfg.get("scan_interval_ms", 140))) / 1000.0
        jitter = bool(scfg.get("human_jitter", True))
        restore = bool(scfg.get("restore_cursor", True))
        use_tpl = bool(scfg.get("use_template", True))
        use_ocr = bool(scfg.get("use_ocr", True))
        thresh = float(scfg.get("template_threshold", 0.78))

        acted_on_ui = False

        if now - self._last_scan_ts >= scan_interval:
            self._last_scan_ts = now
            frame = self.capturer.grab_window(win)
            if frame is not None:
                # Priority 1: Confirm Popup
                if scfg.get("auto_click_confirm", True) and (now - self._last_confirm_ts >= 0.42):
                    cdet = self.vision.find_target(
                        frame,
                        roi=scfg.get("roi_confirm", [0.28, 0.35, 0.74, 0.76]),
                        template_name="confirm_btn",
                        keywords=scfg.get("confirm_keywords", ["确认", "确定", "Confirm"]),
                        use_template=use_tpl,
                        use_ocr=use_ocr,
                        threshold=thresh,
                    )
                    if cdet.found:
                        cx, cy = win.left + cdet.cx, win.top + cdet.cy
                        click_screen(cx, cy, hold_ms=38, jitter=jitter, restore_cursor=restore)
                        self._last_confirm_ts = time.monotonic()
                        self.stats.confirm_clicks += 1
                        self.stats.last_action = f"确认跳过 ({cdet.source}:{cdet.label})"
                        self._log(f"✅ 自动点击确认 ({cdet.source}:{cdet.label})")
                        self._emit_stats()
                        acted_on_ui = True

                # Priority 2: Skip Button
                if not acted_on_ui and (now - self._last_skip_ts >= 0.52):
                    sdet = self.vision.find_target(
                        frame,
                        roi=scfg.get("roi_skip", [0.76, 0.0, 1.0, 0.16]),
                        template_name="skip_btn",
                        keywords=scfg.get("skip_keywords", ["跳过", "Skip"]),
                        use_template=use_tpl,
                        use_ocr=use_ocr,
                        threshold=thresh,
                    )
                    if sdet.found:
                        sx, sy = win.left + sdet.cx, win.top + sdet.cy
                        hold_ms = int(scfg.get("hold_skip_ms", 1150)) if (
                            scfg.get("hold_skip_button", False) or ("长按" in sdet.label)
                        ) else 42
                        click_screen(sx, sy, hold_ms=hold_ms, jitter=jitter, restore_cursor=restore)
                        self._last_skip_ts = time.monotonic()
                        self.stats.skip_clicks += 1
                        self.stats.last_action = f"点击跳过 ({sdet.source}:{sdet.label})"
                        self._log(f"⚡ 自动点击跳过 ({sdet.source}:{sdet.label})")
                        self._emit_stats()
                        acted_on_ui = True

                # Priority 3: Dialogue Choice icon (template calibrated)
                if (
                    not acted_on_ui
                    and scfg.get("auto_click_dialogue_choice", True)
                    and (now - self._last_choice_ts >= 0.45)
                ):
                    if use_tpl and self.vision.templates.has_template("dialog_choice"):
                        chdet = self.vision.find_target(
                            frame,
                            roi=scfg.get("roi_choice", [0.55, 0.42, 0.96, 0.86]),
                            template_name="dialog_choice",
                            keywords=None,
                            use_template=True,
                            use_ocr=False,
                            threshold=thresh,
                        )
                        if chdet.found:
                            ox, oy = win.left + chdet.cx, win.top + chdet.cy
                            click_screen(ox, oy, hold_ms=36, jitter=jitter, restore_cursor=restore)
                            self._last_choice_ts = time.monotonic()
                            self.stats.choice_clicks += 1
                            self.stats.last_action = "自动选择对话选项"
                            self._log("💬 识别到对话选项并自动点击")
                            self._emit_stats()
                            acted_on_ui = True

        # Fallback: sweep right-side choice positions if explicitly enabled
        if (
            not acted_on_ui
            and scfg.get("dialogue_choice_fallback_clicks", False)
            and (now - self._last_choice_ts >= 0.70)
        ):
            pts = scfg.get("dialogue_choice_points") or []
            if pts:
                rx, ry = pts[self._choice_idx % len(pts)]
                self._choice_idx += 1
                sx, sy = win.rel_to_screen(rx, ry)
                click_screen(sx, sy, hold_ms=30, jitter=jitter, restore_cursor=restore)
                self._last_choice_ts = time.monotonic()
                self.stats.choice_clicks += 1

        # Priority 4: Rapidly advance dialogue text
        if not acted_on_ui:
            self._do_advance(win, scfg, now)

    def _tick_turbo(self, win: WindowInfo, scfg: dict) -> None:
        """Pure fast blind/hotspot skip mode (no OCR/vision overhead)."""
        now = time.monotonic()
        jitter = bool(scfg.get("human_jitter", True))
        restore = bool(scfg.get("restore_cursor", True))

        # Periodically click Skip hotspot
        if now - self._last_skip_ts >= 0.75:
            rx, ry = scfg.get("skip_pos", [0.935, 0.058])
            sx, sy = win.rel_to_screen(rx, ry)
            hold_ms = int(scfg.get("hold_skip_ms", 1150)) if scfg.get("hold_skip_button", False) else 38
            click_screen(sx, sy, hold_ms=hold_ms, jitter=jitter, restore_cursor=restore)
            self._last_skip_ts = time.monotonic()
            self.stats.skip_clicks += 1
            self.stats.last_action = "极速模式：点击跳过热点"
            self._emit_stats()
            return

        # Periodically click Confirm hotspot
        if scfg.get("auto_click_confirm", True) and (now - self._last_confirm_ts >= 0.90):
            rx, ry = scfg.get("confirm_pos", [0.585, 0.615])
            sx, sy = win.rel_to_screen(rx, ry)
            click_screen(sx, sy, hold_ms=35, jitter=jitter, restore_cursor=restore)
            self._last_confirm_ts = time.monotonic()
            self.stats.confirm_clicks += 1
            return

        # Optional dialogue choice sweep
        if scfg.get("dialogue_choice_fallback_clicks", False) and (now - self._last_choice_ts >= 0.65):
            pts = scfg.get("dialogue_choice_points") or []
            if pts:
                rx, ry = pts[self._choice_idx % len(pts)]
                self._choice_idx += 1
                sx, sy = win.rel_to_screen(rx, ry)
                click_screen(sx, sy, hold_ms=30, jitter=jitter, restore_cursor=restore)
                self._last_choice_ts = time.monotonic()
                self.stats.choice_clicks += 1
                return

        self._do_advance(win, scfg, now)
