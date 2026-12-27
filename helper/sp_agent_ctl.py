"""Low-resource profile manager and VLM visual-control CLI for Silver Palace."""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np
import win32gui
import win32process

HELPER_DIR = os.path.dirname(os.path.abspath(__file__))
if HELPER_DIR not in sys.path:
    sys.path.insert(0, HELPER_DIR)

from win32_helper import (  # noqa: E402
    EXTENDED_VKS,
    INPUT,
    INPUT_KEYBOARD,
    INPUT_MOUSE,
    KEYBDINPUT,
    KEYEVENTF_EXTENDEDKEY,
    KEYEVENTF_KEYUP,
    KEYEVENTF_SCANCODE,
    MAPVK_VK_TO_VSC,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MOVE,
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    MOUSEINPUT,
    ScreenCapturer,
    WindowInfo,
    _get_process_name,
    _send_inputs,
    click_screen,
    click_screen_with_alt,
    drag_screen,
    find_game_window,
    focus_window,
    get_client_rect_screen,
    is_window_focused,
    resolve_vk,
    scroll_wheel,
    send_key,
    user32,
)
from vision import WinOcrEngine  # noqa: E402

GAME_ROOT = r"D:\SilverPalaceLauncherGlobal\Silver Palace"
GAME_EXE = os.path.join(GAME_ROOT, "SilverPalaceClient.exe")
LAUNCHER_EXE = r"D:\SilverPalaceLauncherGlobal\Launcher.exe"

CONFIG_DIR = os.path.join(GAME_ROOT, "SilverPalace", "Saved", "Config", "WindowsClient")
GUS_PATH = os.path.join(CONFIG_DIR, "GameUserSettings.ini")
ENG_PATH = os.path.join(CONFIG_DIR, "Engine.ini")
COMMON_PATH = os.path.join(GAME_ROOT, "SilverPalace", "Saved", "LocalCache", "Common.json")

BACKUP_DIR = os.path.join(HELPER_DIR, "config_backup")
STOP_FLAG_PATH = os.path.join(HELPER_DIR, "STOP_AGENT")
DEFAULT_FRAME_OUT = (
    r"C:\Users\yisal\.gemini\antigravity\brain\30d0c483-dcad-4b9a-b499-d4e7201d616a\scratch\frame.jpg"
)

TARGET_PROCESS_NAMES = [
    "SilverPalaceClient-Win64-Shipping.exe",
    "SilverPalaceClient.exe",
]
TARGET_WINDOW_KEYWORDS = [
    "SilverPalace",
    "Silver Palace",
    "白银之城",
]

LOW_ENGINE_INI = """[/Script/Engine.RendererSettings]
r.XeFG.Load=0
r.Streamline.DLSSG.Load=0
r.FidelityFX.FI.Load=0

[SystemSettings]
t.MaxFPS=15
r.ScreenPercentage=35
r.SecondaryScreenPercentage.GameViewport=35
r.DynamicRes.OperationMode=0
r.VSync=0
r.ShadowQuality=0
r.Shadow.MaxResolution=128
r.Shadow.CSM.MaxCascades=1
r.VolumetricFog=0
r.VolumetricCloud=0
r.Fog=0
r.BloomQuality=0
r.MotionBlurQuality=0
r.AmbientOcclusionLevels=0
r.DepthOfFieldQuality=0
r.LensFlareQuality=0
r.SSR.Quality=0
r.PostProcessAAQuality=0
r.ViewDistanceScale=0.4
foliage.DensityScale=0.0
grass.DensityScale=0.0
r.SkeletalMeshLODBias=2
r.MipMapLODBias=2
r.DetailMode=0
r.MaxAnisotropy=1
r.Streaming.PoolSize=768
r.Streaming.LimitPoolSizeToVRAM=1
"""

SAFE_ENGINE_INI = """[/Script/Engine.RendererSettings]
r.XeFG.Load=0
r.Streamline.DLSSG.Load=0
r.FidelityFX.FI.Load=0

[SystemSettings]
t.MaxFPS=15
r.ScreenPercentage=40
r.ShadowQuality=0
r.VolumetricFog=0
r.BloomQuality=0
r.MotionBlurQuality=0
r.ViewDistanceScale=0.5
foliage.DensityScale=0.0
grass.DensityScale=0.0
r.Streaming.PoolSize=1024
"""


def _clear_readonly(path: str) -> None:
    if os.path.exists(path):
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)


def _set_readonly(path: str) -> None:
    if os.path.exists(path):
        os.chmod(path, stat.S_IREAD)


