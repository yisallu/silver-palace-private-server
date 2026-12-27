"""Interactive frozen-frame screen snipper for calibrating UI templates & coordinates."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional, Tuple

import cv2
import numpy as np
from PIL import Image, ImageTk
import tkinter as tk

from win32_helper import ScreenCapturer, WindowInfo


@dataclass
class SnipResult:
    crop_bgr: np.ndarray
    cx_rel: float
    cy_rel: float
    roi_norm: Tuple[float, float, float, float]
    crop_w: int
    crop_h: int


def open_snipper(
    parent: tk.Misc,
    capturer: ScreenCapturer,
    win: Optional[WindowInfo],
    prompt_text: str,
    on_complete: Callable[[Optional[SnipResult]], None],
) -> None:
    """Freeze current game window (or virtual screen) and let user drag-select a button."""
    if win is not None:
        frame = capturer.grab_window(win)
        ox, oy = win.left, win.top
    else:
        frame, ox, oy = capturer.grab_full_virtual_screen()

    if frame is None or frame.size == 0:
        on_complete(None)
        return

    fh, fw = frame.shape[:2]

    # Dimmed background + bright original for visual clarity
    rgb_orig = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    rgb_dim = (rgb_orig.astype(np.float32) * 0.48).astype(np.uint8)
    pil_dim = Image.fromarray(rgb_dim)
    pil_orig = Image.fromarray(rgb_orig)

    top = tk.Toplevel(parent)
    top.overrideredirect(True)
    top.attributes("-topmost", True)
    top.geometry(f"{fw}x{fh}+{ox}+{oy}")
    top.configure(cursor="crosshair", bg="black")
    top.focus_force()

    canvas = tk.Canvas(top, width=fw, height=fh, highlightthickness=0, bd=0, bg="black")
    canvas.pack(fill="both", expand=True)

    tk_dim = ImageTk.PhotoImage(pil_dim)
    canvas.create_image(0, 0, anchor="nw", image=tk_dim)
    canvas._tk_dim = tk_dim  # keep reference

    # Top instruction banner
    banner_w = min(fw - 40, 680)
    bx1 = (fw - banner_w) // 2
    canvas.create_rectangle(
        bx1, 16, bx1 + banner_w, 56, fill="#0f172a", outline="#38bdf8", width=2
    )
    canvas.create_text(
        fw // 2,
        36,
        text=f"🎯 {prompt_text}   |   按住左键框选目标区域，松手确认   |   右键或 ESC 取消",
        fill="#f8fafc",
        font=("Microsoft YaHei UI", 10, "bold"),
    )

    state = {
        "dragging": False,
        "x0": 0,
        "y0": 0,
        "x1": 0,
        "y1": 0,
        "rect_id": None,
        "bright_id": None,
        "bright_img": None,
        "label_id": None,
        "hline": canvas.create_line(0, -1, fw, -1, fill="#38bdf8", dash=(4, 4)),
        "vline": canvas.create_line(-1, 0, -1, fh, fill="#38bdf8", dash=(4, 4)),
    }

    def close_with(result: Optional[SnipResult]) -> None:
        try:
            top.grab_release()
        except Exception:
            pass
        try:
            top.destroy()
        except Exception:
            pass
        on_complete(result)

    def on_motion(event: tk.Event) -> None:
        x, y = max(0, min(fw - 1, event.x)), max(0, min(fh - 1, event.y))
        canvas.coords(state["hline"], 0, y, fw, y)
        canvas.coords(state["vline"], x, 0, x, fh)

    def on_down(event: tk.Event) -> None:
        state["dragging"] = True
        state["x0"] = max(0, min(fw - 1, event.x))
        state["y0"] = max(0, min(fh - 1, event.y))
        state["x1"] = state["x0"]
        state["y1"] = state["y0"]

    def on_drag(event: tk.Event) -> None:
        if not state["dragging"]:
            return
        x = max(0, min(fw - 1, event.x))
        y = max(0, min(fh - 1, event.y))
        state["x1"], state["y1"] = x, y
        on_motion(event)

        x1, x2 = sorted((state["x0"], x))
        y1, y2 = sorted((state["y0"], y))
        w, h = x2 - x1, y2 - y1

        if state["bright_id"] is not None:
            canvas.delete(state["bright_id"])
            state["bright_id"] = None
        if state["rect_id"] is not None:
            canvas.delete(state["rect_id"])
            state["rect_id"] = None
        if state["label_id"] is not None:
            canvas.delete(state["label_id"])
            state["label_id"] = None

        if w >= 6 and h >= 6:
            sub = pil_orig.crop((x1, y1, x2, y2))
            tk_sub = ImageTk.PhotoImage(sub)
            state["bright_img"] = tk_sub
            state["bright_id"] = canvas.create_image(x1, y1, anchor="nw", image=tk_sub)
            state["rect_id"] = canvas.create_rectangle(
                x1, y1, x2, y2, outline="#38bdf8", width=2
            )
            rx = ((x1 + x2) / 2.0) / max(1, fw)
            ry = ((y1 + y2) / 2.0) / max(1, fh)
            ty = max(72, y1 - 14)
            state["label_id"] = canvas.create_text(
                x1 + 4,
                ty,
                anchor="sw",
                text=f"{w}x{h} px  中心({rx:.3f}, {ry:.3f})",
                fill="#7dd3fc",
                font=("Consolas", 10, "bold"),
            )

    def on_up(event: tk.Event) -> None:
        if not state["dragging"]:
            return
        state["dragging"] = False
        x = max(0, min(fw - 1, event.x))
        y = max(0, min(fh - 1, event.y))
        x1, x2 = sorted((state["x0"], x))
        y1, y2 = sorted((state["y0"], y))
        w, h = x2 - x1, y2 - y1
        if w < 10 or h < 10:
            close_with(None)
            return

        crop = frame[y1:y2, x1:x2].copy()
        cx_rel = ((x1 + x2) / 2.0) / max(1, fw)
        cy_rel = ((y1 + y2) / 2.0) / max(1, fh)

        # Build a generous normalized search ROI around the snipped button
        pad_x = max(0.08, (w / max(1, fw)) * 1.4)
        pad_y = max(0.06, (h / max(1, fh)) * 1.6)
        roi = (
            round(max(0.0, (x1 / fw) - pad_x), 4),
            round(max(0.0, (y1 / fh) - pad_y), 4),
            round(min(1.0, (x2 / fw) + pad_x), 4),
            round(min(1.0, (y2 / fh) + pad_y), 4),
        )
        close_with(
            SnipResult(
                crop_bgr=crop,
                cx_rel=round(cx_rel, 5),
                cy_rel=round(cy_rel, 5),
                roi_norm=roi,
                crop_w=w,
                crop_h=h,
            )
        )

    canvas.bind("<Motion>", on_motion)
    canvas.bind("<ButtonPress-1>", on_down)
    canvas.bind("<B1-Motion>", on_drag)
    canvas.bind("<ButtonRelease-1>", on_up)
    canvas.bind("<Button-3>", lambda _e: close_with(None))
    top.bind("<Escape>", lambda _e: close_with(None))
    top.grab_set()
