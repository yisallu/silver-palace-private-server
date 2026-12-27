"""直接启动《白银之城》客户端，跳过启动器。

用法:
    python run_sp_direct.py            # 直接拉起客户端（不经启动器），主窗口出现后移到虚拟屏
    python run_sp_direct.py --key XXX  # 手动指定 -Key
    python run_sp_direct.py --no-move  # 只启动，不移动窗口

说明:
    - 客户端需要启动器传入的 -Key=... 参数，这里复用之前抓到的 -Key。
    - 入口会以管理员身份重新拉起自己 (--supervise)，守护进程用 Popen 启动客户端，
      等主窗口 (UnrealWindow, >=900x600) 出现后 SetWindowPos 到虚拟屏 (2560,0)-(4480,1080) 居中，
      并一直守着到游戏退出，日志写 _shots/direct_launch.log。
"""
import argparse
import ctypes
import os
import subprocess
import sys
import threading
import time

GAME_EXE = r"D:\SilverPalaceLauncherGlobal\Silver Palace\SilverPalace\Binaries\Win64\SilverPalaceClient-Win64-Shipping.exe"
GAME_DIR = os.path.dirname(GAME_EXE)
DEFAULT_KEY = "yWBbJkCm0QZLR6m09F+E4gD7aCv/Ltz+UWA5nj93P6NJNdhKlhM3TMnRcXRlTQms"
VD_WIN_X, VD_WIN_Y, VD_WIN_W, VD_WIN_H = 2869, 95, 1302, 856
HELPER_DIR = os.path.dirname(os.path.abspath(__file__))
SHOTS = os.path.join(HELPER_DIR, "_shots")
LOG_PATH = os.path.join(SHOTS, "direct_launch.log")


def log(msg):
    line = time.strftime("%H:%M:%S ") + str(msg)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
    print(line, flush=True)


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def find_windows_for_pid(pid):
    import win32gui
    import win32process
    hits = []

    def cb(h, _):
        try:
            if win32gui.GetClassName(h) == "UnrealWindow":
                _, wpid = win32process.GetWindowThreadProcessId(h)
                if wpid == pid:
                    hits.append(h)
        except Exception:
            pass

    win32gui.EnumWindows(cb, None)
    return hits


def supervise(args):
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    import win32con
    import win32gui

    try:
        open(LOG_PATH, "w", encoding="utf-8").close()
    except Exception:
        pass

    cmdline = [GAME_EXE, "SilverPalace", f"-Key={args.key}", "-ClickId=", "--enable-metrics", "--log-level=info"]
    log("supervise start, launching client")
    log("cmdline: " + " ".join(cmdline))
    p = subprocess.Popen(cmdline, cwd=GAME_DIR, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    log(f"client pid={p.pid}")

    # drain stdout so the child never blocks on a full pipe
    def drain():
        try:
            for _ in p.stdout:
                pass
        except Exception:
            pass
    threading.Thread(target=drain, daemon=True).start()

    moved = False
    t0 = time.time()
    last_report = 0.0
    while True:
        rc = p.poll()
        if rc is not None:
            log(f"client exited rc={rc} after {time.time()-t0:.1f}s")
            break
        el = time.time() - t0
        if not moved:
            for h in find_windows_for_pid(p.pid):
                try:
                    l, t, r, b = win32gui.GetWindowRect(h)
                    w, hh = r - l, b - t
                    if w >= 900 and hh >= 600:
                        if args.no_move:
                            log(f"main window hwnd={h} rect=({l},{t},{r},{b}) (no-move)")
                        else:
                            for _ in range(4):
                                win32gui.SetWindowPos(h, win32con.HWND_TOP, VD_WIN_X, VD_WIN_Y, VD_WIN_W, VD_WIN_H,
                                                      win32con.SWP_SHOWWINDOW | win32con.SWP_FRAMECHANGED)
                                time.sleep(0.4)
                                l2, t2, r2, b2 = win32gui.GetWindowRect(h)
                                if (l2, t2) == (VD_WIN_X, VD_WIN_Y):
                                    break
                            log(f"main window hwnd={h} moved -> rect=({l2},{t2},{r2},{b2})")
                        moved = True
                        break
                except Exception:
                    continue
        if el - last_report >= 15:
            last_report = el
            log(f"client alive +{el:.0f}s (moved={moved})")
        time.sleep(1.0)
    log("supervise end")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--key", default=DEFAULT_KEY)
    ap.add_argument("--no-move", action="store_true")
    ap.add_argument("--supervise", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()

    if not is_admin():
        params = f'"{os.path.abspath(__file__)}" --supervise --key={args.key}' + (" --no-move" if args.no_move else "")
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, HELPER_DIR, 0)
        print("re-launched elevated supervisor, rc =", rc)
        return 0 if rc > 32 else 3
    supervise(args)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        import traceback
        msg = traceback.format_exc()
        print(msg, flush=True)
        try:
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write("ERROR: " + msg + "\n")
        except Exception:
            pass
        sys.exit(1)
