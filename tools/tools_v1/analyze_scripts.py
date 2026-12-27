#!/usr/bin/env python3
r"""
Analyze unpacked ScriptRelease Lua 5.4.3 bytecode & raw files:
  1. Scan all files (.luac, .pb, .proto, .json, .txt) for key strings:
     - RegisterPakKey / ReadPakEncryptionGuidDigits / IsRemotePakKeyEnabled / WorldPak / PakKey
     - HeSDK v3 HTTP routes (/v3/, /api/, checkAccount, identity-token, authorize, safeLogin, etc.)
     - DirSvr / server_info / FilterJsonArray / StartupUpdate
     - SilverNetPlugin / SendTcp / SendUDP / Handshake / Protobuf descriptors / EClientServerCmds
  2. Automatically decompile all matching .luac files via unluac54.jar + luac54.exe -l -l!
"""
import os
import re
import sys
import json
import subprocess
from pathlib import Path

TOOLS_DIR = Path(r"D:\SilverPalace\tools_v1")
JAVA_EXE = r"C:\Program Files\Eclipse Adoptium\jdk-17.0.18.8-hotspot\bin\java.exe"
UNLUAC_JAR = str(TOOLS_DIR / "bin" / "unluac54.jar")
LUAC_EXE = str(TOOLS_DIR / "bin" / "luac54.exe")

KEYWORDS = {
    "pak_keys": [
        b"RegisterPakKey", b"IsRemotePakKeyEnabled", b"ReadPakEncryptionGuidDigits",
        b"SetAllowedMountPaks", b"TryMountStagePaks", b"OnAllPakMounted", b"OnPakMountBlocked",
        b"pak_key", b"pakKey", b"PakKey",
    ],
    "hesdk_dir": [
        b"server_info", b"DirSvr", b"HeSDK", b"/v3/", b"api/v3", b"safeLogin",
        b"checkAccount", b"fetchCurrentToken", b"query_client_url", b"global_auth",
        b"queryversionres",
    ],
    "net_login": [
        b"CS_ACCOUNT_LOGIN", b"SC_ACCOUNT_LOGIN", b"CS_ROLE_LOGIN", b"SC_ROLE_LOGIN",
        b"CS_ENTER_MAP", b"SC_ENTER_MAP", b"CS_FIN_ENTER_MAP", b"EClientServerCmds",
        b"NetForSilver", b"CSMsgPkg", b"CSMsgHead",
    ],
}


def decompile_luac(luac_path: Path, out_dir: Path):
    rel = luac_path.name
    out_lua = out_dir / (str(luac_path.relative_to(TOOLS_DIR / "unpacked_scripts")).replace("\\", "__").replace("/", "__") + ".lua")
    out_lst = out_dir / (out_lua.name + ".lst")
    out_dir.mkdir(parents=True, exist_ok=True)

    r = subprocess.run([JAVA_EXE, "-jar", UNLUAC_JAR, str(luac_path)], capture_output=True, text=True, errors="replace")
    if r.returncode == 0 and r.stdout:
        out_lua.write_text(r.stdout, encoding="utf-8")
    else:
        out_lua.write_text(f"-- unluac rc={r.returncode}\n-- err: {r.stderr}\n" + (r.stdout or ""), encoding="utf-8")
    r2 = subprocess.run([LUAC_EXE, "-l", "-l", str(luac_path)], capture_output=True, text=True, errors="replace")
    if r2.stdout:
        out_lst.write_text(r2.stdout, encoding="utf-8")
    return out_lua


def main():
    scripts_dir = TOOLS_DIR / "unpacked_scripts"
    decomp_dir = TOOLS_DIR / "decompiled_focus"
    if not scripts_dir.exists():
        print("unpacked_scripts not found yet!")
        sys.exit(1)

    ext_counts = {}
    hits = {cat: {} for cat in KEYWORDS}
    pb_files = []

    for root, _, files in os.walk(scripts_dir):
        for fn in files:
            fp = Path(root) / fn
            ext = fp.suffix.lower()
            ext_counts[ext] = ext_counts.get(ext, 0) + 1
            if ext in (".pb", ".proto", ".bytes", ".desc"):
                pb_files.append(fp)
            data = fp.read_bytes()
            if b"EClientServerCmds" in data or b"cmd_id.proto" in data or b"CS_ACCOUNT_LOGIN" in data:
                if fp not in pb_files and ext != ".luac":
                    pb_files.append(fp)
            for cat, kw_list in KEYWORDS.items():
                matched = [kw.decode() for kw in kw_list if kw in data]
                if matched:
                    rel = str(fp.relative_to(scripts_dir))
                    hits[cat][rel] = matched

    print("=== Unpacked Script File Extensions ===")
    for k, v in sorted(ext_counts.items()):
        print(f"  {k or '<no_ext>'}: {v}")

    print(f"\n=== Potential Proto/PB files ({len(pb_files)}) ===")
    for p in pb_files[:40]:
        print(" ", p.relative_to(scripts_dir), p.stat().st_size)

    to_decompile = set()
    for cat, fmap in hits.items():
        print(f"\n=== Category [{cat}] hits ({len(fmap)} files) ===")
        for rel, kws in sorted(fmap.items())[:50]:
            print(f"  {rel} -> {kws}")
            if cat == "pak_keys" or len(kws) >= 2:
                to_decompile.add(scripts_dir / rel)

    print(f"\nDecompiling {len(to_decompile)} high-value .luac files to {decomp_dir} ...")
    for fp in sorted(to_decompile):
        if fp.suffix.lower() in (".luac", ".lua"):
            decompile_luac(fp, decomp_dir)

    summary_path = TOOLS_DIR / "script_scan_summary.json"
    summary_path.write_text(json.dumps({
        "ext_counts": ext_counts,
        "pb_files": [str(p.relative_to(scripts_dir)) for p in pb_files],
        "hits": hits,
    }, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved scan summary to {summary_path}")


if __name__ == "__main__":
    main()
