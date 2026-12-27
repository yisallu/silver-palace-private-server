"""Zero-interference virtual keyboard/mouse for Silver Palace.

Everything is delivered with PostMessage to the game window only:
  - never SendInput / mouse_event / keybd_event
  - never moves the real cursor (except to undo a warp the game itself performs)
  - tells the game it is NOT the foreground window (WM_ACTIVATE WA_INACTIVE) so it
    stops capturing / warping the OS cursor
  - a guard thread watches the cursor while actions run: if the game yanks the OS
    cursor into its own window, the cursor is snapped back to where the user left it
    within a few ms, and ClipCursor is released if the game clipped it.

Usage (must be run elevated, same IL as the game):
  python sp_vinput.py [cmd.json]

cmd.json:
{
  "actions": [ {"op": "key", "key": "g", "hold_ms": 60, "after_ms": 800}, ... ],
  "out": "shots/foo.png",
  "ocr": true
}
Supported ops: key, keydown, keyup, click, rclick, mousemove, mousedown, mouseup,
              scroll, wait, snap
Coordinates: "rx"/"ry" = client fraction (0..1); "px"/"py" = client pixels.
"""
import ctypes
import json
import os
import sys
import threading
import time
import traceback
from ctypes import wintypes

HELPER = os.path.dirname(os.path.abspath(__file__))
SHOTS = os.path.join(HELPER, "_shots")
if HELPER not in sys.path:
    sys.path.insert(0, HELPER)

ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
import win32gui, win32con, win32api  # noqa: E402
import mss  # noqa: E402

VK = {
    "space": 0x20, "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B,
    "tab": 0x09, "backspace": 0x08, "shift": 0x10, "ctrl": 0x11, "alt": 0x12,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "delete": 0x2E,
    "home": 0x24, "end": 0x23, "pgup": 0x21, "pgdn": 0x22, "insert": 0x2D,
    "`": 0xC0, "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, ";": 0xBA, "'": 0xDE,
    ",": 0xBC, ".": 0xBE, "/": 0xBF,
}
for _i in range(1, 13):
    VK[f"f{_i}"] = 0x6F + _i
for _c in "abcdefghijklmnopqrstuvwxyz":
    VK[_c] = ord(_c.upper())
for _d in "0123456789":
    VK[_d] = ord(_d)
EXT_VKS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0xA3, 0xA5}

LOG = []


def log(s):
    LOG.append(str(s))


def find_game():
    hits = []

    def cb(h, _):
        if win32gui.IsWindowVisible(h) or win32gui.IsIconic(h):
            try:
                if win32gui.GetClassName(h) == "UnrealWindow" and "SilverPalace" in (win32gui.GetWindowText(h) or ""):
                    hits.append(h)
            except Exception:
                pass

    win32gui.EnumWindows(cb, None)
    return hits[0] if hits else None


def client_info(h):
    l, t, r, b = win32gui.GetWindowRect(h)
    cl, ct = win32gui.ClientToScreen(h, (0, 0))
    cr = win32gui.GetClientRect(h)
    return (l, t, r - l, b - t), (cl, ct, cr[2], cr[3])


def mk_lparam(x, y):
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def post_key(h, key, hold_ms=50):
    k = key.strip().lower()
    if k not in VK:
        log(f"WARN unknown key {key!r}")
        return False
    vk = VK[k]
    scan = win32api.MapVirtualKey(vk, 0)
    ext = 0x01000000 if vk in EXT_VKS else 0
    down = 0x00000001 | (scan << 16) | ext
    up = 0xC0000001 | (scan << 16) | ext
    win32api.PostMessage(h, win32con.WM_KEYDOWN, vk, down)
    time.sleep(max(0.02, hold_ms / 1000.0))
    win32api.PostMessage(h, win32con.WM_KEYUP, vk, up)
    return True


def post_click(h, x, y, button="left", hold_ms=45):
    x, y = int(round(x)), int(round(y))
    lp = mk_lparam(x, y)
    win32api.PostMessage(h, win32con.WM_MOUSEMOVE, 0, lp)
    time.sleep(0.10)
    if button == "right":
        win32api.PostMessage(h, win32con.WM_RBUTTONDOWN, win32con.MK_RBUTTON, lp)
        time.sleep(max(0.02, hold_ms / 1000.0))
        win32api.PostMessage(h, win32con.WM_RBUTTONUP, 0, lp)
    else:
        win32api.PostMessage(h, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, lp)
        time.sleep(max(0.02, hold_ms / 1000.0))
        win32api.PostMessage(h, win32con.WM_LBUTTONUP, 0, lp)
    return x, y


