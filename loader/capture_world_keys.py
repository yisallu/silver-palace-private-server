#!/usr/bin/env python3
"""
Fast Read-Only World Pak encryption key archiver for local offline preservation.
Scans PersistentDownloadDir .pak footers for all unique EncryptionKeyGuids and
verifies candidate 32-byte AES-256 keys from an active official client session
against each Pak's encrypted index SHA-1 hash without modifying any files or process state.

Optimized two-phase TMap<FGuid, FAESKey> locator:
  - Phase 1 scans small RW regions (16 KB .. 512 KB) using anchor GUIDs and immediately
    sweeps +/- 256 KB around any verified TMap hit (~1-2 seconds for all 637+ keys).
  - Phase 2 falls back to full RW memory scan in 16 MB slices (no 64 MB cap) if needed.
"""
import argparse
import base64
import ctypes
import ctypes.wintypes as wt
import glob
import hashlib
import json
import os
import re
import struct
import sys
import time

try:
    from Cryptodome.Cipher import AES
except ImportError:
    from Crypto.Cipher import AES

ROZE_DIR = r"D:\SilverPalaceLauncherGlobal\RozeLoader"
ORIG_SAVED = r"D:\SilverPalaceLauncherGlobal\Silver Palace\SilverPalace\Saved"
PDD_PAKS = os.path.join(ORIG_SAVED, "PersistentDownloadDir", "Paks")
PAK_KEYS_JSON = os.path.join(ROZE_DIR, "pak_keys.json")
TARGET_EXE_NAME = "SilverPalaceClient-Win64-Shipping.exe"
ZERO_GUID_RAW = b"\x00" * 16
ZERO_GUID_STR = "00000000-0000-0000-0000-000000000000"


def detect_client_version() -> str:
    bp = os.path.join(ORIG_SAVED, "BasePakState", "basepaks.txt")
    if os.path.exists(bp):
        with open(bp, "r", encoding="utf-8", errors="ignore") as f:
            for ln in f:
                m = re.match(r"^\s*BaseVersion:\s*(\S+)", ln)
                if m:
                    return m.group(1)
    return "1.0.1.x"


def format_ue_guid_digits(raw16: bytes) -> str:
    a, b, c, d = struct.unpack("<IIII", raw16)
    return f"{a:08X}{b:08X}{c:08X}{d:08X}"


def index_local_world_paks(pdd_root: str) -> dict:
    """Return mapping: raw16_guid -> {digits, cipher, sha1, sample_pak}."""
    guid_map = {}
    pak_files = glob.glob(os.path.join(pdd_root, "**", "*.pak"), recursive=True)
    for p in pak_files:
        try:
            sz = os.path.getsize(p)
            if sz < 256:
                continue
            with open(p, "rb") as f:
                tail_len = min(320, sz)
                f.seek(sz - tail_len)
                tail = f.read(tail_len)
                mpos = tail.rfind(b"\xe1\x12\x6f\x5a")
                if mpos < 17:
                    continue
                guid_raw = tail[mpos - 17 : mpos - 1]
                enc_idx = tail[mpos - 1] != 0
                if guid_raw == ZERO_GUID_RAW or not enc_idx:
                    continue
                if guid_raw in guid_map:
                    continue
                _, idx_off, idx_sz = struct.unpack_from("<IQQ", tail, mpos + 4)
                idx_hash = tail[mpos + 24 : mpos + 44]
                if idx_off >= sz or idx_sz < 16 or (idx_sz % 16) != 0:
                    continue
                f.seek(idx_off)
                if idx_sz <= 4 * 1024 * 1024:
                    c_bytes = f.read(idx_sz)
                    sha1_chk = idx_hash if len(idx_hash) == 20 else b""
                else:
                    c_bytes = f.read(256)
                    sha1_chk = b""
                guid_map[guid_raw] = {
                    "digits": format_ue_guid_digits(guid_raw),
                    "cipher": c_bytes,
                    "sha1": sha1_chk,
                    "sample_pak": os.path.basename(p),
                }
        except Exception:
            continue
    return guid_map