def _is_readonly(path: str) -> bool:
    if not os.path.exists(path):
        return False
    mode = os.stat(path).st_mode
    return not bool(mode & stat.S_IWRITE)


def _extract_ini_sections(text: str, keep_sections: List[str]) -> str:
    """Extract specified INI sections verbatim from raw text."""
    lines = text.splitlines()
    out: List[str] = []
    capture = False
    keep_set = {s.strip() for s in keep_sections}
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            capture = stripped in keep_set
            if capture:
                if out and out[-1] != "":
                    out.append("")
                out.append(stripped)
        elif capture:
            out.append(line)
    return "\n".join(out).strip()


def _build_low_gus(original_text: str) -> str:
    preserved = _extract_ini_sections(
        original_text,
        ["[/SDK/DC/ADV_ATTR]", "[RayTracing]"],
    )
    if "[/SDK/DC/ADV_ATTR]" not in preserved:
        preserved = "[/SDK/DC/ADV_ATTR]\nbHaveReported=True\n\n[RayTracing]\nr.RayTracing.EnableinGame=False"

    scalability = """[ScalabilityGroups]
sg.ResolutionQuality=35
sg.ViewDistanceQuality=0
sg.AntiAliasingQuality=0
sg.ShadowQuality=0
sg.GlobalIlluminationQuality=0
sg.RayTracingQuality=0
sg.ReflectionQuality=0
sg.PostProcessQuality=0
sg.TextureQuality=0
sg.EffectsQuality=0
sg.FoliageQuality=0
sg.ShadingQuality=0
sg.LandscapeQuality=0"""

    engine_gus = """[/Script/Engine.GameUserSettings]
bUseVSync=False
bUseDynamicResolution=False
ResolutionSizeX=960
ResolutionSizeY=540
LastUserConfirmedResolutionSizeX=960
LastUserConfirmedResolutionSizeY=540
WindowPosX=20
WindowPosY=20
FullscreenMode=2
LastConfirmedFullscreenMode=2
PreferredFullscreenMode=2
Version=5
AudioQualityLevel=0
LastConfirmedAudioQualityLevel=0
FrameRateLimit=15.000000
DesiredScreenWidth=960
bUseDesiredScreenHeight=True
DesiredScreenHeight=540
LastUserConfirmedDesiredScreenWidth=960
LastUserConfirmedDesiredScreenHeight=540
LastRecommendedScreenWidth=-1.000000
LastRecommendedScreenHeight=-1.000000
LastCPUBenchmarkResult=-1.000000
LastGPUBenchmarkResult=-1.000000
LastGPUBenchmarkMultiplier=1.000000
bUseHDRDisplayOutput=False
HDRDisplayOutputNits=1000"""

    return f"{preserved}\n\n{scalability}\n\n{engine_gus}\n"


def cmd_profile(args: argparse.Namespace) -> int:
    os.makedirs(BACKUP_DIR, exist_ok=True)
    bak_gus = os.path.join(BACKUP_DIR, "GameUserSettings.ini")
    bak_eng = os.path.join(BACKUP_DIR, "Engine.ini")
    bak_common = os.path.join(BACKUP_DIR, "Common.json")

    if args.action == "low":
        os.makedirs(CONFIG_DIR, exist_ok=True)
        _clear_readonly(GUS_PATH)
        _clear_readonly(ENG_PATH)

        for src, dst in [(GUS_PATH, bak_gus), (ENG_PATH, bak_eng), (COMMON_PATH, bak_common)]:
            if os.path.exists(src) and not os.path.exists(dst):
                shutil.copy2(src, dst)
                print(f"[backup] {src} -> {dst}")

        orig_gus = ""
        if os.path.exists(GUS_PATH):
            with open(GUS_PATH, "r", encoding="utf-8", errors="ignore") as f:
                orig_gus = f.read()

        with open(GUS_PATH, "w", encoding="utf-8", newline="\r\n") as f:
            f.write(_build_low_gus(orig_gus))

        eng_content = SAFE_ENGINE_INI if getattr(args, "safe_engine", False) else LOW_ENGINE_INI
        with open(ENG_PATH, "w", encoding="utf-8", newline="\r\n") as f:
            f.write(eng_content)

        if args.readonly:
            _set_readonly(GUS_PATH)
            _set_readonly(ENG_PATH)

        print(f"[profile low] Applied (safe_engine={getattr(args, 'safe_engine', False)}, readonly={args.readonly})")
        return 0

    if args.action == "restore":
        _clear_readonly(GUS_PATH)
        _clear_readonly(ENG_PATH)
        restored = 0
        for dst, src in [(GUS_PATH, bak_gus), (ENG_PATH, bak_eng)]:
            if os.path.exists(src):
                shutil.copy2(src, dst)
                print(f"[restore] {src} -> {dst}")
                restored += 1
        if restored == 0:
            print("[restore] No backup files found in", BACKUP_DIR)
            return 1
        print("[profile restore] Restored original ini configs.")
        return 0

    if args.action == "status":
        print(f"Backup dir: {BACKUP_DIR}")
        for name, p in [("bak_gus", bak_gus), ("bak_eng", bak_eng), ("bak_common", bak_common)]:
            print(f"  {name}: exists={os.path.exists(p)}")
        for name, p in [("GUS", GUS_PATH), ("ENG", ENG_PATH)]:
            print(f"{name}: {p} (exists={os.path.exists(p)}, readonly={_is_readonly(p)})")
            if os.path.exists(p):
                with open(p, "r", encoding="utf-8", errors="ignore") as f:
                    for line in f:
                        s = line.strip()
                        if any(
                            k in s
                            for k in (
                                "ResolutionSize",
                                "FullscreenMode",
                                "FrameRateLimit",
                                "sg.",
                                "t.MaxFPS",
                                "r.ScreenPercentage",
                                "r.Streamline.DLSSG",
                            )
                        ):
                            print("  ", s)
        return 0

    return 1


