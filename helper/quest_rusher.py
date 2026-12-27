"""Quest-target auto-locator, nearest-anchor teleporter, and quest-rush workflow for Silver Palace."""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple

import cv2
import numpy as np

from config import ConfigManager
from story_skipper import StorySkipper
from vision import DetectionResult, VisionDetector
from win32_helper import (
    ScreenCapturer,
    WindowInfo,
    click_screen,
    click_screen_with_alt,
    find_game_window,
    focus_window,
    scroll_wheel,
    send_key,
)

LogCallback = Callable[[str], None]
StatusCallback = Callable[[str], None]


@dataclass
class QuestMapAnalysis:
    frame_bgr: np.ndarray
    quest_pos: Tuple[int, int]
    quest_source: str
    anchors: List[DetectionResult]
    nearest_anchor: Optional[DetectionResult]
    nearest_dist_px: float
    annotated_bgr: np.ndarray


class QuestRusher:
    """One-click Quest Rush: Locate active quest -> Teleport to nearest anchor -> Auto-skip story."""

    def __init__(
        self,
        cfg: ConfigManager,
        vision: VisionDetector,
        capturer: ScreenCapturer,
        skipper: StorySkipper,
        on_log: Optional[LogCallback] = None,
        on_status: Optional[StatusCallback] = None,
    ) -> None:
        self.cfg = cfg
        self.vision = vision
        self.capturer = capturer
        self.skipper = skipper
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

    def analyze_map_frame(
        self,
        frame_bgr: np.ndarray,
        assume_center_if_missing: bool = True,
    ) -> QuestMapAnalysis:
        """Analyze an open map screenshot: find quest marker, find all anchors, pick nearest anchor."""
        qcfg = self.cfg.get("quest_rush", default={})
        fh, fw = frame_bgr.shape[:2]
        safe_roi = qcfg.get("map_safe_margin", [0.10, 0.10, 0.90, 0.88])
        q_thresh = float(qcfg.get("quest_marker_threshold", 0.74))
        a_thresh = float(qcfg.get("anchor_threshold", 0.74))
        use_color = bool(qcfg.get("use_color_quest_fallback", True))

        q_det = self.vision.find_quest_marker_on_map(
            frame_bgr,
            roi=safe_roi,
            threshold=q_thresh,
            use_color_fallback=use_color,
        )
        if q_det.found:
            q_pos = (q_det.cx, q_det.cy)
            q_src = f"{q_det.source}:{q_det.label}({q_det.confidence:.2f})"
        elif assume_center_if_missing:
            q_pos = (fw // 2, fh // 2)
            q_src = "地图中心(定位默认居中)"
        else:
            q_pos = (fw // 2, fh // 2)
            q_src = "未识别任务标(暂用中心)"

        anchors = self.vision.find_all_anchors(
            frame_bgr,
            roi=safe_roi,
            template_names=("anchor_icon", "anchor_icon_2"),
            threshold=a_thresh,
        )

        nearest: Optional[DetectionResult] = None
        nearest_dist = float("inf")
        for a in anchors:
            dist = math.hypot(a.cx - q_pos[0], a.cy - q_pos[1])
            if dist < nearest_dist:
                nearest_dist = dist
                nearest = a

        # Render visual annotation overlay for preview/debugging
        vis = frame_bgr.copy()
        # Draw safe margin
        sx1, sy1 = int(safe_roi[0] * fw), int(safe_roi[1] * fh)
        sx2, sy2 = int(safe_roi[2] * fw), int(safe_roi[3] * fh)
        cv2.rectangle(vis, (sx1, sy1), (sx2, sy2), (90, 90, 90), 1)

        # Draw all detected anchors (blue)
        for a in anchors:
            cv2.circle(vis, (a.cx, a.cy), 16, (255, 180, 60), 2)
            cv2.putText(
                vis,
                f"{a.confidence:.2f}",
                (a.cx + 14, a.cy - 6),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.45,
                (255, 210, 100),
                1,
                cv2.LINE_AA,
            )

        # Draw quest target (bright green/gold crosshair)
        cv2.circle(vis, q_pos, 20, (50, 235, 110), 3)
        cv2.drawMarker(vis, q_pos, (50, 235, 110), cv2.MARKER_CROSS, 28, 2)

        # Highlight nearest anchor + link line (cyan/yellow)
        if nearest is not None:
            cv2.line(vis, q_pos, (nearest.cx, nearest.cy), (255, 255, 0), 2, cv2.LINE_AA)
            cv2.circle(vis, (nearest.cx, nearest.cy), 22, (0, 220, 255), 3)

        return QuestMapAnalysis(
            frame_bgr=frame_bgr,
            quest_pos=q_pos,
            quest_source=q_src,
            anchors=anchors,
            nearest_anchor=nearest,
            nearest_dist_px=nearest_dist if nearest else -1.0,
            annotated_bgr=vis,
        )

    def preview_current_map(self) -> Optional[QuestMapAnalysis]:
        """Capture current game map frame and run analysis without clicking anything."""
        win = self._get_game_win()
        if not win:
            self._log("⚠ 预览失败：未检测到《白银之城》游戏窗口")
            return None
        frame = self.capturer.grab_window(win)
        if frame is None:
            self._log("⚠ 预览失败：截屏返回空画面")
            return None
        return self.analyze_map_frame(frame, assume_center_if_missing=True)

    def rush_async(self, auto_skip_override: Optional[bool] = None) -> bool:
        if self.is_running:
            self._log("⚠ 正在执行任务传送流程，请稍候或按 F12 中断")
            return False
        t = threading.Thread(
            target=self.execute_quest_rush,
            args=(auto_skip_override,),
            name="QuestRusher",
            daemon=True,
        )
        t.start()
        return True

    def execute_quest_rush(self, auto_skip_override: Optional[bool] = None) -> bool:
        """Full one-click quest teleport workflow."""
        if not self._busy_lock.acquire(blocking=False):
            return False
        self.is_running = True
        self._cancel_event.clear()

        # Pause continuous story skipper while manipulating map so Space/F don't close the map
        was_skipping = self.skipper.is_enabled
        if was_skipping:
            self.skipper.set_enabled(False)

        try:
            win = self._get_game_win()
            if not win:
                self._log("⚠ 任务传送失败：未检测到《白银之城》游戏窗口")
                self._status("未检测到游戏窗口")
                return False

            qcfg = self.cfg.get("quest_rush", default={})
            tcfg = self.cfg.get("teleport", default={})
            scfg = self.cfg.get("story_skip", default={})
            jitter = bool(scfg.get("human_jitter", True))
            thresh = float(scfg.get("template_threshold", 0.78))

            self._log("🎯 开始执行：一键定位当前任务并传送最近锚点...")
            self._status("定位当前任务...")
            focus_window(win.hwnd)
            if not self._sleep_cancelable(160):
                return False

            # --- Phase 1: Open Map centered on Active Quest ---
            locate_mode = qcfg.get("locate_mode", "quest_menu")
            centered_by_game = False

            if locate_mode == "quest_menu":
                q_key = qcfg.get("quest_key", "j")
                self._log(f"📋 按 [{q_key.upper()}] 打开任务面板...")
                send_key(q_key, hold_ms=42, jitter=jitter)
                if not self._sleep_cancelable(int(qcfg.get("quest_open_delay_ms", 720))):
                    return False

                frame_q = self.capturer.grab_window(win)
                det_loc = DetectionResult(False)
                if frame_q is not None:
                    det_loc = self.vision.find_target(
                        frame_q,
                        roi=qcfg.get("roi_quest_locate", [0.45, 0.68, 1.0, 1.0]),
                        template_name="quest_locate_btn",
                        keywords=qcfg.get(
                            "quest_locate_keywords",
                            ["前往", "定位", "追踪", "查看地图", "Navigate", "Track", "Locate"],
                        ),
                        use_template=True,
                        use_ocr=True,
                        threshold=thresh,
                    )
                if det_loc.found:
                    lx, ly = win.left + det_loc.cx, win.top + det_loc.cy
                    self._log(f"🧭 点击任务定位按钮 ({det_loc.source}:{det_loc.label})")
                    click_screen(lx, ly, hold_ms=42, jitter=jitter, restore_cursor=False)
                    centered_by_game = True
                else:
                    # Fallback: click preset quest locate button or fall back to direct map
                    rx, ry = qcfg.get("quest_locate_btn_pos", [0.86, 0.88])
                    lx, ly = win.rel_to_screen(rx, ry)
                    self._log(f"🧭 未识别到定位文字，尝试点击预设任务定位按钮 ({rx:.3f}, {ry:.3f})")
                    click_screen(lx, ly, hold_ms=42, jitter=jitter, restore_cursor=False)
                    centered_by_game = True

                if not self._sleep_cancelable(int(qcfg.get("after_locate_delay_ms", 850))):
                    return False

            elif locate_mode == "hud_tracker":
                rx, ry = qcfg.get("hud_tracker_pos", [0.095, 0.305])
                hx, hy = win.rel_to_screen(rx, ry)
                self._log(f"📌 点击主界面任务追踪栏 ({rx:.3f}, {ry:.3f}) 跳转地图...")
                if qcfg.get("use_alt_for_hud_click", True):
                    click_screen_with_alt(hx, hy, hold_ms=45, jitter=jitter)
                else:
                    click_screen(hx, hy, hold_ms=45, jitter=jitter, restore_cursor=False)
                centered_by_game = True
                if not self._sleep_cancelable(int(qcfg.get("after_locate_delay_ms", 850))):
                    return False

            else:
                # map_direct: Press M directly
                map_key = tcfg.get("map_key", "m")
                self._log(f"🗺 按 [{map_key.upper()}] 打开大地图查找任务目标...")
                send_key(map_key, hold_ms=42, jitter=jitter)
                if not self._sleep_cancelable(int(tcfg.get("map_open_delay_ms", 750))):
                    return False

            # --- Phase 2: Find Quest Marker + Nearest Unlocked Teleport Anchor ---
            self._status("搜寻最近传送锚点...")
            retries = max(0, int(qcfg.get("auto_zoom_out_retries", 2)))
            zoom_ticks = int(qcfg.get("zoom_out_ticks", -4))
            assume_center = centered_by_game and bool(
                qcfg.get("map_center_as_quest_fallback", True)
            )

            analysis: Optional[QuestMapAnalysis] = None
            for attempt in range(retries + 1):
                if self._cancel_event.is_set():
                    return False
                frame_m = self.capturer.grab_window(win)
                if frame_m is None:
                    self._log("⚠ 获取地图画面失败")
                    return False
                analysis = self.analyze_map_frame(
                    frame_m, assume_center_if_missing=assume_center
                )
                self._log(
                    f"🔎 第{attempt + 1}次扫描: 任务位置={analysis.quest_source}, 识别到 {len(analysis.anchors)} 个锚点"
                )
                if analysis.nearest_anchor is not None:
                    break

                if attempt < retries:
                    cx_map, cy_map = win.rel_to_screen(0.5, 0.5)
                    self._log(f"🔍 当前视野未发现锚点，自动缩小地图 ({zoom_ticks}) 后重试...")
                    scroll_wheel(zoom_ticks, cx_map, cy_map)
                    if not self._sleep_cancelable(420):
                        return False

            if analysis is None or analysis.nearest_anchor is None:
                has_a = (
                    self.vision.templates.has_template("anchor_icon")
                    or self.vision.templates.has_template("anchor_icon_2")
                )
                if not has_a:
                    self._log(
                        "⚠ 尚未标定「传送锚点图标」！请先打开大地图，在【标定】页框选一个已解锁传送锚点图标。"
                    )
                    self._status("请先标定锚点图标")
                else:
                    self._log(
                        "⚠ 地图上未能匹配到已解锁的传送锚点（请检查地图是否已打开，或调低锚点阈值/重新框选图标）。"
                    )
                    self._status("未找到附近锚点")
                return False

            best = analysis.nearest_anchor
            ax, ay = win.left + best.cx, win.top + best.cy
            self._log(
                f"📍 锁定离任务最近锚点 ({best.label}, 距任务 {analysis.nearest_dist_px:.0f}px, 置信度 {best.confidence:.2f})"
            )
            click_screen(ax, ay, hold_ms=42, jitter=jitter, restore_cursor=False)
            if not self._sleep_cancelable(int(tcfg.get("point_click_delay_ms", 420))):
                return False

            # --- Phase 3: Click "传送 / Teleport" button (handle overlapped multi-pin list if needed) ---
            self._status("点击传送按钮...")
            tp_clicked = self._try_click_teleport_btn(win, tcfg, thresh, jitter)

            if not tp_clicked:
                # Sometimes clicking an anchor overlapped by a quest pin opens a small stacked choice list near the pin or right side.
                # Try OCR for "锚点" / "传送点" / "Waypoint" / "Beacon" in the right/center area, click it, then click Teleport!
                frame_ov = self.capturer.grab_window(win)
                if frame_ov is not None and self.vision.ocr.is_available:
                    ov_det = self.vision.find_target(
                        frame_ov,
                        roi=[0.20, 0.20, 0.90, 0.85],
                        template_name=None,
                        keywords=["锚点", "传送点", "认知锚点", "事务所", "Waypoint", "Beacon", "Anchor"],
                        use_template=False,
                        use_ocr=True,
                        threshold=thresh,
                    )
                    if ov_det.found:
                        self._log(f"📑 检测到重叠选择列表，点击【{ov_det.label}】...")
                        click_screen(
                            win.left + ov_det.cx,
                            win.top + ov_det.cy,
                            hold_ms=40,
                            jitter=jitter,
                            restore_cursor=False,
                        )
                        if not self._sleep_cancelable(380):
                            return False
                        tp_clicked = self._try_click_teleport_btn(win, tcfg, thresh, jitter)

            if not tp_clicked:
                rx, ry = tcfg.get("teleport_btn_pos", [0.875, 0.905])
                tx, ty = win.rel_to_screen(rx, ry)
                self._log(f"🚀 未识别到传送按钮文字，点击预设传送坐标 ({rx:.3f}, {ry:.3f})")
                click_screen(tx, ty, hold_ms=45, jitter=jitter, restore_cursor=False)

            if not self._sleep_cancelable(int(tcfg.get("after_teleport_delay_ms", 350))):
                return False

            # Optional secondary Confirm popup
            frame_c = self.capturer.grab_window(win)
            if frame_c is not None:
                cdet = self.vision.find_target(
                    frame_c,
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

            # --- Phase 4: Auto-start Story Skipper after Teleport Load ---
            auto_skip = (
                bool(qcfg.get("auto_start_skip_after_tp", True))
                if auto_skip_override is None
                else bool(auto_skip_override)
            )
            if auto_skip:
                wait_ms = max(0, int(qcfg.get("tp_load_wait_ms", 3200)))
                self._log(f"⏳ 等待传送读条 {wait_ms / 1000:.1f}s 后自动开启一键跳过剧情...")
                self._status("等待读条 -> 跳过")
                if not self._sleep_cancelable(wait_ms):
                    return False
                self.skipper.set_enabled(True)
                self._log("⚡ 传送完成，已自动开启【一键跳过剧情】！")
                self._status("跳过剧情运行中")
            else:
                self._log("✅ 已触发最近任务锚点传送！")
                self._status("任务传送完成")
            return True

        except Exception as exc:
            self._log(f"⚠ 任务传送异常: {exc}")
            self._status("任务传送出错")
            return False
        finally:
            self.is_running = False
            self._busy_lock.release()

    def _try_click_teleport_btn(
        self, win: WindowInfo, tcfg: dict, thresh: float, jitter: bool
    ) -> bool:
        frame = self.capturer.grab_window(win)
        if frame is None:
            return False
        det = self.vision.find_target(
            frame,
            roi=tcfg.get("roi_teleport_btn", [0.55, 0.65, 1.0, 1.0]),
            template_name="teleport_btn",
            keywords=tcfg.get("teleport_keywords", ["传送", "快速传送", "前往", "Teleport"]),
            use_template=bool(tcfg.get("use_template_teleport_btn", True)),
            use_ocr=bool(tcfg.get("use_ocr_teleport_btn", True)),
            threshold=thresh,
        )
        if det.found:
            tx, ty = win.left + det.cx, win.top + det.cy
            self._log(f"🚀 点击传送按钮 ({det.source}:{det.label})")
            click_screen(tx, ty, hold_ms=45, jitter=jitter, restore_cursor=False)
            return True
        return False
