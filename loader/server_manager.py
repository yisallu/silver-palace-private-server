#!/usr/bin/env python3
"""
Silent Background Server Manager for Silver Palace (1.0.1.x) Local Private Server.

Manages all 4 local server components with ZERO extra console/terminal windows:
  1. roze-sdk-server.exe   (127.0.0.1:30001)
  2. roze-dir-server.exe   (127.0.0.1:30002)
  3. roze-scene-server.exe (127.0.0.1:30003)
  4. roze_bridge.py        (127.0.0.1:30004 HTTP + 127.0.0.1:30005 TCP/UDP silver-gate-v1)

Usage:
  python server_manager.py start [--foreground]
  python server_manager.py stop
  python server_manager.py restart
  python server_manager.py status [--json]
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wintypes
import json
import os
import socket
import struct
import subprocess
import sys
import time
import urllib.request
from typing import Dict, List, Optional, Tuple

ROZE_DIR = os.path.dirname(os.path.abspath(__file__))
SERVER_DIR = r"D:\SilverPalace\SilverPalaceServerV1"
STORE_DIR = os.path.join(SERVER_DIR, "store_v1")
LOG_DIR = os.path.join(ROZE_DIR, "logs")
PAK_KEYS_FILE = os.path.join(ROZE_DIR, "pak_keys.json")
VERSION_RES_FILE = os.path.join(SERVER_DIR, "queryversionres.json")
BRIDGE_SCRIPT = os.path.join(ROZE_DIR, "roze_bridge.py")

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
# Win32 process creation flags for completely silent, console-less background daemons:
# - CREATE_NO_WINDOW prevents any console window from appearing for console EXEs
#   (roze-sdk/dir/scene-server.exe, python.exe).
# - CREATE_NEW_PROCESS_GROUP isolates Ctrl+C / console close events from the launcher.
# - CREATE_BREAKAWAY_FROM_JOB (0x01000000) is attempted first so spawned daemons survive
#   even if invoked from an automation shell / job object; if the job forbids breakaway
#   (ERROR_ACCESS_DENIED), we cleanly retry without it.
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
SILENT_CREATION_FLAGS = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP


def _find_pythonw() -> str:
    """Return pythonw.exe next to sys.executable if available, else sys.executable."""
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    cand = os.path.join(exe_dir, "pythonw.exe")
    if os.path.isfile(cand):
        return cand
    return sys.executable


def _build_services() -> List[Dict]:
    pythonw = _find_pythonw()
    return [
        {
            "name": "sdk",
            "label": "RozeV1 SDK Server (:30001)",
            "match_exe": "roze-sdk-server.exe",
            "match_cmd": None,
            "cwd": SERVER_DIR,
            "cmd": [
                os.path.join(SERVER_DIR, "roze-sdk-server.exe"),
                "--listen-address",
                "127.0.0.1:30001",
                "--store-dir",
                STORE_DIR,
                "--version-res",
                VERSION_RES_FILE,
                "--concurrency",
                "64",
            ],
            "log": os.path.join(LOG_DIR, "sdk_server.log"),
            "tcp_ports": [30001],
            "udp_ports": [],
        },
        {
            "name": "dir",
            "label": "RozeV1 DIR Server (:30002)",
            "match_exe": "roze-dir-server.exe",
            "match_cmd": None,
            "cwd": SERVER_DIR,
            "cmd": [
                os.path.join(SERVER_DIR, "roze-dir-server.exe"),
                "--listen-address",
                "127.0.0.1:30002",
                "--scene-server-address",
                "127.0.0.1:30003",
                "--default-branch",
                "1.0.1.11",
                "--world-id",
                "976",
                "--concurrency",
                "64",
            ],
            "log": os.path.join(LOG_DIR, "dir_server.log"),
            "tcp_ports": [30002],
            "udp_ports": [],
        },
        {
            "name": "scene",
            "label": "RozeV1 Scene Server (:30003)",
            "match_exe": "roze-scene-server.exe",
            "match_cmd": None,
            "cwd": SERVER_DIR,
            "cmd": [
                os.path.join(SERVER_DIR, "roze-scene-server.exe"),
                "--listen-address",
                "127.0.0.1:30003",
                "--store-dir",
                STORE_DIR,
                "--world-id",
                "976",
                "--pak-keys",
                PAK_KEYS_FILE,
                "--concurrency",
                "64",
            ],
            "log": os.path.join(LOG_DIR, "scene_server.log"),
            "tcp_ports": [30003],
            "udp_ports": [],
        },
        {
            "name": "bridge",
            "label": "RozeV1 Gateway Bridge (:30004 HTTP + :30005 Gate)",
            "match_exe": None,
            "match_cmd": "roze_bridge.py",
            "cwd": ROZE_DIR,
            "cmd": [
                pythonw,
                BRIDGE_SCRIPT,
                "--host",
                "127.0.0.1",
                "--port",
                "30004",
                "--gate-port",
                "30005",
                "--scene-host",
                "127.0.0.1",
                "--scene-port",
                "30003",
            ],
            "log": os.path.join(LOG_DIR, "bridge_stdout.log"),
            "tcp_ports": [30004, 30005],
            "udp_ports": [30005],
        },
    ]


def _run_hidden(cmd: List[str], timeout: float = 10.0) -> str:
    res = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
    )
    return res.stdout or ""


def list_roze_processes() -> Dict[str, List[Dict]]:
    """Query ONLY the 4 Roze server processes via CIM (single fast PowerShell call)."""
    ps = (
        "Get-CimInstance Win32_Process | Where-Object { "
        "$_.Name -in @('roze-sdk-server.exe','roze-dir-server.exe','roze-scene-server.exe') "
        "-or ($_.Name -in @('python.exe','pythonw.exe') -and $_.CommandLine -match 'roze_bridge\\.py') "
        "} | Select-Object ProcessId, Name, CommandLine | ConvertTo-Json -Compress"
    )
    out = _run_hidden(["powershell", "-NoProfile", "-Command", ps]).strip()
    found: Dict[str, List[Dict]] = {"sdk": [], "dir": [], "scene": [], "bridge": []}
    if not out:
        return found
    try:
        items = json.loads(out)
    except json.JSONDecodeError:
        return found
    if isinstance(items, dict):
        items = [items]
    for it in items:
        pid = int(it.get("ProcessId", 0))
        name = (it.get("Name") or "").lower()
        cmdline = it.get("CommandLine") or ""
        if name == "roze-sdk-server.exe":
            found["sdk"].append({"pid": pid, "name": name, "cmdline": cmdline})
        elif name == "roze-dir-server.exe":
            found["dir"].append({"pid": pid, "name": name, "cmdline": cmdline})
        elif name == "roze-scene-server.exe":
            found["scene"].append({"pid": pid, "name": name, "cmdline": cmdline})
        elif name in ("python.exe", "pythonw.exe") and "roze_bridge.py" in cmdline.lower():
            found["bridge"].append({"pid": pid, "name": name, "cmdline": cmdline})
    return found


def get_listening_ports() -> Tuple[Dict[int, int], Dict[int, int]]:
    """Return ({tcp_port: pid}, {udp_port: pid}) via Win32 iphlpapi tables (zero subprocesses).

    Uses GetExtendedTcpTable(TCP_TABLE_OWNER_PID_LISTENER) and
    GetExtendedUdpTable(UDP_TABLE_OWNER_PID) so we detect all bound listeners passively
    without ever opening a TCP probe to :30003 (roze-scene-server.exe exits on empty probes!)
    and without depending on locale/state-string formatting in `netstat`.
    """
    iphlpapi = ctypes.windll.iphlpapi
    AF_INET = 2
    TCP_TABLE_OWNER_PID_LISTENER = 3
    UDP_TABLE_OWNER_PID = 1
    ERROR_INSUFFICIENT_BUFFER = 122

    tcp_map: Dict[int, int] = {}
    udp_map: Dict[int, int] = {}

    # Query IPv4 TCP listening sockets
    size = wintypes.DWORD(0)
    rc = iphlpapi.GetExtendedTcpTable(
        None, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0
    )
    if rc in (0, ERROR_INSUFFICIENT_BUFFER) and size.value >= 4:
        buf = ctypes.create_string_buffer(size.value)
        rc = iphlpapi.GetExtendedTcpTable(
            buf, ctypes.byref(size), False, AF_INET, TCP_TABLE_OWNER_PID_LISTENER, 0
        )
        if rc == 0:
            raw = buf.raw
            num = struct.unpack_from("<I", raw, 0)[0]
            for i in range(num):
                off = 4 + i * 24
                if off + 24 > len(raw):
                    break
                _, _, lport, _, _, pid = struct.unpack_from("<IIIIII", raw, off)
                port = socket.ntohs(lport & 0xFFFF)
                if port in (30001, 30002, 30003, 30004, 30005):
                    tcp_map[port] = pid

    # Query IPv4 UDP endpoints
    size = wintypes.DWORD(0)
    rc = iphlpapi.GetExtendedUdpTable(
        None, ctypes.byref(size), False, AF_INET, UDP_TABLE_OWNER_PID, 0
    )
    if rc in (0, ERROR_INSUFFICIENT_BUFFER) and size.value >= 4:
        buf = ctypes.create_string_buffer(size.value)
        rc = iphlpapi.GetExtendedUdpTable(
            buf, ctypes.byref(size), False, AF_INET, UDP_TABLE_OWNER_PID, 0
        )
        if rc == 0:
            raw = buf.raw
            num = struct.unpack_from("<I", raw, 0)[0]
            for i in range(num):
                off = 4 + i * 12
                if off + 12 > len(raw):
                    break
                _, lport, pid = struct.unpack_from("<III", raw, off)
                port = socket.ntohs(lport & 0xFFFF)
                if port == 30005:
                    udp_map[port] = pid

    return tcp_map, udp_map


def check_bridge_http_status(timeout: float = 1.5) -> Optional[Dict]:
    """Query http://127.0.0.1:30004/status safely (never touches :30003)."""
    try:
        req = urllib.request.Request("http://127.0.0.1:30004/status")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    return None


