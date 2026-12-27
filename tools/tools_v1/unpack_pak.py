#!/usr/bin/env python3
"""
UE5.4 Pak v11 Unpacker (Standard & Custom Old-Client Obfuscated Footer)
Supports AES-256-ECB encrypted index/payloads + Oodle / Zlib decompression.
Strictly read-only on input .pak files.
"""
import os
import sys
import zlib
import base64
import ctypes
import struct
import argparse
from pathlib import Path

try:
    from Crypto.Cipher import AES
    def aes_ecb_decrypt(key: bytes, data: bytes) -> bytes:
        if len(data) % 16 != 0:
            data = data + b'\x00' * (16 - (len(data) % 16))
        return AES.new(key, AES.MODE_ECB).decrypt(data)
except ImportError:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    def aes_ecb_decrypt(key: bytes, data: bytes) -> bytes:
        if len(data) % 16 != 0:
            data = data + b'\x00' * (16 - (len(data) % 16))
        c = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
        return c.update(data) + c.finalize()


class OodleDecompressor:
    def __init__(self, dll_path: str = None):
        if dll_path is None:
            dll_path = str(Path(__file__).resolve().parent / "bin" / "oo2core_9_win64.dll")
        self.dll = ctypes.WinDLL(dll_path)
        self.fn = getattr(self.dll, "OodleLZ_Decompress")
        self.fn.argtypes = [
            ctypes.c_char_p, ctypes.c_ssize_t,
            ctypes.c_char_p, ctypes.c_ssize_t,
            ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_void_p, ctypes.c_ssize_t,
            ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_ssize_t, ctypes.c_int
        ]
        self.fn.restype = ctypes.c_ssize_t

    def decompress(self, comp_buf: bytes, raw_len: int) -> bytes:
        out = ctypes.create_string_buffer(raw_len)
        res = self.fn(comp_buf, len(comp_buf), out, raw_len, 1, 1, 0, None, 0, None, None, None, 0, 3)
        if res != raw_len:
            raise RuntimeError(f"OodleLZ_Decompress failed: expected {raw_len}, got {res}")
        return out.raw


def read_fstring(buf: bytes, pos: int):
    (slen,) = struct.unpack_from("<i", buf, pos)
    pos += 4
    if slen == 0:
        return "", pos
    if slen > 0:
        s = buf[pos:pos + slen - 1].decode("utf-8", errors="replace")
        pos += slen
        return s, pos
    else:
        wlen = -slen
        s = buf[pos:pos + (wlen - 1) * 2].decode("utf-16le", errors="replace")
        pos += wlen * 2
        return s, pos


def decode_encoded_entry(buf: bytes, pos: int):
    """
    Decode UE5 FPakEntry bit-packed representation inside EncodedPakEntries TArray<uint8>
    """
    (flags,) = struct.unpack_from("<I", buf, pos)
    pos += 4

    comp_method_idx = (flags >> 23) & 0x3F
    encrypted = (flags & (1 << 22)) != 0
    comp_block_cnt = (flags >> 6) & 0xFFFF
    comp_block_size_code = flags & 0x3F

    if comp_block_size_code == 0x3F:
        (comp_block_size,) = struct.unpack_from("<I", buf, pos)
        pos += 4
    else:
        comp_block_size = comp_block_size_code << 11

    is_offset_32 = (flags & (1 << 31)) != 0
    is_uncomp_size_32 = (flags & (1 << 30)) != 0
    is_size_32 = (flags & (1 << 29)) != 0

    if is_offset_32:
        (offset,) = struct.unpack_from("<I", buf, pos)
        pos += 4
    else:
        (offset,) = struct.unpack_from("<Q", buf, pos)
        pos += 8

    if is_uncomp_size_32:
        (uncomp_size,) = struct.unpack_from("<I", buf, pos)
        pos += 4
    else:
        (uncomp_size,) = struct.unpack_from("<Q", buf, pos)
        pos += 8

    if comp_method_idx != 0:
        if is_size_32:
            (comp_size,) = struct.unpack_from("<I", buf, pos)
            pos += 4
        else:
            (comp_size,) = struct.unpack_from("<Q", buf, pos)
            pos += 8
    else:
        comp_size = uncomp_size

    blocks = []
    if comp_block_cnt > 0:
        # Compute inline FPakEntry struct header size before payload!
        # FPakEntry serialized before data: Pos(8) + Size(8) + UncompSize(8) + Method(4) + Hash(20) [+ BlockCnt(4) + Blocks(16*N)] + Encrypted(1) + BlockSize(4)
        inline_hdr_size = 8 + 8 + 8 + 4 + 20 + 1 + 4
        if comp_method_idx != 0:
            inline_hdr_size += 4 + 16 * comp_block_cnt

        if comp_block_cnt == 1 and not encrypted:
            blk_start = offset + inline_hdr_size
            blocks.append((blk_start, blk_start + comp_size))
        else:
            cur = offset + inline_hdr_size
            for _ in range(comp_block_cnt):
                (b_sz,) = struct.unpack_from("<I", buf, pos)
                pos += 4
                blk_aligned = (b_sz + 15) & ~15 if encrypted else b_sz
                blocks.append((cur, cur + b_sz))
                cur += blk_aligned
    else:
        inline_hdr_size = 8 + 8 + 8 + 4 + 20 + 1 + 4
        blocks.append((offset + inline_hdr_size, offset + inline_hdr_size + comp_size))

    return {
        "offset": offset,
        "comp_size": comp_size,
        "uncomp_size": uncomp_size,
        "comp_method_idx": comp_method_idx,
        "encrypted": encrypted,
        "comp_block_size": comp_block_size,
        "blocks": blocks,
    }