def _find_launcher_window() -> Optional[WindowInfo]:
    candidates: List[WindowInfo] = []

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
        if "helper" in title_l or "助手" in title_l:
            return
        if "silverpalacelauncher" in exe_l or ("silver" in title_l and "launcher" in title_l) or "银" in title:
            left, top, w, h = rect
            candidates.append(WindowInfo(hwnd, title, cls, pid, exe, left, top, w, h))

    win32gui.EnumWindows(enum_cb, 0)
    if not candidates:
        return None
    candidates.sort(key=lambda w: w.width * w.height, reverse=True)
    return candidates[0]


def _find_target_window(include_launcher: bool = False) -> Tuple[Optional[WindowInfo], str]:
    win = find_game_window(TARGET_PROCESS_NAMES, TARGET_WINDOW_KEYWORDS)
    if win is not None:
        return win, "game"
    if include_launcher:
        lwin = _find_launcher_window()
        if lwin is not None:
            return lwin, "launcher"
    return None, "none"


def cmd_launch(args: argparse.Namespace) -> int:
    creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    if args.launcher:
        if not os.path.exists(LAUNCHER_EXE):
            print(f"Launcher not found: {LAUNCHER_EXE}")
            return 1
        proc = subprocess.Popen(
            [LAUNCHER_EXE],
            cwd=os.path.dirname(LAUNCHER_EXE),
            creationflags=creationflags,
            close_fds=True,
        )
        print(f"Launched Launcher.exe pid={proc.pid}")
    else:
        if not os.path.exists(GAME_EXE):
            print(f"Game executable not found: {GAME_EXE}")
            return 1
        cmd = [
            GAME_EXE,
            "-windowed",
            "-ResX=960",
            "-ResY=540",
            "-WinX=20",
            "-WinY=20",
            "-nosound",
            "-NoVSync",
        ]
        proc = subprocess.Popen(
            cmd,
            cwd=GAME_ROOT,
            creationflags=creationflags,
            close_fds=True,
        )
        print(f"Launched SilverPalaceClient.exe pid={proc.pid} args={' '.join(cmd[1:])}")

    if args.wait:
        sys.stdout.flush()
        time.sleep(5.0)
        while True:
            procs = _get_all_game_processes()
            if not procs and proc.poll() is not None:
                print("Target processes exited.")
                break
            time.sleep(3.0)
    return 0


def _get_process_memory_mb(pid: int) -> Optional[float]:
    try:
        ps = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                f"(Get-Process -Id {pid} -ErrorAction SilentlyContinue).WorkingSet64",
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
        val = ps.stdout.strip()
        if val.isdigit():
            return round(int(val) / (1024 * 1024), 1)
    except Exception:
        pass
    return None


def _get_all_game_processes() -> List[Dict[str, Any]]:
    try:
        ps = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                "Get-Process | Where-Object { $_.ProcessName -match 'SilverPalace' } | "
                "Select-Object Id, ProcessName, WorkingSet64, CPU | ConvertTo-Json -Compress",
            ],
            capture_output=True,
            text=True,
            timeout=6,
        )
        raw = ps.stdout.strip()
        if not raw:
            return []
        data = json.loads(raw)
        if isinstance(data, dict):
            data = [data]
        return data
    except Exception:
        return []