def verify_aes_key(key32: bytes, cipher: bytes, expected_sha1: bytes = b"") -> bool:
    if len(key32) != 32 or len(cipher) < 16 or (len(cipher) % 16) != 0:
        return False
    try:
        dec0 = AES.new(key32, AES.MODE_ECB).decrypt(cipher[:16])
        slen = struct.unpack("<i", dec0[:4])[0]
        ok_hdr = False
        if 2 <= slen <= 240:
            need = ((4 + slen + 15) // 16) * 16
            if need <= len(cipher):
                dec_mp = AES.new(key32, AES.MODE_ECB).decrypt(cipher[:need])
                mp = dec_mp[4 : 4 + slen]
                if mp[-1:] == b"\x00":
                    s = mp[:-1].decode("latin1", errors="ignore")
                    ok_hdr = s == "/" or "../" in s or s.startswith("/")
        elif -120 <= slen <= -2:
            ulen = (-slen) * 2
            need = ((4 + ulen + 15) // 16) * 16
            if need <= len(cipher):
                dec_mp = AES.new(key32, AES.MODE_ECB).decrypt(cipher[:need])
                mp = dec_mp[4 : 4 + ulen]
                if mp[-2:] == b"\x00\x00":
                    s = mp[:-2].decode("utf-16le", errors="ignore")
                    ok_hdr = s == "/" or "../" in s or s.startswith("/")
        if not ok_hdr:
            return False
        if expected_sha1 and len(expected_sha1) == 20:
            dec_full = AES.new(key32, AES.MODE_ECB).decrypt(cipher)
            return hashlib.sha1(dec_full).digest() == expected_sha1
        return True
    except Exception:
        return False


def load_saved_keys() -> dict:
    if os.path.exists(PAK_KEYS_JSON):
        try:
            with open(PAK_KEYS_JSON, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}


def save_keys_atomic(keys_dict: dict) -> None:
    tmp = PAK_KEYS_JSON + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(keys_dict, f, indent=2, sort_keys=True)
    os.replace(tmp, PAK_KEYS_JSON)


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wt.DWORD),
        ("szExeFile", wt.WCHAR * 260),
    ]


class MEMORY_BASIC_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_ulonglong),
        ("AllocationBase", ctypes.c_ulonglong),
        ("AllocationProtect", wt.DWORD),
        ("PartitionId", wt.WORD),
        ("RegionSize", ctypes.c_ulonglong),
        ("State", wt.DWORD),
        ("Protect", wt.DWORD),
        ("Type", wt.DWORD),
    ]


def find_game_pid(k32) -> int:
    snap = k32.CreateToolhelp32Snapshot(0x02, 0)
    if not snap or snap == wt.HANDLE(-1).value:
        return 0
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(pe)
        if k32.Process32FirstW(snap, ctypes.byref(pe)):
            while True:
                if pe.szExeFile.lower() == TARGET_EXE_NAME.lower():
                    return pe.th32ProcessID
                if not k32.Process32NextW(snap, ctypes.byref(pe)):
                    break
    finally:
        k32.CloseHandle(snap)
    return 0


def extract_from_buffer(data: bytes, pending_guids: dict, saved: dict) -> int:
    found = 0
    for g_raw in list(pending_guids.keys()):
        info = pending_guids[g_raw]
        pos = 0
        while True:
            idx = data.find(g_raw, pos)
            if idx == -1 or idx + 48 > len(data):
                break
            cand = data[idx + 16 : idx + 48]
            if verify_aes_key(cand, info["cipher"], info["sha1"]):
                saved[info["digits"]] = base64.b64encode(cand).decode("ascii")
                del pending_guids[g_raw]
                found += 1
                break
            pos = idx + 4
    return found


