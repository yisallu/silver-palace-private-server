"""Win32 DPI-aware window tracking, fast mss capture, and hardware-scancode SendInput."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import random
import threading
import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

import mss
import numpy as np
import win32api
import win32con
import win32gui
import win32process

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
shell32 = ctypes.windll.shell32

# Enable Per-Monitor DPI Awareness V2 so window rects & SendInput coordinates stay exact
try:
    DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
    user32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
except Exception:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


# --- SendInput Structures (64-bit safe) ---
ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

MAPVK_VK_TO_VSC = 0

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

EXTENDED_VKS = {
    0x21, 0x22, 0x23, 0x24,  # PgUp, PgDn, End, Home
    0x25, 0x26, 0x27, 0x28,  # Arrow keys
    0x2D, 0x2E,              # Insert, Delete
    0xA3, 0xA5,              # RControl, RAlt
}

VK_MAP = {
    "space": 0x20,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "tab": 0x09,
    "backspace": 0x08,
    "shift": 0x10,
    "ctrl": 0x11,
    "alt": 0x12,
    "capslock": 0x14,
    "caps lock": 0x14,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "delete": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "`": 0xC0,
    "~": 0xC0,
    "-": 0xBD,
    "=": 0xBB,
    "[": 0xDB,
    "]": 0xDD,
    ";": 0xBA,
    "'": 0xDE,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
}
for _i in range(1, 13):
    VK_MAP[f"f{_i}"] = 0x6F + _i
for _c in "abcdefghijklmnopqrstuvwxyz":
    VK_MAP[_c] = ord(_c.upper())
for _d in "0123456789":
    VK_MAP[_d] = ord(_d)


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_u",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("_u", _INPUT_UNION),
    ]


@dataclass
class WindowInfo:
    hwnd: int
    title: str
    class_name: str
    pid: int
    exe_name: str
    left: int
    top: int
    width: int
    height: int

    @property
    def rect(self) -> Tuple[int, int, int, int]:
        return (self.left, self.top, self.width, self.height)

    def rel_to_screen(self, rx: float, ry: float) -> Tuple[int, int]:
        x = int(round(self.left + rx * self.width))
        y = int(round(self.top + ry * self.height))
        return x, y

    def screen_to_rel(self, x: int, y: int) -> Tuple[float, float]:
        rx = (x - self.left) / max(1, self.width)
        ry = (y - self.top) / max(1, self.height)
        return max(0.0, min(1.0, rx)), max(0.0, min(1.0, ry))


def is_admin() -> bool:
    try:
        return bool(shell32.IsUserAnAdmin())
    except Exception:
        return False


def _get_process_name(pid: int) -> str:
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(512)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
        return ""
    finally:
        kernel32.CloseHandle(h)


def get_client_rect_screen(hwnd: int) -> Optional[Tuple[int, int, int, int]]:
    try:
        if not win32gui.IsWindow(hwnd) or win32gui.IsIconic(hwnd):
            return None
        cr = win32gui.GetClientRect(hwnd)
        w = cr[2] - cr[0]
        h = cr[3] - cr[1]
        if w < 100 or h < 100:
            return None
        left, top = win32gui.ClientToScreen(hwnd, (0, 0))
        return (left, top, w, h)
    except Exception:
        return None


def find_game_window(
    process_names: List[str],
    title_keywords: List[str],
) -> Optional[WindowInfo]:
    """Find the Silver Palace client window with client-area screen rect."""
    proc_lower = {p.lower() for p in process_names}
    kw_lower = [k.lower() for k in title_keywords]
    candidates: List[Tuple[int, WindowInfo]] = []

    def enum_cb(hwnd: int, _: int) -> None:
        if not win32gui.IsWindowVisible(hwnd):
            return
        rect = get_client_rect_screen(hwnd)
        if not rect:
            return
        title = win32gui.GetWindowText(hwnd) or ""
        cls = win32gui.GetClassName(hwnd) or ""
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        exe = _get_process_name(pid)
        exe_l = exe.lower()
        title_l = title.lower()

        score = 0
        if exe_l in proc_lower:
            score += 100
        if cls == "UnrealWindow":
            score += 30
        if any(k in title_l for k in kw_lower):
            score += 50
        # Avoid matching the launcher or this helper window
        if "launcher" in exe_l or "helper" in title_l or "助手" in title_l:
            return
        if score >= 50:
            left, top, w, h = rect
            # Prefer larger main viewport windows
            score += min(20, (w * h) // 200000)
            candidates.append(
                (score, WindowInfo(hwnd, title, cls, pid, exe, left, top, w, h))
            )

    try:
        win32gui.EnumWindows(enum_cb, 0)
    except Exception:
        return None

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def is_window_focused(hwnd: int) -> bool:
    try:
        fg = win32gui.GetForegroundWindow()
        return fg == hwnd
    except Exception:
        return False


def focus_window(hwnd: int) -> bool:
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        # Allow SetForegroundWindow reliably even from background
        fg = win32gui.GetForegroundWindow()
        if fg == hwnd:
            return True
        cur_tid = kernel32.GetCurrentThreadId()
        fg_tid, _ = win32process.GetWindowThreadProcessId(fg) if fg else (0, 0)
        if fg_tid and fg_tid != cur_tid:
            user32.AttachThreadInput(cur_tid, fg_tid, True)
        try:
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
        finally:
            if fg_tid and fg_tid != cur_tid:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
        return True
    except Exception:
        return False


def get_cursor_pos() -> Tuple[int, int]:
    return win32api.GetCursorPos()


def _screen_to_abs(x: int, y: int) -> Tuple[int, int]:
    vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = max(1, user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
    vh = max(1, user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
    ax = int(((x - vx) * 65535) / max(1, vw - 1))
    ay = int(((y - vy) * 65535) / max(1, vh - 1))
    return max(0, min(65535, ax)), max(0, min(65535, ay))


def _send_inputs(*inputs: INPUT) -> None:
    arr = (INPUT * len(inputs))(*inputs)
    user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def move_mouse_abs(x: int, y: int) -> None:
    ax, ay = _screen_to_abs(x, y)
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(
        dx=ax,
        dy=ay,
        mouseData=0,
        dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
        time=0,
        dwExtraInfo=0,
    )
    _send_inputs(inp)


def click_screen(
    x: int,
    y: int,
    button: str = "left",
    hold_ms: int = 35,
    jitter: bool = True,
    restore_cursor: bool = False,
) -> None:
    """Click at absolute screen coordinates using hardware-level SendInput."""
    old_pos = get_cursor_pos() if restore_cursor else None
    tx = x + (random.randint(-2, 2) if jitter else 0)
    ty = y + (random.randint(-2, 2) if jitter else 0)
    move_mouse_abs(tx, ty)
    time.sleep(0.012)

    down_flag = MOUSEEVENTF_LEFTDOWN if button == "left" else MOUSEEVENTF_RIGHTDOWN
    up_flag = MOUSEEVENTF_LEFTUP if button == "left" else MOUSEEVENTF_RIGHTUP

    d_inp = INPUT(type=INPUT_MOUSE)
    d_inp.mi = MOUSEINPUT(0, 0, 0, down_flag, 0, 0)
    _send_inputs(d_inp)

    dur = max(15, hold_ms + (random.randint(-8, 12) if jitter else 0)) / 1000.0
    time.sleep(dur)

    u_inp = INPUT(type=INPUT_MOUSE)
    u_inp.mi = MOUSEINPUT(0, 0, 0, up_flag, 0, 0)
    _send_inputs(u_inp)

    if old_pos is not None:
        time.sleep(0.01)
        move_mouse_abs(old_pos[0], old_pos[1])


def drag_screen(
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    duration_ms: int = 260,
    steps: int = 16,
    button: str = "left",
) -> None:
    """Smooth mouse drag (useful for panning the in-game world map)."""
    move_mouse_abs(x1, y1)
    time.sleep(0.025)

    down_flag = MOUSEEVENTF_LEFTDOWN if button == "left" else MOUSEEVENTF_RIGHTDOWN
    up_flag = MOUSEEVENTF_LEFTUP if button == "left" else MOUSEEVENTF_RIGHTUP

    d_inp = INPUT(type=INPUT_MOUSE)
    d_inp.mi = MOUSEINPUT(0, 0, 0, down_flag, 0, 0)
    _send_inputs(d_inp)
    time.sleep(0.025)

    step_delay = max(0.005, (duration_ms / 1000.0) / max(1, steps))
    for i in range(1, steps + 1):
        t = i / steps
        cx = int(round(x1 + (x2 - x1) * t))
        cy = int(round(y1 + (y2 - y1) * t))
        move_mouse_abs(cx, cy)
        time.sleep(step_delay)

    time.sleep(0.02)
    u_inp = INPUT(type=INPUT_MOUSE)
    u_inp.mi = MOUSEINPUT(0, 0, 0, up_flag, 0, 0)
    _send_inputs(u_inp)


def scroll_wheel(delta: int, x: Optional[int] = None, y: Optional[int] = None) -> None:
    """Scroll mouse wheel (delta in wheel clicks, e.g. +3 zoom in, -3 zoom out)."""
    if x is not None and y is not None:
        move_mouse_abs(x, y)
        time.sleep(0.015)
    amount = ctypes.c_uint32(delta * 120).value
    inp = INPUT(type=INPUT_MOUSE)
    inp.mi = MOUSEINPUT(0, 0, amount, MOUSEEVENTF_WHEEL, 0, 0)
    _send_inputs(inp)


def resolve_vk(key: str) -> Optional[int]:
    k = key.strip().lower()
    if k in VK_MAP:
        return VK_MAP[k]
    if len(k) == 1:
        vk = user32.VkKeyScanW(ord(k))
        if vk != -1:
            return vk & 0xFF
    return None


def send_key(key: str, hold_ms: int = 32, jitter: bool = True) -> bool:
    """Tap a keyboard key using hardware scancode so UE5 RawInput accepts it."""
    vk = resolve_vk(key)
    if vk is None:
        return False
    scan = user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)
    flags = KEYEVENTF_SCANCODE | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0)

    down = INPUT(type=INPUT_KEYBOARD)
    down.ki = KEYBDINPUT(wVk=0, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
    _send_inputs(down)

    dur = max(15, hold_ms + (random.randint(-6, 10) if jitter else 0)) / 1000.0
    time.sleep(dur)

    up = INPUT(type=INPUT_KEYBOARD)
    up.ki = KEYBDINPUT(
        wVk=0, wScan=scan, dwFlags=flags | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0
    )
    _send_inputs(up)
    return True


def click_screen_with_alt(
    x: int,
    y: int,
    button: str = "left",
    hold_ms: int = 40,
    jitter: bool = True,
) -> None:
    """Hold Alt to unlock mouse cursor in UE5 3D gameplay, click HUD element, then release Alt."""
    vk_alt = resolve_vk("alt")
    if vk_alt is None:
        click_screen(x, y, button=button, hold_ms=hold_ms, jitter=jitter)
        return
    scan = user32.MapVirtualKeyW(vk_alt, MAPVK_VK_TO_VSC)
    down = INPUT(type=INPUT_KEYBOARD)
    down.ki = KEYBDINPUT(wVk=0, wScan=scan, dwFlags=KEYEVENTF_SCANCODE, time=0, dwExtraInfo=0)
    _send_inputs(down)
    time.sleep(0.09)
    try:
        click_screen(x, y, button=button, hold_ms=hold_ms, jitter=jitter, restore_cursor=False)
        time.sleep(0.05)
    finally:
        up = INPUT(type=INPUT_KEYBOARD)
        up.ki = KEYBDINPUT(
            wVk=0, wScan=scan, dwFlags=KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0
        )
        _send_inputs(up)


def is_mouse_xbutton_pressed(which: str) -> bool:
    """Check if Mouse XButton1 (back) or XButton2 (forward) is currently held."""
    vk = 0x05 if which.lower() == "x1" else 0x06
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def is_vk_pressed(key: str) -> bool:
    k = key.strip().lower()
    if k in ("x1", "x2"):
        return is_mouse_xbutton_pressed(k)
    vk = resolve_vk(k)
    if vk is None:
        return False
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


class ScreenCapturer:
    """Thread-safe fast screen grabber backed by mss."""

    def __init__(self) -> None:
        self._local = threading.local()

    def _sct(self) -> mss.mss:
        sct = getattr(self._local, "sct", None)
        if sct is None:
            sct = mss.mss()
            self._local.sct = sct
        return sct

    def grab_rect(self, left: int, top: int, width: int, height: int) -> Optional[np.ndarray]:
        """Return BGR numpy array for the given screen rectangle."""
        if width <= 0 or height <= 0:
            return None
        try:
            region = {"left": int(left), "top": int(top), "width": int(width), "height": int(height)}
            raw = self._sct().grab(region)
            arr = np.asarray(raw, dtype=np.uint8)
            return arr[:, :, :3].copy()  # BGRA -> BGR
        except Exception:
            return None

    def grab_window(self, win: WindowInfo) -> Optional[np.ndarray]:
        return self.grab_rect(win.left, win.top, win.width, win.height)

    def grab_full_virtual_screen(self) -> Tuple[Optional[np.ndarray], int, int]:
        vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
        vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
        vw = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
        vh = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
        return self.grab_rect(vx, vy, vw, vh), vx, vy