def _kill_pid(pid: int) -> bool:
    """Terminate a single PID cleanly using Win32 TerminateProcess (no console popup)."""
    if pid <= 0 or pid == os.getpid():
        return False
    PROCESS_TERMINATE = 0x0001
    handle = ctypes.windll.kernel32.OpenProcess(PROCESS_TERMINATE, False, pid)
    if not handle:
        return False
    try:
        ok = ctypes.windll.kernel32.TerminateProcess(handle, 0)
        return bool(ok)
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _rotate_and_open_log(path: str):
    """Truncate log if > 5 MiB (keeping a .prev backup), then open in append/write mode."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        if os.path.exists(path) and os.path.getsize(path) > 5 * 1024 * 1024:
            prev = path + ".prev"
            if os.path.exists(prev):
                os.remove(prev)
            os.replace(path, prev)
    except OSError:
        pass
    f = open(path, "a", encoding="utf-8", errors="replace")
    f.write(f"\n=== [{time.strftime('%Y-%m-%d %H:%M:%S')}] Starting service ===\n")
    f.flush()
    return f


def _spawn_silent(svc: Dict) -> int:
    """Spawn a single service silently in background with zero console window."""
    if not os.path.isfile(svc["cmd"][0]):
        raise FileNotFoundError(f"Executable not found: {svc['cmd'][0]}")
    os.makedirs(STORE_DIR, exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)

    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0  # SW_HIDE

    log_fh = _rotate_and_open_log(svc["log"])
    try:
        try:
            proc = subprocess.Popen(
                svc["cmd"],
                cwd=svc["cwd"],
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                creationflags=SILENT_CREATION_FLAGS | CREATE_BREAKAWAY_FROM_JOB,
                startupinfo=si,
                close_fds=True,
            )
        except OSError:
            proc = subprocess.Popen(
                svc["cmd"],
                cwd=svc["cwd"],
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                creationflags=SILENT_CREATION_FLAGS,
                startupinfo=si,
                close_fds=True,
            )
        return proc.pid
    finally:
        log_fh.close()


def cmd_stop(quiet: bool = False) -> int:
    procs = list_roze_processes()
    stopped = []
    for svc_name in ("bridge", "scene", "dir", "sdk"):
        for item in procs[svc_name]:
            pid = item["pid"]
            if _kill_pid(pid):
                stopped.append(f"{svc_name}(PID={pid})")
    if stopped:
        # Wait up to 3s for processes to exit cleanly
        deadline = time.time() + 3.0
        while time.time() < deadline:
            rem = list_roze_processes()
            if not any(rem.values()):
                break
            time.sleep(0.2)
    if not quiet:
        if stopped:
            print(f"[RozeManager] Stopped: {', '.join(stopped)}")
        else:
            print("[RozeManager] No running Roze private-server processes found.")
    return 0


def cmd_start(foreground: bool = False) -> int:
    services = _build_services()
    if foreground:
        return _run_foreground(services)

    procs = list_roze_processes()
    tcp_map, udp_map = get_listening_ports()

    started = []
    already_running = []
    for svc in services:
        name = svc["name"]
        existing = procs.get(name, [])
        if existing:
            # Verify bridge has :30005 gate port bound (in case an old pre-gate bridge is running)
            if name == "bridge" and 30005 not in tcp_map:
                for it in existing:
                    _kill_pid(it["pid"])
                time.sleep(0.3)
            else:
                pids = ",".join(str(x["pid"]) for x in existing)
                already_running.append(f"{name}(PID={pids})")
                continue
        pid = _spawn_silent(svc)
        started.append(f"{name}(PID={pid})")

    # Wait up to 6 seconds for all 5 TCP ports (30001..30005) + UDP 30005 + /status
    deadline = time.time() + 6.0
    all_ready = False
    bridge_st = None
    while time.time() < deadline:
        tcp_map, udp_map = get_listening_ports()
        needed_tcp = all(p in tcp_map for p in (30001, 30002, 30003, 30004, 30005))
        needed_udp = 30005 in udp_map
        if needed_tcp and needed_udp:
            bridge_st = check_bridge_http_status(timeout=1.0)
            if bridge_st is not None:
                all_ready = True
                break
        time.sleep(0.25)

    procs_after = list_roze_processes()
    if already_running:
        print(f"[RozeManager] Already running: {', '.join(already_running)}")
    if started:
        print(f"[RozeManager] Started silently in background: {', '.join(started)}")

    missing = []
    for svc in services:
        if not procs_after.get(svc["name"]):
            missing.append(svc["name"])
        for tp in svc["tcp_ports"]:
            if tp not in tcp_map:
                missing.append(f"TCP:{tp}")
        for up in svc["udp_ports"]:
            if up not in udp_map:
                missing.append(f"UDP:{up}")

    if all_ready and not missing:
        keys = bridge_st.get("world_pak_keys", 0) if bridge_st else 0
        print(
            f"[RozeManager] All 4 services healthy in background "
            f"(TCP :30001-:30005 + UDP :30005, pak_keys={keys}). Logs: {LOG_DIR}"
        )
        return 0

    print(f"[RozeManager] WARNING: Some services/ports not ready yet: {missing}", file=sys.stderr)
    return 1


def _run_foreground(services: List[Dict]) -> int:
    """Optional single-window foreground mode for debugging (merges all 4 outputs)."""
    import threading

    cmd_stop(quiet=True)
    os.makedirs(STORE_DIR, exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)

    children: List[Tuple[str, subprocess.Popen]] = []

    def _pump(tag: str, stream, log_path: str):
        with open(log_path, "a", encoding="utf-8", errors="replace") as lf:
            for line in iter(stream.readline, ""):
                lf.write(line)
                lf.flush()
                print(f"[{tag}] {line}", end="", flush=True)

    try:
        for svc in services:
            # In foreground mode use python.exe for bridge so stdout is unbuffered/visible
            cmd = list(svc["cmd"])
            if svc["name"] == "bridge" and cmd[0].lower().endswith("pythonw.exe"):
                cmd[0] = sys.executable
            p = subprocess.Popen(
                cmd,
                cwd=svc["cwd"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=CREATE_NO_WINDOW,
            )
            children.append((svc["name"], p))
            threading.Thread(
                target=_pump, args=(svc["name"], p.stdout, svc["log"]), daemon=True
            ).start()
        print("[RozeManager] Running all 4 services in single foreground console (Ctrl+C to stop)...")
        while True:
            time.sleep(1.0)
            for name, p in children:
                rc = p.poll()
                if rc is not None:
                    print(f"[RozeManager] Service '{name}' exited with code {rc}", file=sys.stderr)
                    return rc or 1
    except KeyboardInterrupt:
        print("\n[RozeManager] Stopping foreground services...")
    finally:
        for _, p in reversed(children):
            if p.poll() is None:
                p.terminate()
        for _, p in reversed(children):
            try:
                p.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                p.kill()
    return 0


def cmd_status(as_json: bool = False) -> int:
    procs = list_roze_processes()
    tcp_map, udp_map = get_listening_ports()
    bridge_st = check_bridge_http_status(timeout=1.5)

    summary = {
        "services": {
            name: {
                "running": len(items) > 0,
                "pids": [x["pid"] for x in items],
            }
            for name, items in procs.items()
        },
        "tcp_listening": {str(p): tcp_map.get(p) for p in (30001, 30002, 30003, 30004, 30005)},
        "udp_listening": {"30005": udp_map.get(30005)},
        "bridge_http_ok": bridge_st is not None,
        "world_pak_keys": bridge_st.get("world_pak_keys", 0) if bridge_st else 0,
        "logs_dir": LOG_DIR,
    }
    all_ok = (
        all(v["running"] for v in summary["services"].values())
        and all(v is not None for v in summary["tcp_listening"].values())
        and summary["udp_listening"]["30005"] is not None
        and summary["bridge_http_ok"]
    )
    summary["all_healthy"] = all_ok

    if as_json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print("=== Silver Palace Local Private Server Status ===")
        for name in ("sdk", "dir", "scene", "bridge"):
            st = summary["services"][name]
            state = f"RUNNING (PID={st['pids']})" if st["running"] else "STOPPED"
            print(f"  {name:7s}: {state}")
        print(
            "  TCP    : "
            + ", ".join(
                f":{p}={'OK(PID=' + str(pid) + ')' if pid else 'CLOSED'}"
                for p, pid in ((int(k), v) for k, v in summary["tcp_listening"].items())
            )
        )
        u_pid = summary["udp_listening"]["30005"]
        print(f"  UDP    : :30005={'OK(PID=' + str(u_pid) + ')' if u_pid else 'CLOSED'}")
        print(
            f"  Bridge : http://127.0.0.1:30004/status -> "
            f"{'OK (pak_keys=' + str(summary['world_pak_keys']) + ')' if summary['bridge_http_ok'] else 'UNREACHABLE'}"
        )
    return 0 if all_ok else 1


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Silent background process manager for Silver Palace Roze V1 local servers."
    )
    ap.add_argument("action", choices=["start", "stop", "restart", "status"])
    ap.add_argument(
        "--foreground",
        action="store_true",
        help="Run all 4 services merged in the current single console window (for debugging)",
    )
    ap.add_argument("--json", action="store_true", help="Output status as JSON")
    args = ap.parse_args()

    if args.action == "start":
        return cmd_start(foreground=args.foreground)
    if args.action == "stop":
        return cmd_stop()
    if args.action == "restart":
        cmd_stop()
        time.sleep(0.3)
        return cmd_start(foreground=args.foreground)
    if args.action == "status":
        return cmd_status(as_json=args.json)
    return 1


if __name__ == "__main__":
    sys.exit(main())
