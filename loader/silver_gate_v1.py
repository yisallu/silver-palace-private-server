#!/usr/bin/env python3
"""
Silver Palace `silver-gate-v1` (TCP + UDP) Wire Protocol & Crypto Engine.

Implements the exact byte-for-byte specification documented in SILVER_GATE_V1_SPEC.md:
- TCP framing: [msg_type: uint8][body_len: uint32 BE][body: body_len bytes]
  - 1 = ClientHello (plaintext, C->S, 34B: [version:BE2=1][client_pk:32B])
  - 2 = ServerHello (plaintext, S->C, 48B: [version:BE2=1][code:BE4=0][conn_id:BE8][udp_port:BE2][server_pk:32B])
  - 3 = ClientFinished (AES-256-GCM, C->S, seq=0, 17B pt: [conn_type:1B][token:16B])
  - 4 = ServerFinished (AES-256-GCM, S->C, seq=0, 20B pt: [code:BE4=0][token:16B])
  - 5 = Proto (AES-256-GCM, C<->S, seq>=1, raw msg.CSMsgPkg protobuf bytes)
  - 6 = TCP Heartbeat (AES-256-GCM, C<->S, seq>=1, C->S 0B pt, S->C 12B pt [ts_ms:BE8][metric_us:BE4])
- Key derivation:
  - shared = X25519(sk, peer_pk) (reject all-zero)
  - kx = BLAKE2b-512(shared || client_pk || server_pk)
  - server_tx_master (= client_rx_master) = kx[0:32]
  - server_rx_master (= client_tx_master) = kx[32:64]
  - transcript = BLAKE2b-256(client_hello_body_34B || server_hello_body_48B)
  - 4 subkeys = keyed BLAKE2b-256(label || transcript, key=master)
    with labels b"silver-gate-v1/tcp" and b"silver-gate-v1/udp"
- Encrypted TCP framing:
  - AAD = 5-byte frame header (struct.pack(">BI", msg_type, body_len))
  - nonce = struct.pack("<Q", seq) + b"\\x00\\x00\\x00\\x00"
  - body = nonce(12B) + ciphertext + tag(16B)
  - Strict monotonic seq starting at 0 per direction.
- Encrypted UDP datagrams:
  - AAD = 8-byte big-endian conn_id (struct.pack(">Q", conn_id))
  - nonce = struct.pack("<Q", udp_seq) + b"\\x00\\x00\\x00\\x00"
  - wire = conn_id(8B BE) + nonce(12B) + AES-256-GCM([inner_type:1B || payload])
  - inner_type: 1 = Proto (raw msg.CSMsgPkg), 2 = UDP HB Req (16B), 3 = UDP HB Ack (16B)
"""
from __future__ import annotations

import hashlib
import os
import socket
import struct
import time
from dataclasses import dataclass
from typing import Optional, Tuple

from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PROTOCOL_VERSION = 1

LABEL_TCP = b"silver-gate-v1/tcp"
LABEL_UDP = b"silver-gate-v1/udp"

MSG_CLIENT_HELLO = 1
MSG_SERVER_HELLO = 2
MSG_CLIENT_FINISHED = 3
MSG_SERVER_FINISHED = 4
MSG_PROTO = 5
MSG_HEARTBEAT = 6

CONN_TYPE_FRESH = 1
CONN_TYPE_RECONNECT = 2

UDP_PROTO = 1
UDP_HB_REQ = 2
UDP_HB_ACK = 3

TCP_HEADER_SIZE = 5
AEAD_NONCE_SIZE = 12
AEAD_TAG_SIZE = 16
AEAD_OVERHEAD = AEAD_NONCE_SIZE + AEAD_TAG_SIZE  # 28 bytes
MAX_TCP_BODY_LEN = 16 * 1024 * 1024  # 16 MiB sanity limit


class SilverGateError(Exception):
    """Protocol or cryptographic error in silver-gate-v1."""


@dataclass
class DerivedSubkeys:
    server_tx_master: bytes
    server_rx_master: bytes
    transcript_hash: bytes
    tcp_s2c_key: bytes
    tcp_c2s_key: bytes
    udp_s2c_key: bytes
    udp_c2s_key: bytes


