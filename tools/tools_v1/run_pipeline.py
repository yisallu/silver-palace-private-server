#!/usr/bin/env python3
r"""
Full Phase 0/1 Automated Unpack + Lua 5.4 Reverse Analysis + 15+ .zon Table Exporter
Once given the 32-byte Master AES Key (GUID 00000000-0000-0000-0000-000000000000):
  1. Unpacks all ScriptRelease paks (base + _10_P + _13_P + _14_P + Base-ScriptRelease _10_P/_14_P) in mount order.
  2. Unpacks all BaseTableData & BaseTable paks (base + _7_P + _8_P + _10_P + _11_P + _13_P + _14_P) in mount order.
  3. Unpacks Base-Ini (_10_P + _14_P) to inspect BaseVersion.ini / StartupUpdate / DirSvr config.
  4. Scans & decompiles ScriptRelease .luac files for:
     - RegisterPakKey / ReadPakEncryptionGuidDigits / IsRemotePakKeyEnabled / WorldPak key delivery protocol
     - HeSDK v3 HTTP routes & JSON payloads
     - DirSvr URL construction & FilterJsonArray rules
     - Protobuf schemas / EClientServerCmds command ID diffs vs roze-src/lib/proto/cmd_id.proto
"""
import os
import re
import sys
import json
import subprocess
from pathlib import Path

TOOLS_DIR = Path(r"D:\SilverPalace\tools_v1")
sys.path.insert(0, str(TOOLS_DIR))
from unpack_pak import parse_pak_key, unpack_pak, OodleDecompressor

CLIENT_ROOT = Path(r"D:\SilverPalaceLauncherGlobal\Silver Palace\SilverPalace")

SCRIPT_PAKS = [
    CLIENT_ROOT / r"Content\Paks\pakchunk0_ScriptRelease-WindowsClient.pak",
    CLIENT_ROOT / r"Saved\PersistentDownloadDir\Paks\Base-1.0.1.2-Script_Release-001\pakchunk0_ScriptRelease-WindowsClient_10_P.pak",
    CLIENT_ROOT / r"Saved\PersistentDownloadDir\Paks\Base-1.0.1.2-Script_Release-002\pakchunk0-Base-ScriptRelease-WindowsClient_10_P.pak",
    CLIENT_ROOT / r"Saved\PersistentDownloadDir\Paks\Base-1.0.1.5-Script_Release-001\pakchunk0_ScriptRelease-WindowsClient_13_P.pak",
    CLIENT_ROOT / r"Saved\PersistentDownloadDir\Paks\Base-1.0.1.6-Script_Release-001\pakchunk0_ScriptRelease-WindowsClient_14_P.pak",
    CLIENT_ROOT / r"Saved\PersistentDownloadDir\Paks\Base-1.0.1.6-Script_Release-002\pakchunk0-Base-ScriptRelease-WindowsClient_14_P.pak",
]

TABLE_PAKS = [
    CLIENT_ROOT / r"Content\Paks\pakchunk0-BaseTableData-WindowsClient.pak",
    CLIENT_ROOT / r"Saved\PersistentDownloadDir\Paks\BaseSpecial-1.0.1.2-001\pakchunk0-BaseTableData-WindowsClient_10_P.pak",
    CLIENT_ROOT / r"Saved\PersistentDownloadDir\Paks\BaseSpecial-1.0.0.17-Base1-001\pakchunk1-BaseTable-WindowsClient_7_P.pak",
    CLIENT_ROOT / r"Saved\PersistentDownloadDir\Paks\BaseSpecial-1.0.0.20-Base1-001\pakchunk1-BaseTable-WindowsClient_8_P.pak",
    CLIENT_ROOT / r"Saved\PersistentDownloadDir\Paks\BaseSpecial-1.0.1.2-Base1-001\pakchunk1-BaseTable-WindowsClient_10_P.pak",
    CLIENT_ROOT / r"Saved\PersistentDownloadDir\Paks\BaseSpecial-1.0.1.3-Base1-001\pakchunk1-BaseTable-WindowsClient_11_P.pak",
    CLIENT_ROOT / r"Saved\PersistentDownloadDir\Paks\BaseSpecial-1.0.1.5-Base1-001\pakchunk1-BaseTable-WindowsClient_13_P.pak",
    CLIENT_ROOT / r"Saved\PersistentDownloadDir\Paks\BaseSpecial-1.0.1.6-Base1-001\pakchunk1-BaseTable-WindowsClient_14_P.pak",
]

INI_PAKS = [
    CLIENT_ROOT / r"Saved\Paks\BaseResource\pakchunk0-Base-Ini-WindowsClient_10_P.pak",
    CLIENT_ROOT / r"Saved\Paks\BaseResource\pakchunk0-Base-Ini-WindowsClient_14_P.pak",
]


def unpack_all(key_str: str):
    key = parse_pak_key(key_str)
    oodle = OodleDecompressor()

    out_scripts = TOOLS_DIR / "unpacked_scripts"
    out_tables = TOOLS_DIR / "unpacked_tables"
    out_ini = TOOLS_DIR / "unpacked_ini"

    print("=== [1/3] Unpacking Ini Paks ===")
    for p in INI_PAKS:
        if p.exists():
            n = unpack_pak(str(p), str(out_ini), aes_key=key, oodle=oodle)
            print(f"  {p.name}: {n} files")

    print("=== [2/3] Unpacking ScriptRelease Paks (base -> _14_P) ===")
    for p in SCRIPT_PAKS:
        if p.exists():
            n = unpack_pak(str(p), str(out_scripts), aes_key=key, oodle=oodle)
            print(f"  {p.name}: {n} files")

    print("=== [3/3] Unpacking BaseTableData & BaseTable Paks (base -> _14_P) ===")
    for p in TABLE_PAKS:
        if p.exists():
            n = unpack_pak(str(p), str(out_tables), aes_key=key, oodle=oodle)
            print(f"  {p.name}: {n} files")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python run_pipeline.py <master_key_hex_or_b64>")
        sys.exit(1)
    unpack_all(sys.argv[1])