def _throttle_process(pid: int, cores: int) -> str:
    kernel32 = ctypes.windll.kernel32
    PROCESS_SET_INFORMATION = 0x0200
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    BELOW_NORMAL_PRIORITY_CLASS = 0x00004000

    handle = kernel32.OpenProcess(
        PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid)
    )
    if not handle:
        err = ctypes.GetLastError()
        if err == 5:
            return "throttle blocked by ACE (ignored)"
        return f"throttle OpenProcess failed (err={err})"
    try:
        ok_prio = bool(kernel32.SetPriorityClass(handle, BELOW_NORMAL_PRIORITY_CLASS))
        mask = (1 << max(1, min(12, cores))) - 1
        ok_aff = bool(kernel32.SetProcessAffinityMask(handle, ctypes.c_size_t(mask)))
        return f"throttled: priority_below_normal={ok_prio}, affinity_cores={cores}({ok_aff})"
    finally:
        kernel32.CloseHandle(handle)


def cmd_status(args: argparse.Namespace) -> int:
    game_win = find_game_window(TARGET_PROCESS_NAMES, TARGET_WINDOW_KEYWORDS)
    launcher_win = _find_launcher_window()
    procs = _get_all_game_processes()

    print("=== Processes ===")
    if not procs:
        print("  (no SilverPalace processes running)")
    for p in procs:
        ws_mb = round((p.get("WorkingSet64") or 0) / (1024 * 1024), 1)
        cpu = p.get("CPU")
        cpu_str = f"{cpu:.1f}s" if isinstance(cpu, (int, float)) else "-"
        print(f"  pid={p.get('Id')} name={p.get('ProcessName')} mem={ws_mb}MB cpu={cpu_str}")

    print("=== Windows ===")
    if game_win:
        print(
            f"  game: hwnd={game_win.hwnd} pid={game_win.pid} exe={game_win.exe_name} "
            f"title={game_win.title!r} rect=({game_win.left},{game_win.top},{game_win.width}x{game_win.height}) "
            f"focused={is_window_focused(game_win.hwnd)}"
        )
    else:
        print("  game: not found")
    if launcher_win:
        print(
            f"  launcher: hwnd={launcher_win.hwnd} pid={launcher_win.pid} exe={launcher_win.exe_name} "
            f"title={launcher_win.title!r} rect=({launcher_win.left},{launcher_win.top},{launcher_win.width}x{launcher_win.height}) "
            f"focused={is_window_focused(launcher_win.hwnd)}"
        )

    if args.throttle:
        print("=== Throttle ===")
        target_pids = [p["Id"] for p in procs if "Shipping" in str(p.get("ProcessName", ""))]
        if not target_pids and game_win:
            target_pids = [game_win.pid]
        if not target_pids:
            print("  no game shipping pid to throttle")
        for pid in target_pids:
            print(f"  pid={pid}: {_throttle_process(pid, args.cores)}")

    print("=== GPU ===")
    try:
        smi = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=utilization.gpu,memory.used,memory.total",
                "--format=csv,noheader",
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
        print(" ", smi.stdout.strip() or smi.stderr.strip())
    except Exception as e:
        print(f"  nvidia-smi error: {e}")
    return 0