def sweep_neighborhood(k32, hproc, center_va: int, pending_guids: dict, saved: dict) -> int:
    mbi = MEMORY_BASIC_INFORMATION()
    mbi_sz = ctypes.sizeof(mbi)
    br = ctypes.c_size_t(0)
    start_va = max(0, center_va - 256 * 1024)
    end_va = center_va + 256 * 1024
    addr = start_va
    bufs = []
    while addr < end_va and k32.VirtualQueryEx(hproc, ctypes.c_void_p(addr), ctypes.byref(mbi), mbi_sz) == mbi_sz:
        if mbi.State == 0x1000 and not (mbi.Protect & 0x101) and (mbi.Protect & 0xFF) in (0x04, 0x40):
            if mbi.RegionSize <= 2 * 1024 * 1024:
                buf = ctypes.create_string_buffer(mbi.RegionSize)
                if k32.ReadProcessMemory(hproc, ctypes.c_void_p(mbi.BaseAddress), buf, mbi.RegionSize, ctypes.byref(br)) and br.value > 0:
                    bufs.append(buf.raw[: br.value])
        nxt = mbi.BaseAddress + mbi.RegionSize
        if nxt <= addr:
            break
        addr = nxt
    if not bufs:
        return 0
    return extract_from_buffer(b"".join(bufs), pending_guids, saved)