def derive_session_subkeys(
    shared_secret: bytes,
    client_pk: bytes,
    server_pk: bytes,
    ch_body: bytes,
    sh_body: bytes,
) -> DerivedSubkeys:
    """Derive libsodium crypto_kx master keys, transcript hash, and 4 directional subkeys."""
    if len(shared_secret) != 32 or shared_secret == b"\x00" * 32:
        raise SilverGateError("invalid or all-zero X25519 shared secret")
    if len(client_pk) != 32 or len(server_pk) != 32:
        raise SilverGateError("invalid X25519 public key length")
    if len(ch_body) != 34 or len(sh_body) != 48:
        raise SilverGateError(
            f"invalid handshake body lengths: ch={len(ch_body)}, sh={len(sh_body)}"
        )

    # libsodium crypto_kx: BLAKE2b-512(shared || client_pk || server_pk)
    # server_tx == client_rx == kx[0:32]; server_rx == client_tx == kx[32:64]
    kx = hashlib.blake2b(shared_secret + client_pk + server_pk, digest_size=64).digest()
    server_tx_master = kx[:32]
    server_rx_master = kx[32:]

    # Transcript hash: unkeyed BLAKE2b-256(ClientHello body || ServerHello body)
    transcript = hashlib.blake2b(ch_body + sh_body, digest_size=32).digest()

    # 4 directional subkeys: keyed BLAKE2b-256(label || transcript, key=master)
    tcp_s2c_key = hashlib.blake2b(
        LABEL_TCP + transcript, key=server_tx_master, digest_size=32
    ).digest()
    udp_s2c_key = hashlib.blake2b(
        LABEL_UDP + transcript, key=server_tx_master, digest_size=32
    ).digest()
    tcp_c2s_key = hashlib.blake2b(
        LABEL_TCP + transcript, key=server_rx_master, digest_size=32
    ).digest()
    udp_c2s_key = hashlib.blake2b(
        LABEL_UDP + transcript, key=server_rx_master, digest_size=32
    ).digest()

    return DerivedSubkeys(
        server_tx_master=server_tx_master,
        server_rx_master=server_rx_master,
        transcript_hash=transcript,
        tcp_s2c_key=tcp_s2c_key,
        tcp_c2s_key=tcp_c2s_key,
        udp_s2c_key=udp_s2c_key,
        udp_c2s_key=udp_c2s_key,
    )


def _make_nonce(seq: int) -> bytes:
    if seq < 0 or seq > 0xFFFFFFFFFFFFFFFF:
        raise SilverGateError(f"sequence number out of uint64 range: {seq}")
    return struct.pack("<Q", seq) + b"\x00\x00\x00\x00"


def _parse_nonce(nonce: bytes) -> int:
    if len(nonce) != AEAD_NONCE_SIZE:
        raise SilverGateError(f"bad nonce length: {len(nonce)}")
    if nonce[8:12] != b"\x00\x00\x00\x00":
        raise SilverGateError(f"non-zero upper nonce bytes: {nonce[8:12].hex()}")
    return struct.unpack("<Q", nonce[:8])[0]


def recv_exact(sock: socket.socket, n: int) -> bytes:
    """Read exactly n bytes from a TCP socket, or return b'' on EOF."""
    if n == 0:
        return b""
    out = bytearray()
    while len(out) < n:
        chunk = sock.recv(n - len(out))
        if not chunk:
            return b""
        out.extend(chunk)
    return bytes(out)


def read_tcp_frame(sock: socket.socket, max_body_len: int = MAX_TCP_BODY_LEN) -> Optional[Tuple[int, bytes]]:
    """Read one [msg_type:1B][body_len:4B BE][body] frame from a TCP socket.

    Returns None on clean EOF before a frame header starts.
    Raises SilverGateError on truncated frames or invalid headers.
    """
    hdr = recv_exact(sock, TCP_HEADER_SIZE)
    if not hdr:
        return None
    msg_type, body_len = struct.unpack(">BI", hdr)
    if msg_type == 0:
        raise SilverGateError("invalid msg_type=0")
    if body_len > max_body_len:
        raise SilverGateError(f"TCP frame body_len {body_len} exceeds limit {max_body_len}")
    body = recv_exact(sock, body_len) if body_len > 0 else b""
    if body_len > 0 and len(body) < body_len:
        raise SilverGateError(f"truncated TCP frame body: got {len(body)}/{body_len}")
    return msg_type, body