def _draw_grid(img_bgr: np.ndarray) -> np.ndarray:
    vis = img_bgr.copy()
    h, w = vis.shape[:2]
    overlay = vis.copy()
    color = (230, 220, 40)  # cyan-yellow BGR
    for i in range(1, 10):
        t = i / 10.0
        x = int(round(w * t))
        y = int(round(h * t))
        cv2.line(overlay, (x, 0), (x, h), color, 1)
        cv2.line(overlay, (0, y), (w, y), color, 1)
    cv2.addWeighted(overlay, 0.35, vis, 0.65, 0, vis)

    for i in range(1, 10):
        t = i / 10.0
        label = f".{i}"
        x = int(round(w * t))
        y = int(round(h * t))
        cv2.putText(vis, label, (x + 2, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (0, 0, 0), 2, cv2.LINE_AA)
        cv2.putText(vis, label, (x + 2, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (255, 255, 120), 1, cv2.LINE_AA)
        cv2.putText(vis, label, (3, y - 3), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (0, 0, 0), 2, cv2.LINE_AA)
        cv2.putText(vis, label, (3, y - 3), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (255, 255, 120), 1, cv2.LINE_AA)
    return vis


def _run_ocr_and_print(frame_bgr: np.ndarray, ocr: WinOcrEngine, limit: int = 60) -> List[Dict[str, Any]]:
    fh, fw = frame_bgr.shape[:2]
    lines = ocr.recognize_bgr(frame_bgr, upscale=1.2)
    items: List[Dict[str, Any]] = []
    for entry in lines:
        words = entry.get("words") or []
        if not words:
            continue
        x1 = min(w["x"] for w in words)
        y1 = min(w["y"] for w in words)
        x2 = max(w["x"] + w["w"] for w in words)
        y2 = max(w["y"] + w["h"] for w in words)
        rx = round(((x1 + x2) / 2.0) / max(1, fw), 3)
        ry = round(((y1 + y2) / 2.0) / max(1, fh), 3)
        text = entry.get("line", "").strip()
        if text:
            items.append({"rx": rx, "ry": ry, "text": text})
    items.sort(key=lambda it: (it["ry"], it["rx"]))
    items = items[:limit]
    print(f"=== OCR ({len(items)} lines) ===")
    for it in items:
        print(f"  ({it['rx']:.3f}, {it['ry']:.3f}) {it['text']}")
    return items


def _save_frame(frame_bgr: np.ndarray, out_path: str, grid: bool) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    vis = _draw_grid(frame_bgr) if grid else frame_bgr
    h, w = vis.shape[:2]
    if w > 1280:
        nh = max(1, int(round(h * (1280.0 / w))))
        vis = cv2.resize(vis, (1280, nh), interpolation=cv2.INTER_AREA)
    cv2.imwrite(out_path, vis, [int(cv2.IMWRITE_JPEG_QUALITY), 85])


def _capture_and_report(
    win: WindowInfo,
    out_path: str,
    grid: bool,
    use_ocr: bool,
    capturer: Optional[ScreenCapturer] = None,
    ocr: Optional[WinOcrEngine] = None,
) -> bool:
    cap = capturer or ScreenCapturer()
    frame = cap.grab_window(win)
    if frame is None:
        print("ERROR: Failed to grab window frame.")
        return False
    _save_frame(frame, out_path, grid=grid)
    print(f"[capture] saved {out_path} ({win.width}x{win.height})")
    if use_ocr:
        own_ocr = ocr is None
        engine = ocr or WinOcrEngine()
        try:
            _run_ocr_and_print(frame, engine)
        finally:
            if own_ocr:
                engine.close()
    return True


def cmd_capture(args: argparse.Namespace) -> int:
    win, kind = _find_target_window(include_launcher=args.include_launcher)
    if win is None:
        print("ERROR: Target window not found.")
        return 2
    if args.focus:
        focus_window(win.hwnd)
        time.sleep(0.15)
        # Re-read rect after restore/focus
        refreshed, _ = _find_target_window(include_launcher=args.include_launcher)
        if refreshed is not None:
            win = refreshed
    print(f"[window] kind={kind} exe={win.exe_name} rect=({win.left},{win.top},{win.width}x{win.height})")
    ok = _capture_and_report(win, args.out, grid=args.grid, use_ocr=args.ocr)
    return 0 if ok else 3


def _check_abort() -> None:
    if os.path.exists(STOP_FLAG_PATH):
        raise KeyboardInterrupt("ABORTED_BY_USER: STOP_AGENT file present")
    if bool(user32.GetAsyncKeyState(0x7B) & 0x8000):  # VK_F12
        raise KeyboardInterrupt("ABORTED_BY_USER: F12 pressed")


def _sleep_abortable(ms: int) -> None:
    end = time.monotonic() + max(0, ms) / 1000.0
    while time.monotonic() < end:
        _check_abort()
        time.sleep(min(0.05, max(0.0, end - time.monotonic())))


def _key_down_scancode(vk: int) -> None:
    scan = user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)
    flags = KEYEVENTF_SCANCODE | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0)
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(wVk=0, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
    _send_inputs(inp)


def _key_up_scancode(vk: int) -> None:
    scan = user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)
    flags = KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0)
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.ki = KEYBDINPUT(wVk=0, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
    _send_inputs(inp)


def _mouse_turn(dx: int, dy: int, steps: int = 12, duration_ms: int = 220) -> None:
    steps = max(1, int(steps))
    delay = max(0.005, (duration_ms / 1000.0) / steps)
    rem_x = float(dx)
    rem_y = float(dy)
    acc_x = 0.0
    acc_y = 0.0
    for i in range(1, steps + 1):
        _check_abort()
        target_x = round(rem_x * i / steps)
        target_y = round(rem_y * i / steps)
        step_x = int(target_x - acc_x)
        step_y = int(target_y - acc_y)
        acc_x = target_x
        acc_y = target_y
        if step_x != 0 or step_y != 0:
            inp = INPUT(type=INPUT_MOUSE)
            inp.mi = MOUSEINPUT(
                dx=step_x,
                dy=step_y,
                mouseData=0,
                dwFlags=MOUSEEVENTF_MOVE,
                time=0,
                dwExtraInfo=0,
            )
            _send_inputs(inp)
        time.sleep(delay)


def _mouse_click_here(button: str = "left", hold_ms: int = 35) -> None:
    d_flag = MOUSEEVENTF_LEFTDOWN if button == "left" else MOUSEEVENTF_RIGHTDOWN
    u_flag = MOUSEEVENTF_LEFTUP if button == "left" else MOUSEEVENTF_RIGHTUP
    d_inp = INPUT(type=INPUT_MOUSE)
    d_inp.mi = MOUSEINPUT(0, 0, 0, d_flag, 0, 0)
    _send_inputs(d_inp)
    _sleep_abortable(hold_ms)
    u_inp = INPUT(type=INPUT_MOUSE)
    u_inp.mi = MOUSEINPUT(0, 0, 0, u_flag, 0, 0)
    _send_inputs(u_inp)


def _crop_roi(img_bgr: np.ndarray, roi: List[float]) -> Tuple[np.ndarray, int, int]:
    h, w = img_bgr.shape[:2]
    x1 = max(0, min(w - 1, int(round(roi[0] * w))))
    y1 = max(0, min(h - 1, int(round(roi[1] * h))))
    x2 = max(x1 + 1, min(w, int(round(roi[2] * w))))
    y2 = max(y1 + 1, min(h, int(round(roi[3] * h))))
    return img_bgr[y1:y2, x1:x2], x1, y1


def _run_story_burst(
    win: WindowInfo,
    capturer: ScreenCapturer,
    ocr: WinOcrEngine,
    max_sec: float,
) -> None:
    skip_kws = ["跳过", "Skip", "SKIP", "略过", "长按跳过"]
    confirm_kws = ["确认", "确定", "Confirm", "CONFIRM", "OK"]
    roi_skip = [0.72, 0.00, 1.00, 0.18]
    roi_confirm = [0.25, 0.30, 0.78, 0.78]

    deadline = time.monotonic() + max(0.5, float(max_sec))
    last_frame_sig: Optional[np.ndarray] = None
    unchanged_ticks = 0
    step_idx = 0

    while time.monotonic() < deadline:
        _check_abort()
        frame = capturer.grab_window(win)
        if frame is None:
            break

        # Check confirm modal first
        crop_c, ox_c, oy_c = _crop_roi(frame, roi_confirm)
        hits_c = ocr.find_keywords(crop_c, confirm_kws, upscale=1.3)
        if hits_c:
            h0 = hits_c[0]
            sx = win.left + ox_c + h0.x + h0.w // 2
            sy = win.top + oy_c + h0.y + h0.h // 2
            print(f"[story_burst] click confirm '{h0.text}' at ({sx},{sy})")
            click_screen(sx, sy, hold_ms=40, jitter=True, restore_cursor=False)
            unchanged_ticks = 0
            _sleep_abortable(350)
            continue

        # Check top-right Skip button
        crop_s, ox_s, oy_s = _crop_roi(frame, roi_skip)
        hits_s = ocr.find_keywords(crop_s, skip_kws, upscale=1.4)
        if hits_s:
            h0 = hits_s[0]
            sx = win.left + ox_s + h0.x + h0.w // 2
            sy = win.top + oy_s + h0.y + h0.h // 2
            print(f"[story_burst] click skip '{h0.text}' at ({sx},{sy})")
            click_screen(sx, sy, hold_ms=45, jitter=True, restore_cursor=False)
            unchanged_ticks = 0
            _sleep_abortable(350)
            continue

        # Frame-diff early exit if screen stops changing after several presses
        small = cv2.resize(frame, (160, 90), interpolation=cv2.INTER_AREA)
        if last_frame_sig is not None:
            diff = float(np.mean(cv2.absdiff(small, last_frame_sig)))
            if diff < 1.2:
                unchanged_ticks += 1
            else:
                unchanged_ticks = 0
        last_frame_sig = small
        if unchanged_ticks >= 6 and step_idx >= 6:
            print("[story_burst] screen unchanged, ending burst early")
            break

        key = "space" if (step_idx % 2 == 0) else "f"
        send_key(key, hold_ms=35, jitter=True)
        step_idx += 1
        _sleep_abortable(320)


def _run_combat_burst(sec: float) -> None:
    deadline = time.monotonic() + max(0.5, float(sec))
    while time.monotonic() < deadline:
        _check_abort()
        for _ in range(4):
            if time.monotonic() >= deadline:
                break
            _mouse_click_here("left", hold_ms=35)
            _sleep_abortable(110)
        if time.monotonic() >= deadline:
            break
        send_key("e", hold_ms=45)
        _sleep_abortable(180)
        for _ in range(3):
            if time.monotonic() >= deadline:
                break
            _mouse_click_here("left", hold_ms=35)
            _sleep_abortable(110)
        if time.monotonic() >= deadline:
            break
        send_key("q", hold_ms=45)
        _sleep_abortable(180)
        if time.monotonic() >= deadline:
            break
        _mouse_click_here("right", hold_ms=45)
        _sleep_abortable(180)


def _load_actions(spec: str) -> List[Dict[str, Any]]:
    if spec.startswith("@"):
        with open(spec[1:], "r", encoding="utf-8") as f:
            data = json.load(f)
    else:
        data = json.loads(spec)
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise ValueError("Actions JSON must be a list of action objects.")
    return data


def cmd_act(args: argparse.Namespace) -> int:
    try:
        _check_abort()
    except KeyboardInterrupt as e:
        print(str(e))
        return 10

    try:
        actions = _load_actions(args.actions)
    except Exception as e:
        print(f"ERROR: invalid actions JSON: {e}")
        return 1

    win, kind = _find_target_window(include_launcher=args.include_launcher)
    if win is None:
        print("ERROR: Target window not found.")
        return 2

    focus_window(win.hwnd)
    time.sleep(0.12)
    refreshed, _ = _find_target_window(include_launcher=args.include_launcher)
    if refreshed is not None:
        win = refreshed

    capturer = ScreenCapturer()
    ocr = WinOcrEngine()
    try:
        for idx, act in enumerate(actions):
            _check_abort()
            op = str(act.get("op", "")).lower().strip()
            if op == "click":
                rx = float(act["rx"])
                ry = float(act["ry"])
                btn = str(act.get("button", "left"))
                hold_ms = int(act.get("hold_ms", 40))
                use_alt = bool(act.get("alt", False))
                sx, sy = win.rel_to_screen(rx, ry)
                print(f"[act #{idx}] click({btn}, alt={use_alt}) rel=({rx:.3f},{ry:.3f}) -> ({sx},{sy})")
                if use_alt:
                    click_screen_with_alt(sx, sy, button=btn, hold_ms=hold_ms, jitter=True)
                else:
                    click_screen(sx, sy, button=btn, hold_ms=hold_ms, jitter=True, restore_cursor=False)

            elif op == "key":
                key = str(act["key"])
                hold_ms = int(act.get("hold_ms", 45))
                repeat = int(act.get("repeat", 1))
                gap_ms = int(act.get("gap_ms", 120))
                print(f"[act #{idx}] key({key!r}, repeat={repeat}, hold_ms={hold_ms})")
                for r in range(repeat):
                    _check_abort()
                    if not send_key(key, hold_ms=hold_ms, jitter=True):
                        print(f"WARN: unknown key {key!r}")
                    if r + 1 < repeat:
                        _sleep_abortable(gap_ms)

            elif op == "hold_key":
                key = str(act["key"])
                ms = int(act.get("ms", 1000))
                also = [str(k) for k in act.get("also", [])]
                all_keys = [key] + also
                vks: List[int] = []
                for k in all_keys:
                    vk = resolve_vk(k)
                    if vk is not None:
                        vks.append(vk)
                print(f"[act #{idx}] hold_key({all_keys}, ms={ms})")
                try:
                    for vk in vks:
                        _key_down_scancode(vk)
                        time.sleep(0.015)
                    _sleep_abortable(ms)
                finally:
                    for vk in reversed(vks):
                        _key_up_scancode(vk)
                        time.sleep(0.01)

            elif op == "mouse_turn":
                dx = int(act.get("dx", 0))
                dy = int(act.get("dy", 0))
                steps = int(act.get("steps", 12))
                duration_ms = int(act.get("duration_ms", 220))
                print(f"[act #{idx}] mouse_turn(dx={dx}, dy={dy}, steps={steps}, ms={duration_ms})")
                _mouse_turn(dx, dy, steps=steps, duration_ms=duration_ms)

            elif op == "drag":
                sx1, sy1 = win.rel_to_screen(float(act["rx1"]), float(act["ry1"]))
                sx2, sy2 = win.rel_to_screen(float(act["rx2"]), float(act["ry2"]))
                ms = int(act.get("ms", 300))
                btn = str(act.get("button", "left"))
                print(f"[act #{idx}] drag ({sx1},{sy1}) -> ({sx2},{sy2}) ms={ms}")
                drag_screen(sx1, sy1, sx2, sy2, duration_ms=ms, button=btn)

            elif op == "scroll":
                delta = int(act.get("delta", -4))
                rx = float(act.get("rx", 0.5))
                ry = float(act.get("ry", 0.5))
                sx, sy = win.rel_to_screen(rx, ry)
                print(f"[act #{idx}] scroll(delta={delta}) at ({sx},{sy})")
                scroll_wheel(delta, x=sx, y=sy)

            elif op == "wait":
                ms = int(act.get("ms", 500))
                print(f"[act #{idx}] wait({ms}ms)")
                _sleep_abortable(ms)

            elif op == "story_burst":
                max_sec = float(act.get("max_sec", 10.0))
                print(f"[act #{idx}] story_burst(max_sec={max_sec})")
                _run_story_burst(win, capturer, ocr, max_sec=max_sec)

            elif op == "combat_burst":
                sec = float(act.get("sec", 3.5))
                print(f"[act #{idx}] combat_burst(sec={sec})")
                _run_combat_burst(sec=sec)

            else:
                print(f"ERROR: unknown op {op!r} at index {idx}")
                return 1

        _sleep_abortable(args.post_wait)
        # Re-locate window in case click started/resized window
        win_after, kind_after = _find_target_window(include_launcher=args.include_launcher)
        if win_after is None:
            print("WARN: window disappeared after actions.")
            return 0
        print(f"[post-capture] kind={kind_after} rect=({win_after.left},{win_after.top},{win_after.width}x{win_after.height})")
        _capture_and_report(win_after, args.out, grid=True, use_ocr=True, capturer=capturer, ocr=ocr)
        return 0
    except KeyboardInterrupt as e:
        print(str(e))
        return 10
    finally:
        ocr.close()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Silver Palace low-resource & VLM agent controller")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_prof = sub.add_parser("profile", help="Manage ultra-low graphics/resource ini profile")
    p_prof.add_argument("action", choices=["low", "restore", "status"])
    p_prof.add_argument("--readonly", action="store_true", help="Mark ini files read-only")
    p_prof.add_argument("--safe-engine", action="store_true", help="Use conservative minimal Engine.ini")

    p_launch = sub.add_parser("launch", help="Launch game client or launcher")
    p_launch.add_argument("--launcher", action="store_true", help="Launch Launcher.exe instead of client")
    p_launch.add_argument("--wait", action="store_true", help="Stay alive while target processes run")

    p_stat = sub.add_parser("status", help="Inspect window, process memory, GPU usage, optional throttle")
    p_stat.add_argument("--throttle", action="store_true", help="Set BelowNormal priority + CPU affinity")
    p_stat.add_argument("--cores", type=int, default=4, help="Number of logical CPU cores for affinity")

    p_cap = sub.add_parser("capture", help="Capture game/launcher window with optional grid & OCR")
    p_cap.add_argument("--out", default=DEFAULT_FRAME_OUT)
    p_cap.add_argument("--grid", action=argparse.BooleanOptionalAction, default=True)
    p_cap.add_argument("--ocr", action=argparse.BooleanOptionalAction, default=True)
    p_cap.add_argument("--focus", action="store_true")
    p_cap.add_argument("--include-launcher", action="store_true")

    p_act = sub.add_parser("act", help="Execute JSON action list and capture post-action screenshot")
    p_act.add_argument("actions", help="JSON action array or @filepath")
    p_act.add_argument("--out", default=DEFAULT_FRAME_OUT)
    p_act.add_argument("--post-wait", type=int, default=450)
    p_act.add_argument("--include-launcher", action="store_true")

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.cmd == "profile":
        return cmd_profile(args)
    if args.cmd == "launch":
        return cmd_launch(args)
    if args.cmd == "status":
        return cmd_status(args)
    if args.cmd == "capture":
        return cmd_capture(args)
    if args.cmd == "act":
        return cmd_act(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