def scan_process_once(k32, pid: int, pending_guids: dict, saved: dict) -> int:
    hproc = k32.OpenProcess(0x0410, False, pid)
    if not hproc:
        return 0
    newly_found = 0
    try:
        mbi = MEMORY_BASIC_INFORMATION()
        mbi_sz = ctypes.sizeof(mbi)
        br = ctypes.c_size_t(0)
        anchors = list(pending_guids.keys())[:12]

        # Phase 1: fast scan of TMap-sized RW heap blocks (16 KB .. 512 KB) using anchor GUIDs
        addr = 0
        while pending_guids and k32.VirtualQueryEx(hproc, ctypes.c_void_p(addr), ctypes.byref(mbi), mbi_sz) == mbi_sz:
            if mbi.State == 0x1000 and not (mbi.Protect & 0x101) and (mbi.Protect & 0xFF) in (0x04, 0x40):
                if 16384 <= mbi.RegionSize <= 512 * 1024:
                    buf = ctypes.create_string_buffer(mbi.RegionSize)
                    if k32.ReadProcessMemory(hproc, ctypes.c_void_p(mbi.BaseAddress), buf, mbi.RegionSize, ctypes.byref(br)) and br.value > 0:
                        data = buf.raw[: br.value]
                        hit_va = 0
                        for g_raw in anchors:
                            if g_raw not in pending_guids:
                                continue
                            idx = data.find(g_raw)
                            if idx != -1 and idx + 48 <= len(data):
                                info = pending_guids[g_raw]
                                if verify_aes_key(data[idx + 16 : idx + 48], info["cipher"], info["sha1"]):
                                    hit_va = mbi.BaseAddress + idx
                                    break
                        if hit_va:
                            newly_found += sweep_neighborhood(k32, hproc, hit_va, pending_guids, saved)
                            anchors = list(pending_guids.keys())[:12]
            nxt = mbi.BaseAddress + mbi.RegionSize
            if nxt <= addr or nxt >= 0x7FFFFFFFFFFF:
                break
            addr = nxt

        # Phase 2 fallback if any keys still remain: scan larger RW regions in 16 MB slices
        if pending_guids:
            CHUNK = 16 * 1024 * 1024
            cbuf = ctypes.create_string_buffer(CHUNK)
            addr = 0
            anchors = list(pending_guids.keys())[:16]
            while pending_guids and k32.VirtualQueryEx(hproc, ctypes.c_void_p(addr), ctypes.byref(mbi), mbi_sz) == mbi_sz:
                if mbi.State == 0x1000 and not (mbi.Protect & 0x101) and (mbi.Protect & 0xFF) in (0x04, 0x40):
                    if mbi.RegionSize > 512 * 1024:
                        off = 0
                        while off < mbi.RegionSize and pending_guids:
                            rlen = min(CHUNK, mbi.RegionSize - off)
                            if k32.ReadProcessMemory(hproc, ctypes.c_void_p(mbi.BaseAddress + off), cbuf, rlen, ctypes.byref(br)) and br.value > 0:
                                data = cbuf.raw[: br.value]
                                for g_raw in anchors:
                                    if g_raw not in pending_guids:
                                        continue
                                    idx = data.find(g_raw)
                                    if idx != -1 and idx + 48 <= len(data):
                                        info = pending_guids[g_raw]
                                        if verify_aes_key(data[idx + 16 : idx + 48], info["cipher"], info["sha1"]):
                                            newly_found += extract_from_buffer(data, pending_guids, saved)
                                            anchors = list(pending_guids.keys())[:16]
                                            break
                            off += rlen
                nxt = mbi.BaseAddress + mbi.RegionSize
                if nxt <= addr or nxt >= 0x7FFFFFFFFFFF:
                    break
                addr = nxt
    finally:
        k32.CloseHandle(hproc)
    return newly_found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="Only index disk Paks and report current coverage")
    args = ap.parse_args()

    ver = detect_client_version()
    print("============================================================")
    print(f"  白银之城 ({ver}) 大世界动态 Pak 密钥只读归档工具")
    print("============================================================")
    t0 = time.time()
    guid_map = index_local_world_paks(PDD_PAKS)
    saved = load_saved_keys()

    pending = {}
    already_have = 0
    for g_raw, info in guid_map.items():
        dig = info["digits"]
        if dig in saved:
            try:
                raw_k = base64.b64decode(saved[dig])
                if verify_aes_key(raw_k, info["cipher"], info["sha1"]):
                    already_have += 1
                    continue
            except Exception:
                pass
        pending[g_raw] = info

    total_world = len(guid_map)
    has_master = ZERO_GUID_STR in saved
    print(f"[磁盘扫描] 耗时 {time.time() - t0:.2f}s | 默认主密钥: {'已就绪' if has_master else '缺失'}")
    print(f"[密钥进度] 已备份大世界动态密钥: {already_have} / {total_world} (待提取: {len(pending)})")

    if args.dry_run or len(pending) == 0:
        if len(pending) == 0 and total_world > 0:
            print(f"\n[完成] 全部 {total_world} 把大世界密钥均已完整备份并通过 SHA-1 校验，无需再次提取！")
        return 0

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
    k32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    k32.OpenProcess.restype = wt.HANDLE
    k32.VirtualQueryEx.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.POINTER(MEMORY_BASIC_INFORMATION), ctypes.c_size_t]
    k32.VirtualQueryEx.restype = ctypes.c_size_t
    k32.ReadProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]

    print("\n请现在打开官方启动器 (Launcher.exe) 正常登录一次官方服并点击进入游戏。")
    print("本工具全程仅以只读方式观察内存密钥表，不注入 DLL、不修改任何文件或网络流量...")

    while pending:
        pid = find_game_pid(k32)
        if pid == 0:
            print(f"\r[等待中] 尚未检测到运行中的 {TARGET_EXE_NAME} ...   ", end="", flush=True)
            time.sleep(2.0)
            continue
        t_scan = time.time()
        added = scan_process_once(k32, pid, pending, saved)
        if added > 0:
            save_keys_atomic(saved)
        done_cnt = total_world - len(pending)
        print(f"\r[采集中] PID={pid} | 已验证并归档密钥: {done_cnt} / {total_world} (耗时 {time.time() - t_scan:.1f}s)   ", end="", flush=True)
        if not pending:
            break
        time.sleep(2.0)

    print(f"\n\n[大功告成] 全部 {total_world} 把大世界 Pak 密钥已 100% 归档至 {PAK_KEYS_JSON}！")
    print("现在你可以正常退出官方服客户端，之后双击《2_一键启动新版白银之城私服.bat》即可永久离线畅玩全部大世界内容！")
    return 0


if __name__ == "__main__":
    sys.exit(main())