class SilverGateServerCrypto:
    """Server-side silver-gate-v1 session state (TCP + UDP)."""

    def __init__(
        self,
        conn_id: int,
        udp_port: int = 30005,
        server_sk_bytes: Optional[bytes] = None,
    ):
        if conn_id <= 0 or conn_id > 0xFFFFFFFFFFFFFFFF:
            raise ValueError(f"conn_id must be a non-zero uint64, got {conn_id}")
        if udp_port < 0 or udp_port > 0xFFFF:
            raise ValueError(f"udp_port must fit in uint16, got {udp_port}")

        self.conn_id = conn_id
        self.udp_port = udp_port
        self._sk = (
            X25519PrivateKey.from_private_bytes(server_sk_bytes)
            if server_sk_bytes is not None
            else X25519PrivateKey.generate()
        )
        self.server_pk = self._sk.public_key().public_bytes_raw()
        self.client_pk: Optional[bytes] = None
        self.subkeys: Optional[DerivedSubkeys] = None

        self.tcp_s2c_aead: Optional[AESGCM] = None
        self.tcp_c2s_aead: Optional[AESGCM] = None
        self.udp_s2c_aead: Optional[AESGCM] = None
        self.udp_c2s_aead: Optional[AESGCM] = None

        self.tcp_s2c_seq = 0
        self.tcp_c2s_seq = 0
        self.udp_s2c_seq = 0
        self.udp_c2s_highest_seq = -1
        self.handshake_complete = False
        self.reconnect_token: Optional[bytes] = None

    def handle_client_hello(self, ch_body: bytes) -> bytes:
        """Process 34B ClientHello body, derive all 4 subkeys, and return 53B ServerHello wire frame."""
        if len(ch_body) != 34:
            raise SilverGateError(f"bad ClientHello body len: {len(ch_body)} (expected 34)")
        version = struct.unpack(">H", ch_body[:2])[0]
        if version != PROTOCOL_VERSION:
            raise SilverGateError(f"unsupported ClientHello version: {version}")
        client_pk = ch_body[2:34]
        self.client_pk = client_pk

        # 48B ServerHello body: [version:BE2=1][code:BE4=0][conn_id:BE8][udp_port:BE2][server_pk:32B]
        sh_body = (
            struct.pack(">HIQH", PROTOCOL_VERSION, 0, self.conn_id, self.udp_port)
            + self.server_pk
        )
        assert len(sh_body) == 48

        try:
            shared = self._sk.exchange(X25519PublicKey.from_public_bytes(client_pk))
        except Exception as exc:
            raise SilverGateError(f"X25519 exchange failed: {exc}") from exc

        subkeys = derive_session_subkeys(shared, client_pk, self.server_pk, ch_body, sh_body)
        self.subkeys = subkeys
        self.tcp_s2c_aead = AESGCM(subkeys.tcp_s2c_key)
        self.tcp_c2s_aead = AESGCM(subkeys.tcp_c2s_key)
        self.udp_s2c_aead = AESGCM(subkeys.udp_s2c_key)
        self.udp_c2s_aead = AESGCM(subkeys.udp_c2s_key)
        self.tcp_s2c_seq = 0
        self.tcp_c2s_seq = 0
        self.udp_s2c_seq = 0
        self.udp_c2s_highest_seq = -1

        return struct.pack(">BI", MSG_SERVER_HELLO, len(sh_body)) + sh_body

    def encrypt_tcp(self, msg_type: int, plaintext: bytes) -> bytes:
        """Encrypt and frame a server->client TCP packet.

        IMPORTANT: Caller MUST serialize all calls + socket.sendall under a single lock
        so frames leave the socket in strict ascending tcp_s2c_seq order.
        """
        if self.tcp_s2c_aead is None:
            raise SilverGateError("TCP keys not installed")
        seq = self.tcp_s2c_seq
        nonce = _make_nonce(seq)
        body_len = AEAD_OVERHEAD + len(plaintext)
        hdr = struct.pack(">BI", msg_type, body_len)
        ct_and_tag = self.tcp_s2c_aead.encrypt(nonce, plaintext, hdr)
        self.tcp_s2c_seq = seq + 1
        return hdr + nonce + ct_and_tag

    def decrypt_tcp(self, msg_type: int, body: bytes) -> Tuple[int, bytes]:
        """Decrypt and strict-sequence-verify a client->server TCP frame body.

        Returns (seq, plaintext).
        """
        if self.tcp_c2s_aead is None:
            raise SilverGateError("TCP keys not installed")
        if len(body) < AEAD_OVERHEAD:
            raise SilverGateError(f"encrypted TCP body too short: {len(body)}")
        nonce = body[:AEAD_NONCE_SIZE]
        seq = _parse_nonce(nonce)
        if seq != self.tcp_c2s_seq:
            raise SilverGateError(
                f"TCP seq mismatch: got {seq}, expected {self.tcp_c2s_seq}"
            )
        hdr = struct.pack(">BI", msg_type, len(body))
        try:
            pt = self.tcp_c2s_aead.decrypt(nonce, body[AEAD_NONCE_SIZE:], hdr)
        except Exception as exc:
            raise SilverGateError(
                f"TCP AES-256-GCM decrypt failed (msg_type={msg_type}, seq={seq}): {exc}"
            ) from exc
        self.tcp_c2s_seq = seq + 1
        return seq, pt

    def handle_client_finished(self, body: bytes) -> Tuple[int, bytes]:
        """Decrypt and parse 17B ClientFinished (seq=0) -> (conn_type, client_token_16B)."""
        if self.tcp_c2s_seq != 0:
            raise SilverGateError(f"ClientFinished expected at seq=0, got expected={self.tcp_c2s_seq}")
        seq, pt = self.decrypt_tcp(MSG_CLIENT_FINISHED, body)
        if seq != 0:
            raise SilverGateError(f"ClientFinished seq must be 0, got {seq}")
        if len(pt) != 17:
            raise SilverGateError(f"bad ClientFinished plaintext len: {len(pt)} (expected 17)")
        conn_type = pt[0]
        client_token = pt[1:17]
        return conn_type, client_token

    def build_server_finished(self, token: Optional[bytes] = None, code: int = 0) -> bytes:
        """Build encrypted ServerFinished (seq=0, 20B pt -> 48B body -> 53B wire frame)."""
        if self.tcp_s2c_seq != 0:
            raise SilverGateError(f"ServerFinished expected at seq=0, current={self.tcp_s2c_seq}")
        tok = token if token is not None else os.urandom(16)
        if len(tok) != 16:
            raise ValueError(f"server reconnect token must be 16 bytes, got {len(tok)}")
        self.reconnect_token = tok
        frame = self.encrypt_tcp(MSG_SERVER_FINISHED, struct.pack(">I", code) + tok)
        if code == 0:
            self.handshake_complete = True
        return frame

    def build_tcp_hb_ack(
        self, server_time_ms: Optional[int] = None, metric_us: int = 1000
    ) -> bytes:
        """Build encrypted TCP Heartbeat ack (msg_type=6, 12B pt -> 40B body)."""
        ts = server_time_ms if server_time_ms is not None else int(time.time() * 1000)
        return self.encrypt_tcp(MSG_HEARTBEAT, struct.pack(">QI", ts, metric_us))

    def decrypt_udp(self, dgram: bytes) -> Tuple[int, int, int, bytes]:
        """Decrypt a client->server UDP datagram -> (conn_id, seq, inner_type, payload)."""
        if self.udp_c2s_aead is None:
            raise SilverGateError("UDP keys not installed")
        if len(dgram) < 8 + AEAD_NONCE_SIZE + 1 + AEAD_TAG_SIZE:
            raise SilverGateError(f"UDP datagram too short: {len(dgram)}")
        aad = dgram[:8]
        cid = struct.unpack(">Q", aad)[0]
        if cid != self.conn_id:
            raise SilverGateError(f"UDP conn_id mismatch: got {cid}, expected {self.conn_id}")
        nonce = dgram[8 : 8 + AEAD_NONCE_SIZE]
        seq = _parse_nonce(nonce)
        try:
            pt = self.udp_c2s_aead.decrypt(nonce, dgram[8 + AEAD_NONCE_SIZE :], aad)
        except Exception as exc:
            raise SilverGateError(
                f"UDP AES-256-GCM decrypt failed (conn_id={cid}, seq={seq}): {exc}"
            ) from exc
        if len(pt) < 1:
            raise SilverGateError("UDP plaintext missing inner_type")
        if seq > self.udp_c2s_highest_seq:
            self.udp_c2s_highest_seq = seq
        return cid, seq, pt[0], pt[1:]

    def encrypt_udp(self, inner_type: int, payload: bytes) -> bytes:
        """Encrypt a server->client UDP datagram."""
        if self.udp_s2c_aead is None:
            raise SilverGateError("UDP keys not installed")
        seq = self.udp_s2c_seq
        aad = struct.pack(">Q", self.conn_id)
        nonce = _make_nonce(seq)
        ct_and_tag = self.udp_s2c_aead.encrypt(nonce, bytes([inner_type]) + payload, aad)
        self.udp_s2c_seq = seq + 1
        return aad + nonce + ct_and_tag

    def build_udp_hb_ack(
        self, echo_client_ts_ms: int, server_time_ms: Optional[int] = None
    ) -> bytes:
        """Build encrypted UDP HB Ack (inner_type=3, 16B payload)."""
        ts = server_time_ms if server_time_ms is not None else int(time.time() * 1000)
        return self.encrypt_udp(UDP_HB_ACK, struct.pack(">QQ", echo_client_ts_ms, ts))