def parse_pak_key(key_str: str) -> bytes:
    s = key_str.strip()
    if s.startswith("0x") or s.startswith("0X"):
        s = s[2:]
    if len(s) == 64 and all(c in "0123456789abcdefABCDEF" for c in s):
        return bytes.fromhex(s)
    raw = base64.b64decode(s)
    if len(raw) != 32:
        raise ValueError(f"Invalid AES-256 key length: {len(raw)} bytes")
    return raw


def unpack_pak(pak_path: str, out_dir: str, aes_key: bytes = None, list_only: bool = False, oodle: OodleDecompressor = None):
    if oodle is None:
        oodle = OodleDecompressor()

    with open(pak_path, "rb") as f:
        f.seek(0, os.SEEK_END)
        file_size = f.tell()
        tail_len = min(400, file_size)
        f.seek(file_size - tail_len)
        tail = f.read(tail_len)

        is_old_custom = False
        mpos = tail.rfind(b"\xe1\x12\x6f\x5a")
        if mpos == -1:
            mpos = tail.rfind(b"\x6f\x5a\xe1\x12")
            if mpos == -1:
                raise RuntimeError(f"Not a valid UE Pak v11 file: {pak_path}")
            is_old_custom = True

        guid = tail[mpos - 17:mpos - 1]
        enc_index = tail[mpos - 1] != 0
        ver, idx_off, idx_sz = struct.unpack_from("<IQQ", tail, mpos + 4)
        if is_old_custom:
            idx_off ^= 0x8B3C9F2A5E1D7046
            idx_sz ^= 0x8B3C9F2A5E1D7046

        comp_raw = tail[mpos + 44:mpos + 44 + 160]
        comp_methods = [""] + [
            comp_raw[i:i + 32].rstrip(b"\x00").decode("ascii", errors="ignore")
            for i in range(0, 160, 32)
        ]

        f.seek(idx_off)
        idx_buf = f.read(idx_sz)
        if enc_index:
            if not aes_key:
                raise RuntimeError(f"Pak index is encrypted (guid={guid.hex()}) and no AES key was supplied")
            idx_buf = aes_ecb_decrypt(aes_key, idx_buf)

        pos = 0
        mount_point, pos = read_fstring(idx_buf, pos)
        if not ("../" in mount_point or mount_point.startswith("/")):
            raise RuntimeError(f"AES key mismatch! Decrypted mount_point looks corrupt: {mount_point!r}")

        (num_entries, path_hash_seed) = struct.unpack_from("<iQ", idx_buf, pos)
        pos += 12

        (has_path_hash_idx,) = struct.unpack_from("<i", idx_buf, pos)
        pos += 4
        if has_path_hash_idx != 0:
            ph_off, ph_sz = struct.unpack_from("<Qq", idx_buf, pos)
            pos += 16 + 20  # +20 SHA1

        (has_full_dir_idx,) = struct.unpack_from("<i", idx_buf, pos)
        pos += 4
        if has_full_dir_idx == 0:
            raise RuntimeError("Pak lacks FullDirectoryIndex!")
        fdi_off, fdi_sz = struct.unpack_from("<Qq", idx_buf, pos)
        pos += 16 + 20
        if is_old_custom:
            fdi_off ^= 0x8B3C9F2A5E1D7046
            fdi_sz ^= 0x8B3C9F2A5E1D7046

        (enc_entries_size,) = struct.unpack_from("<i", idx_buf, pos)
        pos += 4
        encoded_entries = idx_buf[pos:pos + enc_entries_size]
        pos += enc_entries_size

        (num_unencoded,) = struct.unpack_from("<i", idx_buf, pos)
        pos += 4

        # Read FullDirectoryIndex
        f.seek(fdi_off)
        fdi_buf = f.read(fdi_sz)
        if enc_index:
            fdi_buf = aes_ecb_decrypt(aes_key, fdi_buf)

        dpos = 0
        (dir_count,) = struct.unpack_from("<i", fdi_buf, dpos)
        dpos += 4

        files_map = {}
        for _ in range(dir_count):
            dir_name, dpos = read_fstring(fdi_buf, dpos)
            (file_count,) = struct.unpack_from("<i", fdi_buf, dpos)
            dpos += 4
            for _ in range(file_count):
                file_name, dpos = read_fstring(fdi_buf, dpos)
                (encoded_offset,) = struct.unpack_from("<i", fdi_buf, dpos)
                dpos += 4
                full_rel = (mount_point + dir_name + file_name).replace("\\", "/")
                while full_rel.startswith("../"):
                    full_rel = full_rel[3:]
                full_rel = full_rel.lstrip("/")
                files_map[full_rel] = encoded_offset

        if list_only:
            return files_map

        extracted = 0
        for rel_path, enc_off in files_map.items():
            info = decode_encoded_entry(encoded_entries, enc_off)
            method = comp_methods[info["comp_method_idx"]] if info["comp_method_idx"] < len(comp_methods) else ""
            uncomp_total = info["uncomp_size"]
            block_max = info["comp_block_size"] if info["comp_block_size"] > 0 else uncomp_total

            out_chunks = []
            rem = uncomp_total
            for b_start, b_end in info["blocks"]:
                b_raw_len = b_end - b_start
                read_len = (b_raw_len + 15) & ~15 if info["encrypted"] else b_raw_len
                f.seek(b_start)
                chunk = f.read(read_len)
                if info["encrypted"]:
                    if not aes_key:
                        raise RuntimeError(f"Entry {rel_path} is encrypted, but no AES key was supplied!")
                    chunk = aes_ecb_decrypt(aes_key, chunk)[:b_raw_len]

                target_uncomp = min(rem, block_max)
                if info["comp_method_idx"] == 0 or method == "":
                    out_chunks.append(chunk[:target_uncomp])
                elif method.lower() == "oodle":
                    out_chunks.append(oodle.decompress(chunk, target_uncomp))
                elif method.lower() == "zlib":
                    out_chunks.append(zlib.decompress(chunk))
                else:
                    raise RuntimeError(f"Unsupported compression method: {method}")
                rem -= target_uncomp

            data = b"".join(out_chunks)
            dst = Path(out_dir) / rel_path
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(data)
            extracted += 1

        return extracted


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paks", nargs="+", help="Pak file paths in mount/patch order")
    ap.add_argument("-o", "--out", required=True, help="Output directory")
    ap.add_argument("-k", "--key", default=None, help="32-byte AES key in hex or base64")
    ap.add_argument("--list", action="store_true", help="List files only")
    args = ap.parse_args()

    key = parse_pak_key(args.key) if args.key else None
    oodle = OodleDecompressor()
    for p in args.paks:
        res = unpack_pak(p, args.out, aes_key=key, list_only=args.list, oodle=oodle)
        if args.list:
            print(f"[LIST] {os.path.basename(p)}: {len(res)} files")
            for fn in list(res.keys())[:20]:
                print("  ", fn)
        else:
            print(f"[UNPACKED] {os.path.basename(p)} -> {res} files extracted to {args.out}")


if __name__ == "__main__":
    main()