def post_scroll(h, x, y, delta):
    cl, ct = win32gui.ClientToScreen(h, (int(x), int(y)))
    wp = ((int(delta) * 120) & 0xFFFF) << 16
    win32api.PostMessage(h, win32con.WM_MOUSEWHEEL, wp, mk_lparam(cl, ct))


class CursorGuard(threading.Thread):
    """Watches the OS cursor while posted input runs. Undoes game-initiated warps/clips."""

    def __init__(self, hwnd):
        super().__init__(daemon=True)
        self.hwnd = hwnd
        l, t, r, b = win32gui.GetWindowRect(hwnd)
        self.rect = (l, t, r, b)
        self.center = ((l + r) // 2, (t + b) // 2)
        self.stop_evt = threading.Event()
        self.events = []

    def _inside_game(self, p):
        l, t, r, b = self.rect
        return l <= p[0] <= r and t <= p[1] <= b

    def run(self):
        last = win32api.GetCursorPos()
        while not self.stop_evt.is_set():
            try:
                p = win32api.GetCursorPos()
                if p != last:
                    dx = abs(p[0] - last[0])
                    dy = abs(p[1] - last[1])
                    # game warp: an instant jump (>600px in one 8ms poll) landing inside the game window
                    if self._inside_game(p) and (dx > 600 or dy > 600):
                        self.events.append(("warp_undone", last, p))
                        win32api.SetCursorPos(int(last[0]), int(last[1]))
                        p = last
                    last = p
                # release any clip the game set
                try:
                    u = ctypes.windll.user32
                    rc = wintypes.RECT()
                    if u.GetClipCursor(ctypes.byref(rc)):
                        vsw, vsh = win32api.GetSystemMetrics(78), win32api.GetSystemMetrics(79)
                        if not (rc.left <= 0 and rc.top <= 0 and rc.right >= vsw and rc.bottom >= vsh):
                            u.ClipCursor(None)
                            self.events.append(("clip_released", (rc.left, rc.top, rc.right, rc.bottom), None))
                except Exception:
                    pass
            except Exception:
                pass
            time.sleep(0.008)


def snap(cfg):
    with mss.mss() as sct:
        region = cfg.get("region", {"left": 2560, "top": 0, "width": 1920, "height": 1080})
        img = sct.grab(region)
        outp = cfg.get("out", os.path.join(SHOTS, "vscreen.png"))
        if not os.path.isabs(outp):
            outp = os.path.join(SHOTS, outp)
        mss.tools.to_png(img.rgb, img.size, output=outp)
        return outp, region


def main():
    cmd_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(SHOTS, "vcmd.json")
    with open(cmd_path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    h = find_game()
    log(f"game hwnd={h}")
    if h is None:
        return
    win, cli = client_info(h)
    log(f"window={win} client={cli}")
    ox, oy, cw, ch = cli
    fg0 = win32gui.GetForegroundWindow()
    cur0 = win32api.GetCursorPos()
    log(f"fg_before={fg0} {win32gui.GetWindowText(fg0)!r} cursor_before={cur0}")

    # make the game believe it is inactive (it is): stops UE from grabbing/warping the OS cursor
    if cfg.get("activate", False):
        win32api.PostMessage(h, win32con.WM_ACTIVATE, win32con.WA_ACTIVE, 0)
        time.sleep(0.25)
    elif cfg.get("deactivate", True):
        win32api.PostMessage(h, win32con.WM_ACTIVATE, win32con.WA_INACTIVE, 0)
        win32api.PostMessage(h, win32con.WM_NCACTIVATE, 0, 0)

    guard = CursorGuard(h)
    guard.start()

    for i, a in enumerate(cfg.get("actions", [])):
        op = a.get("op")
        if op == "key":
            key = str(a["key"]); hold = int(a.get("hold_ms", 50)); rep = int(a.get("repeat", 1)); gap = int(a.get("gap_ms", 120))
            for r in range(rep):
                post_key(h, key, hold)
                if r + 1 < rep:
                    time.sleep(gap / 1000.0)
            log(f"[{i}] key {key} x{rep}")
        elif op == "keydown":
            k = str(a["key"]).lower(); vk = VK[k]; scan = win32api.MapVirtualKey(vk, 0)
            ext = 0x01000000 if vk in EXT_VKS else 0
            win32api.PostMessage(h, win32con.WM_KEYDOWN, vk, 0x00000001 | (scan << 16) | ext)
            log(f"[{i}] keydown {k}")
        elif op == "keyup":
            k = str(a["key"]).lower(); vk = VK[k]; scan = win32api.MapVirtualKey(vk, 0)
            ext = 0x01000000 if vk in EXT_VKS else 0
            win32api.PostMessage(h, win32con.WM_KEYUP, vk, 0xC0000001 | (scan << 16) | ext)
            log(f"[{i}] keyup {k}")
        elif op in ("click", "rclick", "mousemove"):
            if "px" in a:
                cx, cy = float(a["px"]), float(a["py"])
            else:
                cx, cy = float(a.get("rx", 0.5)) * cw, float(a.get("ry", 0.5)) * ch
            if op == "mousemove":
                win32api.PostMessage(h, win32con.WM_MOUSEMOVE, 0, mk_lparam(cx, cy))
                log(f"[{i}] mousemove client=({cx:.0f},{cy:.0f})")
            else:
                btn = "right" if op == "rclick" else str(a.get("button", "left"))
                px, py = post_click(h, cx, cy, btn, a.get("hold_ms", 45))
                log(f"[{i}] post_click {btn} client=({px},{py})")
        elif op == "scroll":
            if "px" in a:
                cx, cy = float(a["px"]), float(a["py"])
            else:
                cx, cy = float(a.get("rx", 0.5)) * cw, float(a.get("ry", 0.5)) * ch
            post_scroll(h, cx, cy, a.get("delta", -1))
            log(f"[{i}] post_scroll {a.get('delta',-1)} client=({cx:.0f},{cy:.0f})")
        elif op == "mousedown":
            cx, cy = float(a.get("rx", 0.5)) * cw, float(a.get("ry", 0.5)) * ch
            win32api.PostMessage(h, win32con.WM_MOUSEMOVE, 0, mk_lparam(cx, cy)); time.sleep(0.08)
            win32api.PostMessage(h, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, mk_lparam(cx, cy))
            log(f"[{i}] mousedown client=({cx:.0f},{cy:.0f})")
        elif op == "mouseup":
            cx, cy = float(a.get("rx", 0.5)) * cw, float(a.get("ry", 0.5)) * ch
            win32api.PostMessage(h, win32con.WM_LBUTTONUP, 0, mk_lparam(cx, cy))
            log(f"[{i}] mouseup client=({cx:.0f},{cy:.0f})")
        elif op == "wait":
            time.sleep(a.get("ms", 500) / 1000.0)
            log(f"[{i}] wait {a.get('ms',500)}")
        elif op == "snap":
            outp, _ = snap(a)
            log(f"[{i}] snap {outp}")
        else:
            log(f"[{i}] unknown op {op}")
        time.sleep(a.get("after_ms", 150) / 1000.0)

    time.sleep(cfg.get("post_wait", 400) / 1000.0)
    guard.stop_evt.set()
    guard.join(timeout=0.5)
    for ev in guard.events:
        log(f"GUARD {ev}")
    if not guard.events:
        log("GUARD no cursor interference detected")
    fg1 = win32gui.GetForegroundWindow(); cur1 = win32api.GetCursorPos()
    log(f"fg_after={fg1} same_fg={fg1==fg0} cursor_after={cur1} same_cursor={cur1==cur0}")
    outp, region = snap(cfg)
    log(f"saved {outp}")
    if cfg.get("ocr", True):
        try:
            import cv2
            from vision import WinOcrEngine
            img = cv2.imread(outp)
            ocr = WinOcrEngine()
            lines = ocr.recognize_bgr(img, upscale=float(cfg.get("ocr_upscale", 1.2)))
            ocr.close()
            # client origin inside the screenshot
            CX, CY = ox - region["left"], oy - region["top"]
            items = []
            for e in lines:
                words = e.get("words") or []
                if not words:
                    continue
                x1 = min(w["x"] for w in words); y1 = min(w["y"] for w in words)
                x2 = max(w["x"] + w["w"] for w in words); y2 = max(w["y"] + w["h"] for w in words)
                cx = (x1 + x2) / 2.0; cy = (y1 + y2) / 2.0
                t = (e.get("line") or "").strip()
                if t:
                    items.append((cy, cx, t))
            items.sort()
            log(f"--- OCR {len(items)} lines (client {CX},{CY} {cw}x{ch}) ---")
            for cy, cx, t in items:
                log(f"({cx:5.0f},{cy:5.0f}) px({cx-CX:5.0f},{cy-CY:5.0f}) rel({(cx-CX)/cw:.3f},{(cy-CY)/ch:.3f}) | {t}")
        except Exception as e:
            log(f"OCR error: {e}")


try:
    main()
except Exception:
    log("ERROR: " + traceback.format_exc())
finally:
    with open(os.path.join(SHOTS, "vlog.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(LOG))