class SilverGateClientCrypto:
    """Client-side silver-gate-v1 crypto mirror (used by unit tests to emulate SilverNetPlugin)."""

    def __init__(self, client_sk_bytes: Optional[bytes] = None):
        self._sk = (
            X25519PrivateKey.from_private_bytes(client_sk_bytes)
            if client_sk_bytes is not None
            else X25519PrivateKey.generate()
        )
        self.client_pk = self._sk.public_key().public_bytes_raw()
        self.ch_body: Optional[bytes] = None
        self.server_pk: Optional[bytes] = None
        self.conn_id: int = 0
        self.udp_port: int = 0
        self.subkeys: Optional[DerivedSubkeys] = None

        self.tcp_tx_aead: Optional[AESGCM] = None
        self.tcp_rx_aead: Optional[AESGCM] = None
        self.udp_tx_aead: Optional[AESGCM] = None
        self.udp_rx_aead: Optional[AESGCM] = None

        self.tcp_tx_seq = 0
        self.tcp_rx_seq = 0
        self.udp_tx_seq = 0
        self.reconnect_token = b"\x00" * 16

    def build_client_hello(self) -> bytes:
        ch_body = struct.pack(">H", PROTOCOL_VERSION) + self.client_pk
        assert len(ch_body) == 34
        self.ch_body = ch_body
        return struct.pack(">BI", MSG_CLIENT_HELLO, len(ch_body)) + ch_body

    def handle_server_hello(self, sh_body: bytes) -> Tuple[int, int]:
        if self.ch_body is None:
            raise SilverGateError("ServerHello before ClientHello")
        if len(sh_body) != 48:
            raise SilverGateError(f"bad ServerHello body len: {len(sh_body)} (expected 48)")
        version, code, conn_id, udp_port = struct.unpack(">HIQH", sh_body[:16])
        if version != PROTOCOL_VERSION:
            raise SilverGateError(f"unsupported ServerHello version: {version}")
        if code != 0:
            raise SilverGateError(f"ServerHello rejected with code={code}")
        server_pk = sh_body[16:48]
        self.server_pk = server_pk
        self.conn_id = conn_id
        self.udp_port = udp_port

        shared = self._sk.exchange(X25519PublicKey.from_public_bytes(server_pk))
        subkeys = derive_session_subkeys(shared, self.client_pk, server_pk, self.ch_body, sh_body)
        self.subkeys = subkeys
        # Client TX uses c2s; Client RX uses s2c
        self.tcp_tx_aead = AESGCM(subkeys.tcp_c2s_key)
        self.tcp_rx_aead = AESGCM(subkeys.tcp_s2c_key)
        self.udp_tx_aead = AESGCM(subkeys.udp_c2s_key)
        self.udp_rx_aead = AESGCM(subkeys.udp_s2c_key)
        self.tcp_tx_seq = 0
        self.tcp_rx_seq = 0
        self.udp_tx_seq = 0
        return conn_id, udp_port

    def encrypt_tcp(self, msg_type: int, plaintext: bytes) -> bytes:
        if self.tcp_tx_aead is None:
            raise SilverGateError("client TCP keys not installed")
        seq = self.tcp_tx_seq
        nonce = _make_nonce(seq)
        body_len = AEAD_OVERHEAD + len(plaintext)
        hdr = struct.pack(">BI", msg_type, body_len)
        ct_and_tag = self.tcp_tx_aead.encrypt(nonce, plaintext, hdr)
        self.tcp_tx_seq = seq + 1
        return hdr + nonce + ct_and_tag

    def decrypt_tcp(self, msg_type: int, body: bytes) -> Tuple[int, bytes]:
        if self.tcp_rx_aead is None:
            raise SilverGateError("client TCP keys not installed")
        if len(body) < AEAD_OVERHEAD:
            raise SilverGateError(f"encrypted TCP body too short: {len(body)}")
        nonce = body[:AEAD_NONCE_SIZE]
        seq = _parse_nonce(nonce)
        if seq != self.tcp_rx_seq:
            raise SilverGateError(
                f"client TCP rx seq gate rejected (0x26): got {seq}, expected {self.tcp_rx_seq}"
            )
        hdr = struct.pack(">BI", msg_type, len(body))
        pt = self.tcp_rx_aead.decrypt(nonce, body[AEAD_NONCE_SIZE:], hdr)
        self.tcp_rx_seq = seq + 1
        return seq, pt

    def build_client_finished(
        self, conn_type: int = CONN_TYPE_FRESH, token: Optional[bytes] = None
    ) -> bytes:
        tok = token if token is not None else (b"\x00" * 16)
        if len(tok) != 16:
            raise ValueError("token must be 16 bytes")
        return self.encrypt_tcp(MSG_CLIENT_FINISHED, bytes([conn_type]) + tok)

    def handle_server_finished(self, body: bytes) -> bytes:
        seq, pt = self.decrypt_tcp(MSG_SERVER_FINISHED, body)
        if seq != 0:
            raise SilverGateError(f"ServerFinished expected seq=0, got {seq}")
        if len(pt) != 20:
            raise SilverGateError(f"ServerFinished expected 20B plaintext, got {len(pt)}")
        code = struct.unpack(">I", pt[:4])[0]
        if code != 0:
            raise SilverGateError(f"ServerFinished code={code}")
        self.reconnect_token = pt[4:20]
        return self.reconnect_token

    def build_tcp_hb_req(self) -> bytes:
        return self.encrypt_tcp(MSG_HEARTBEAT, b"")

    def encrypt_udp(self, inner_type: int, payload: bytes) -> bytes:
        if self.udp_tx_aead is None:
            raise SilverGateError("client UDP keys not installed")
        seq = self.udp_tx_seq
        aad = struct.pack(">Q", self.conn_id)
        nonce = _make_nonce(seq)
        ct_and_tag = self.udp_tx_aead.encrypt(nonce, bytes([inner_type]) + payload, aad)
        self.udp_tx_seq = seq + 1
        return aad + nonce + ct_and_tag

    def decrypt_udp(self, dgram: bytes) -> Tuple[int, int, int, bytes]:
        if self.udp_rx_aead is None:
            raise SilverGateError("client UDP keys not installed")
        if len(dgram) < 8 + AEAD_NONCE_SIZE + 1 + AEAD_TAG_SIZE:
            raise SilverGateError(f"UDP datagram too short: {len(dgram)}")
        aad = dgram[:8]
        cid = struct.unpack(">Q", aad)[0]
        if cid != self.conn_id:
            raise SilverGateError(f"UDP conn_id mismatch: {cid} != {self.conn_id}")
        nonce = dgram[8 : 8 + AEAD_NONCE_SIZE]
        seq = _parse_nonce(nonce)
        pt = self.udp_rx_aead.decrypt(nonce, dgram[8 + AEAD_NONCE_SIZE :], aad)
        return cid, seq, pt[0], pt[1:]

    def build_udp_hb_req(self, client_ts_ms: Optional[int] = None) -> bytes:
        ts = client_ts_ms if client_ts_ms is not None else int(time.time() * 1000)
        return self.encrypt_udp(UDP_HB_REQ, struct.pack(">QQ", ts, 0))
