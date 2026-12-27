#!/usr/bin/env python3
"""
Local Gateway Bridge for Silver Palace 1.0.1.x Private Server.

Provides two cooperative listeners on localhost:
1. HTTP helper & legacy bridge on 127.0.0.1:30004 (`--port`):
   - `/client_log`, `/auto_enter`, `/status`, `/pak_keys`
   - Legacy HTTP->TCP Roze endpoints (`/connect`, `/tx`, `/poll`, `/chunk`, `/disconnect`)
2. Native SilverNetPlugin `silver-gate-v1` TCP + UDP gateway on 127.0.0.1:30005 (`--gate-port`):
   - Completes native X25519 + BLAKE2b + AES-256-GCM handshake (`ClientHello` -> `ServerHello`
     -> `ClientFinished` -> `ServerFinished`).
   - Replies to TCP Heartbeats (`msg_type=6`, 12B ack) and UDP Heartbeats (`inner_type=2` -> `3`)
     so native `SilverNetPlugin` never hits keepalive timeout.
   - Decrypts/encrypts `msg_type=5` (and UDP `inner_type=1`) `msg.CSMsgPkg` payloads verbatim
     and bridges them over Roze 11-byte unencrypted TCP frames (`<HBHHI`, opcode=2 PROTO /
     opcode=3 HB / opcode=8 SET_MODE_ACK) to `roze-scene-server.exe` (127.0.0.1:30003).
"""
import argparse
import base64
import http.server
import json
import os
import socket
import struct
import sys
import threading
import time
import urllib.parse
from typing import Dict, Optional, Tuple

ROZE_DIR = os.path.dirname(os.path.abspath(__file__))
if ROZE_DIR not in sys.path:
    sys.path.insert(0, ROZE_DIR)

from silver_gate_v1 import (
    MSG_CLIENT_FINISHED,
    MSG_CLIENT_HELLO,
    MSG_HEARTBEAT,
    MSG_PROTO,
    SilverGateError,
    SilverGateServerCrypto,
    read_tcp_frame,
    recv_exact,
)
from silver_gate_v1 import UDP_HB_REQ, UDP_PROTO

LOG_DIR = os.path.join(ROZE_DIR, "logs")
os.makedirs(LOG_DIR, exist_ok=True)
LOG_FILE = os.path.join(LOG_DIR, "roze_bridge.log")
PAK_KEYS_FILE = os.path.join(ROZE_DIR, "pak_keys.json")
BOSS_CATALOG_FILE = os.path.join(ROZE_DIR, "boss_catalog.json")

log_lock = threading.Lock()
state_lock = threading.Lock()
sessions: Dict[str, "BridgeSession"] = {}
gate_sessions: Dict[int, "NativeGateSession"] = {}
client_logs = []
tx_cmds = []
rx_cmds = []
gate_stats = {
    "handshakes_started": 0,
    "handshakes_ok": 0,
    "handshakes_failed": 0,
    "tcp_hb_rx": 0,
    "udp_hb_rx": 0,
    "udp_proto_rx": 0,
    "last_error": "",
}
AUTO_ENTER_MODE = True
SCENE_HOST = "127.0.0.1"
SCENE_PORT = 30003
BLOCKED_TEST_DUNGEONS = {
    50000101: "开发测试图 Dun_Battletest_P 未打包在发行版客户端中，已禁用以防卡死",
    226001: "开发测试图 Dun_MindPalace_Abyss_Test 未打包在发行版客户端中，已禁用以防卡死",
    226002: "开发测试图 Dun_MindPalace_Abyss_iOS_P 未打包在发行版客户端中，已禁用以防卡死",
    226003: "开发测试图 Dun_IOSRayTracing_P 未打包在发行版客户端中，已禁用以防卡死",
}
_boss_action_lock = threading.Lock()
_last_boss_action_ts = 0.0
BOSS_ACTION_COOLDOWN_SEC = 2.5


_log_fp = None


def write_log(msg: str) -> None:
    global _log_fp
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
    with log_lock:
        try:
            if _log_fp is None or _log_fp.closed:
                _log_fp = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
            _log_fp.write(line + "\n")
        except Exception:
            _log_fp = None
    print(line, flush=True)


def read_varint(buf: bytes, pos: int) -> Tuple[int, int]:
    val = 0
    shift = 0
    while pos < len(buf):
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
    return 0, pos


def encode_varint(val: int) -> bytes:
    if val < 0:
        val &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def pb_varint(field_num: int, val: int) -> bytes:
    if val == 0:
        return b""
    return encode_varint((field_num << 3) | 0) + encode_varint(val)


def pb_bytes(field_num: int, data: bytes) -> bytes:
    if not data:
        return b""
    return encode_varint((field_num << 3) | 2) + encode_varint(len(data)) + data


def build_cs_msg_pkg(cmd_id: int, body: bytes, version: int = 1, game_id: int = 1) -> bytes:
    head = pb_varint(1, version) + pb_varint(2, cmd_id) + pb_varint(3, game_id)
    return pb_bytes(1, head) + pb_bytes(2, body)


def get_active_gate_session() -> Optional["NativeGateSession"]:
    with state_lock:
        candidates = [
            obj for obj in gate_sessions.values()
            if obj.alive and obj.handshake_ok and obj.scene_sock is not None
        ]
    if not candidates:
        return None
    candidates.sort(key=lambda s: s.conn_id, reverse=True)
    return candidates[0]


def extract_cs_cmd_id(pkg: bytes) -> int:
    """Parse CSMsgPkg { CSMsgHead head = 1; bytes body = 2; } -> head.cmd (field 2)."""
    try:
        pos = 0
        while pos < len(pkg):
            tag, pos = read_varint(pkg, pos)
            fn = tag >> 3
            wt = tag & 7
            if wt == 2:
                ln, pos = read_varint(pkg, pos)
                sub = pkg[pos : pos + ln]
                pos += ln
                if fn == 1:
                    spos = 0
                    while spos < len(sub):
                        stag, spos = read_varint(sub, spos)
                        sfn = stag >> 3
                        swt = stag & 7
                        if swt == 0:
                            sval, spos = read_varint(sub, spos)
                            if sfn == 2:
                                return sval
                        elif swt == 2:
                            sln, spos = read_varint(sub, spos)
                            spos += sln
                        else:
                            break
            elif wt == 0:
                _, pos = read_varint(pkg, pos)
            else:
                break
    except Exception:
        pass
    return -1


# ---------------------------------------------------------------------------
# Native SilverNetPlugin (`silver-gate-v1/tcp` + `silver-gate-v1/udp`) Server
# ---------------------------------------------------------------------------

class NativeGateSession:
    """Bridges one native SilverNetPlugin TCP(+UDP) client to roze-scene-server."""

    def __init__(
        self,
        conn_id: int,
        client_sock: socket.socket,
        client_addr: Tuple[str, int],
        scene_host: str,
        scene_port: int,
        udp_port: int,
        udp_sock: Optional[socket.socket] = None,
    ):
        self.conn_id = conn_id
        self.client_sock = client_sock
        self.client_addr = client_addr
        self.scene_host = scene_host
        self.scene_port = scene_port
        self.udp_port = udp_port
        self.udp_sock = udp_sock

        self.crypto = SilverGateServerCrypto(conn_id=conn_id, udp_port=udp_port)
        self.scene_sock: Optional[socket.socket] = None

        self.alive = True
        self.handshake_ok = False
        self.scene_tx_seq = 0
        self.client_udp_addr: Optional[Tuple[str, int]] = None

        self.client_tcp_send_lock = threading.Lock()
        self.client_udp_send_lock = threading.Lock()
        self.scene_send_lock = threading.Lock()
        self.mode_ack_event = threading.Event()
        self.close_lock = threading.Lock()
        self.tx_proto_count = 0
        self.rx_proto_count = 0

    def _tag(self) -> str:
        return f"[Gate cid={self.conn_id}]"

    def _send_client_tcp_encrypted(self, msg_type: int, plaintext: bytes) -> None:
        """Serialize encrypt + sendall under one lock to preserve strict s2c_seq ordering."""
        with self.client_tcp_send_lock:
            if not self.alive:
                return
            frame = self.crypto.encrypt_tcp(msg_type, plaintext)
            self.client_sock.sendall(frame)

    def _send_client_tcp_hb_ack(self) -> None:
        with self.client_tcp_send_lock:
            if not self.alive:
                return
            frame = self.crypto.build_tcp_hb_ack(metric_us=1000)
            self.client_sock.sendall(frame)

    def _send_scene_proto(self, payload: bytes, via: str = "TCP") -> None:
        if not self.alive or self.scene_sock is None:
            raise RuntimeError("scene socket not connected")
        plen = len(payload)
        cmd_id = extract_cs_cmd_id(payload)
        with self.scene_send_lock:
            seq = self.scene_tx_seq
            self.scene_tx_seq = (self.scene_tx_seq + 1) & 0xFFFFFFFF
            hdr = struct.pack("<HBHHI", 0, 2, plen, plen, seq)
            self.scene_sock.sendall(hdr + payload)
        self.tx_proto_count += 1
        if cmd_id != 20002 or self.tx_proto_count <= 20:
            write_log(f"{self._tag()} TX({via})->Scene seq={seq} len={plen} cmd={cmd_id}")
        with state_lock:
            tx_cmds.append(cmd_id)
            if len(tx_cmds) > 2000:
                del tx_cmds[:500]

    def _connect_scene_backend(self) -> None:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        s.settimeout(5.0)
        s.connect((self.scene_host, self.scene_port))
        s.settimeout(None)
        self.scene_sock = s
        write_log(f"{self._tag()} Connected to scene backend {self.scene_host}:{self.scene_port}")

    def _scene_reader_loop(self) -> None:
        assert self.scene_sock is not None
        try:
            while self.alive:
                hdr = recv_exact(self.scene_sock, 11)
                if not hdr:
                    write_log(f"{self._tag()} Scene backend EOF")
                    break
                unk0, opcode, enc_len, dec_len, seq = struct.unpack("<HBHHI", hdr)
                payload = recv_exact(self.scene_sock, enc_len) if enc_len > 0 else b""
                if enc_len > 0 and len(payload) < enc_len:
                    write_log(f"{self._tag()} Scene backend truncated payload")
                    break
                if opcode == 8:
                    ret_code = payload[0] if len(payload) >= 1 else -1
                    mode_code = payload[1] if len(payload) >= 2 else -1
                    write_log(
                        f"{self._tag()} Scene SET_MODE_ACK ret={ret_code} mode={mode_code}"
                    )
                    self.mode_ack_event.set()
                elif opcode == 2:
                    cmd_id = extract_cs_cmd_id(payload)
                    self.rx_proto_count += 1
                    if cmd_id != 20002 or self.rx_proto_count <= 20:
                        write_log(
                            f"{self._tag()} RX<-Scene seq={seq} len={len(payload)} cmd={cmd_id}"
                        )
                    with state_lock:
                        rx_cmds.append(cmd_id)
                        if len(rx_cmds) > 2000:
                            del rx_cmds[:500]
                    # Forward raw CSMsgPkg verbatim as TCP msg_type=5 (native C++ hooks 10008 here!)
                    self._send_client_tcp_encrypted(MSG_PROTO, payload)
                elif opcode == 3:
                    # Scene backend heartbeat ack — handled locally
                    pass
                else:
                    write_log(f"{self._tag()} Scene RX unknown opcode={opcode} len={len(payload)}")
        except Exception as exc:
            if self.alive:
                write_log(f"{self._tag()} Scene reader error: {exc}")
        finally:
            self.close()

    def _scene_hb_loop(self) -> None:
        while self.alive:
            time.sleep(5.0)
            if not self.alive or self.scene_sock is None:
                break
            try:
                now_ms = int(time.time() * 1000)
                with self.scene_send_lock:
                    seq = self.scene_tx_seq
                    self.scene_tx_seq = (self.scene_tx_seq + 1) & 0xFFFFFFFF
                    hdr = struct.pack("<HBHHI", 0, 3, 12, 12, seq)
                    body = struct.pack("<QI", now_ms, 1)
                    self.scene_sock.sendall(hdr + body)
            except Exception:
                break

    def handle_udp_datagram(self, dgram: bytes, peer_addr: Tuple[str, int]) -> None:
        """Process an inbound UDP datagram routed to this conn_id."""
        if not self.alive or not self.handshake_ok:
            return
        try:
            _, seq, inner_type, payload = self.crypto.decrypt_udp(dgram)
        except SilverGateError as exc:
            write_log(f"{self._tag()} UDP decrypt error from {peer_addr}: {exc}")
            with state_lock:
                gate_stats["last_error"] = str(exc)
            return

        self.client_udp_addr = peer_addr
        if inner_type == UDP_HB_REQ:
            with state_lock:
                gate_stats["udp_hb_rx"] += 1
            if len(payload) < 8:
                write_log(f"{self._tag()} UDP HB req too short: {len(payload)}B")
                return
            client_ts = struct.unpack(">Q", payload[:8])[0]
            if self.udp_sock is not None:
                with self.client_udp_send_lock:
                    ack = self.crypto.build_udp_hb_ack(client_ts)
                    self.udp_sock.sendto(ack, peer_addr)
            if seq == 0:
                write_log(
                    f"{self._tag()} UDP channel registered from {peer_addr} (first HB acked)"
                )
        elif inner_type == UDP_PROTO:
            with state_lock:
                gate_stats["udp_proto_rx"] += 1
            try:
                self._send_scene_proto(payload, via="UDP")
            except Exception as exc:
                write_log(f"{self._tag()} UDP proto forward failed: {exc}")
        else:
            write_log(
                f"{self._tag()} UDP unknown inner_type={inner_type} seq={seq} len={len(payload)}"
            )

    def run(self) -> None:
        """Execute silver-gate-v1 TCP handshake and steady-state packet pump."""
        try:
            self.client_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.client_sock.settimeout(20.0)
            with state_lock:
                gate_stats["handshakes_started"] += 1
            write_log(f"{self._tag()} New native TCP connection from {self.client_addr}")

            # 1. Receive ClientHello (msg_type=1, plaintext, 34B)
            frame = read_tcp_frame(self.client_sock)
            if frame is None:
                write_log(f"{self._tag()} Client closed before ClientHello")
                with state_lock:
                    gate_stats["handshakes_failed"] += 1
                return
            msg_type, body = frame
            if msg_type != MSG_CLIENT_HELLO:
                raise SilverGateError(
                    f"expected ClientHello (1), got msg_type={msg_type} len={len(body)}"
                )
            sh_frame = self.crypto.handle_client_hello(body)
            write_log(
                f"{self._tag()} ClientHello OK (client_pk={self.crypto.client_pk[:8].hex()}..., "
                f"udp_port={self.udp_port})"
            )

            # 2. Send ServerHello (msg_type=2, plaintext, 48B body -> 53B wire)
            with self.client_tcp_send_lock:
                self.client_sock.sendall(sh_frame)

            # 3. Receive ClientFinished (msg_type=3, encrypted seq=0, 17B plaintext)
            frame = read_tcp_frame(self.client_sock)
            if frame is None:
                raise SilverGateError("client closed before ClientFinished")
            msg_type, body = frame
            if msg_type != MSG_CLIENT_FINISHED:
                raise SilverGateError(
                    f"expected ClientFinished (3), got msg_type={msg_type} len={len(body)}"
                )
            conn_type, client_token = self.crypto.handle_client_finished(body)
            write_log(
                f"{self._tag()} ClientFinished OK (conn_type={conn_type}, "
                f"token={client_token[:4].hex()}...)"
            )

            # 4. Connect to scene backend BEFORE sending ServerFinished so we are immediately
            #    ready to forward the client's first packet (CS_REQ_ACC_LOGIN) and never race
            #    against scene startup/SET_MODE_ACK.
            self._connect_scene_backend()

            # 5. Send ServerFinished (msg_type=4, encrypted seq=0, 20B plaintext)
            #    Send under client_tcp_send_lock BEFORE starting scene reader so seq=0
            #    is guaranteed to hit the wire before any seq>=1 Proto/HB frame!
            with self.client_tcp_send_lock:
                sf_frame = self.crypto.build_server_finished()
                self.client_sock.sendall(sf_frame)

            self.handshake_ok = True
            self.client_sock.settimeout(None)
            with state_lock:
                gate_stats["handshakes_ok"] += 1
            write_log(f"{self._tag()} Handshake COMPLETE (ServerFinished sent, seq=0)")

            # Start scene reader & keepalive threads now that ServerFinished (seq=0) has been sent
            threading.Thread(target=self._scene_reader_loop, daemon=True).start()
            threading.Thread(target=self._scene_hb_loop, daemon=True).start()
            self.mode_ack_event.wait(timeout=0.05)

            # 6. Steady-state client->server TCP loop
            while self.alive:
                frame = read_tcp_frame(self.client_sock)
                if frame is None:
                    write_log(f"{self._tag()} Client TCP closed (EOF)")
                    break
                msg_type, body = frame
                if msg_type not in (MSG_PROTO, MSG_HEARTBEAT):
                    raise SilverGateError(
                        f"unexpected post-handshake msg_type={msg_type} len={len(body)}"
                    )
                seq, plaintext = self.crypto.decrypt_tcp(msg_type, body)
                if msg_type == MSG_HEARTBEAT:
                    with state_lock:
                        gate_stats["tcp_hb_rx"] += 1
                    self._send_client_tcp_hb_ack()
                elif msg_type == MSG_PROTO:
                    self._send_scene_proto(plaintext, via="TCP")
        except Exception as exc:
            if not self.handshake_ok:
                with state_lock:
                    gate_stats["handshakes_failed"] += 1
                    gate_stats["last_error"] = str(exc)
            elif self.alive:
                with state_lock:
                    gate_stats["last_error"] = str(exc)
            if self.alive:
                write_log(f"{self._tag()} Session error: {exc}")
        finally:
            self.close()

    def close(self) -> None:
        with self.close_lock:
            if not self.alive:
                return
            self.alive = False
        with state_lock:
            gate_sessions.pop(self.conn_id, None)
        for sock in (self.client_sock, self.scene_sock):
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except Exception:
                    pass
                try:
                    sock.close()
                except Exception:
                    pass
        write_log(f"{self._tag()} Session closed")


class SilverGateServer:
    """Listens on TCP + UDP for native SilverNetPlugin silver-gate-v1 connections."""

    def __init__(
        self,
        host: str,
        port: int,
        scene_host: str,
        scene_port: int,
        enable_udp: bool = True,
    ):
        self.host = host
        self.port = port
        self.scene_host = scene_host
        self.scene_port = scene_port
        self.enable_udp = enable_udp

        self._stop_event = threading.Event()
        self._conn_id_lock = threading.Lock()
        self._next_conn_id = (int(time.time()) << 20) | 1

        self.tcp_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.tcp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.tcp_sock.bind((self.host, self.port))
        self.tcp_sock.listen(64)
        self.tcp_sock.settimeout(0.5)
        self.actual_port = self.tcp_sock.getsockname()[1]

        self.udp_sock: Optional[socket.socket] = None
        self.actual_udp_port = 0
        if self.enable_udp:
            try:
                us = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                us.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                us.bind((self.host, self.actual_port))
                us.settimeout(0.5)
                self.udp_sock = us
                self.actual_udp_port = us.getsockname()[1]
            except OSError as exc:
                write_log(
                    f"[GateServer] Warning: UDP bind on {self.host}:{self.actual_port} failed "
                    f"({exc}); falling back to udp_port=0"
                )
                self.udp_sock = None
                self.actual_udp_port = 0

        self._tcp_thread: Optional[threading.Thread] = None
        self._udp_thread: Optional[threading.Thread] = None

    def _alloc_conn_id(self) -> int:
        with self._conn_id_lock:
            cid = self._next_conn_id
            self._next_conn_id += 1
            return cid

    def start(self) -> None:
        self._tcp_thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._tcp_thread.start()
        if self.udp_sock is not None:
            self._udp_thread = threading.Thread(target=self._udp_loop, daemon=True)
            self._udp_thread.start()
        write_log(
            f"SilverGate v1 listening on tcp://{self.host}:{self.actual_port} "
            f"(udp_port={self.actual_udp_port}) -> Scene TCP {self.scene_host}:{self.scene_port}"
        )

    def _accept_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                client_sock, client_addr = self.tcp_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            cid = self._alloc_conn_id()
            sess = NativeGateSession(
                conn_id=cid,
                client_sock=client_sock,
                client_addr=client_addr,
                scene_host=self.scene_host,
                scene_port=self.scene_port,
                udp_port=self.actual_udp_port,
                udp_sock=self.udp_sock,
            )
            with state_lock:
                gate_sessions[cid] = sess
            threading.Thread(target=sess.run, daemon=True).start()

    def _udp_loop(self) -> None:
        assert self.udp_sock is not None
        while not self._stop_event.is_set():
            try:
                dgram, peer_addr = self.udp_sock.recvfrom(65535)
            except socket.timeout:
                continue
            except ConnectionResetError:
                # Windows raises WSAECONNRESET on UDP socket after ICMP Port Unreachable
                continue
            except OSError:
                break
            if len(dgram) < 8:
                continue
            cid = struct.unpack(">Q", dgram[:8])[0]
            with state_lock:
                sess = gate_sessions.get(cid)
            if sess is not None:
                sess.handle_udp_datagram(dgram, peer_addr)

    def stop(self) -> None:
        self._stop_event.set()
        for sock in (self.tcp_sock, self.udp_sock):
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
        with state_lock:
            active = list(gate_sessions.values())
        for sess in active:
            sess.close()


# ---------------------------------------------------------------------------
# Legacy HTTP <-> Roze TCP Bridge (kept for backward compatibility & helper APIs)
# ---------------------------------------------------------------------------

class BridgeSession:
    def __init__(self, sid: str, ip: str, port: int):
        self.sid = sid
        self.ip = ip
        self.port = port
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.sock.settimeout(5.0)
        self.sock.connect((ip, port))
        self.sock.settimeout(None)

        self.alive = True
        self.tx_seq = 0
        self.send_lock = threading.Lock()
        self.cond = threading.Condition()
        self.rx_queue = [("E", "1"), ("E", "2")]
        self.chunk_buf = bytearray()
        self.got_mode_ack = False

        threading.Thread(target=self._reader_loop, daemon=True).start()
        threading.Thread(target=self._hb_loop, daemon=True).start()

    def _reader_loop(self):
        try:
            while self.alive:
                hdr = recv_exact(self.sock, 11)
                if not hdr:
                    break
                unk0, opcode, enc_len, dec_len, seq = struct.unpack("<HBHHI", hdr)
                payload = recv_exact(self.sock, enc_len) if enc_len > 0 else b""
                if enc_len > 0 and len(payload) < enc_len:
                    break
                if opcode == 8:
                    ret_code = payload[0] if len(payload) >= 1 else -1
                    mode_code = payload[1] if len(payload) >= 2 else -1
                    write_log(f"[Session {self.sid}] SET_MODE_ACK ret={ret_code} mode={mode_code}")
                    with self.cond:
                        self.got_mode_ack = True
                        self.cond.notify_all()
                elif opcode == 2:
                    cmd_id = extract_cs_cmd_id(payload)
                    write_log(f"[Session {self.sid}] RX PROTO seq={seq} len={len(payload)} cmd={cmd_id}")
                    with state_lock:
                        rx_cmds.append(cmd_id)
                    with self.cond:
                        self.rx_queue.append(("M", payload.hex()))
                        self.cond.notify_all()
                elif opcode == 3:
                    pass
                else:
                    write_log(f"[Session {self.sid}] RX opcode={opcode} len={len(payload)}")
        except Exception as e:
            if self.alive:
                write_log(f"[Session {self.sid}] Reader exception: {e}")
        finally:
            if self.alive:
                self.alive = False
                write_log(f"[Session {self.sid}] TCP connection closed -> LinkDown")
                with self.cond:
                    self.rx_queue.append(("E", "4"))
                    self.cond.notify_all()
            try:
                self.sock.close()
            except Exception:
                pass

    def _hb_loop(self):
        while self.alive:
            time.sleep(5.0)
            if not self.alive:
                break
            try:
                now_ms = int(time.time() * 1000)
                with self.send_lock:
                    hdr = struct.pack("<HBHHI", 0, 3, 12, 12, self.tx_seq)
                    self.tx_seq = (self.tx_seq + 1) & 0xFFFFFFFF
                    body = struct.pack("<QI", now_ms, 1)
                    self.sock.sendall(hdr + body)
            except Exception:
                break

    def send_proto(self, payload: bytes) -> None:
        if not self.alive:
            raise RuntimeError("session not alive")
        plen = len(payload)
        cmd_id = extract_cs_cmd_id(payload)
        with self.send_lock:
            seq = self.tx_seq
            self.tx_seq = (self.tx_seq + 1) & 0xFFFFFFFF
            hdr = struct.pack("<HBHHI", 0, 2, plen, plen, seq)
            self.sock.sendall(hdr + payload)
        write_log(f"[Session {self.sid}] TX PROTO seq={seq} len={plen} cmd={cmd_id}")
        with state_lock:
            tx_cmds.append(cmd_id)

    def drain_lines(self, wait_ms: float = 0.0) -> str:
        with self.cond:
            if not self.rx_queue and wait_ms > 0 and self.alive:
                self.cond.wait(timeout=wait_ms / 1000.0)
            items = list(self.rx_queue)
            self.rx_queue.clear()
        lines = ["OK"]
        for kind, val in items:
            lines.append(f"{kind}:{val}")
        return "\n".join(lines) + "\n"

    def close(self):
        self.alive = False
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass


class BridgeHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class BridgeHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        return

    def _reply_text(self, status: int, body: str, content_type: str = "text/plain; charset=utf-8"):
        raw = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/client_log":
            msg = qs.get("msg", [""])[0]
            write_log(f"[ClientLua] {msg}")
            with state_lock:
                client_logs.append(msg)
                if len(client_logs) > 200:
                    del client_logs[:50]
            self._reply_text(200, "OK\n")
            return

        if path == "/auto_enter":
            self._reply_text(200, "AUTO_ENTER:1\n" if AUTO_ENTER_MODE else "AUTO_ENTER:0\n")
            return

        if path == "/status":
            pak_cnt = 0
            if os.path.exists(PAK_KEYS_FILE):
                try:
                    with open(PAK_KEYS_FILE, "r", encoding="utf-8") as f:
                        d = json.load(f)
                        pak_cnt = sum(1 for k in d if k.replace("-", "").strip("0") != "")
                except Exception:
                    pass
            with state_lock:
                info = {
                    "active_sessions": [s for s, obj in sessions.items() if obj.alive],
                    "active_gate_sessions": [
                        {
                            "conn_id": cid,
                            "handshake_ok": obj.handshake_ok,
                            "tcp_c2s_seq": obj.crypto.tcp_c2s_seq,
                            "tcp_s2c_seq": obj.crypto.tcp_s2c_seq,
                            "udp_registered": obj.client_udp_addr is not None,
                        }
                        for cid, obj in gate_sessions.items()
                        if obj.alive
                    ],
                    "gate_stats": dict(gate_stats),
                    "tx_cmds": list(tx_cmds),
                    "rx_cmds": list(rx_cmds),
                    "world_pak_keys": pak_cnt,
                    "client_logs": list(client_logs[-50:]),
                }
            self._reply_text(
                200,
                json.dumps(info, ensure_ascii=False, indent=2),
                "application/json; charset=utf-8",
            )
            return

        if path == "/pak_keys":
            lines = ["OK"]
            if os.path.exists(PAK_KEYS_FILE):
                try:
                    with open(PAK_KEYS_FILE, "r", encoding="utf-8") as f:
                        d = json.load(f)
                    if isinstance(d, dict):
                        for guid_str, val in d.items():
                            clean_g = guid_str.replace("-", "").upper()
                            if len(clean_g) == 32 and clean_g != "0" * 32:
                                raw_k = base64.b64decode(val) if len(val) != 64 else bytes.fromhex(val)
                                b64_k = base64.b64encode(raw_k).decode("ascii")
                                hex_k = raw_k.hex().upper()
                                lines.append(f"K:{clean_g}:{b64_k}:{hex_k}")
                except Exception as e:
                    write_log(f"[/pak_keys] Error reading pak_keys.json: {e}")
            self._reply_text(200, "\n".join(lines) + "\n")
            return

        if path == "/boss_catalog":
            if os.path.exists(BOSS_CATALOG_FILE):
                with open(BOSS_CATALOG_FILE, "r", encoding="utf-8") as f:
                    self._reply_text(200, f.read(), "application/json; charset=utf-8")
            else:
                self._reply_text(404, '{"ok": false, "error": "boss_catalog.json not found"}', "application/json; charset=utf-8")
            return

        if path == "/enter_dungeon":
            sess_g = get_active_gate_session()
            if sess_g is None:
                self._reply_text(
                    503,
                    json.dumps({"ok": False, "error": "游戏尚未连接，请先启动游戏并进入大世界后再点击挑战"}, ensure_ascii=False),
                    "application/json; charset=utf-8",
                )
                return
            try:
                did = int(qs.get("id", ["0"])[0])
                times = max(1, int(qs.get("times", ["1"])[0]))
                drop_id = int(qs.get("drop_id", ["0"])[0])
            except ValueError:
                self._reply_text(
                    400,
                    json.dumps({"ok": False, "error": "无效的副本 ID 参数"}, ensure_ascii=False),
                    "application/json; charset=utf-8",
                )
                return
            if did <= 0:
                self._reply_text(
                    400,
                    json.dumps({"ok": False, "error": "缺少副本 ID"}, ensure_ascii=False),
                    "application/json; charset=utf-8",
                )
                return
            if did in BLOCKED_TEST_DUNGEONS:
                self._reply_text(
                    400,
                    json.dumps({"ok": False, "error": BLOCKED_TEST_DUNGEONS[did]}, ensure_ascii=False),
                    "application/json; charset=utf-8",
                )
                return
            global _last_boss_action_ts
            now = time.monotonic()
            with _boss_action_lock:
                if now - _last_boss_action_ts < BOSS_ACTION_COOLDOWN_SEC:
                    remain = round(BOSS_ACTION_COOLDOWN_SEC - (now - _last_boss_action_ts), 1)
                    self._reply_text(
                        429,
                        json.dumps({"ok": False, "error": f"正在切换场景中，请 {remain} 秒后再试（已防止双击卡加载）"}, ensure_ascii=False),
                        "application/json; charset=utf-8",
                    )
                    return
                _last_boss_action_ts = now
            body = pb_varint(1, did) + pb_varint(2, drop_id) + pb_varint(3, times)
            pkg = build_cs_msg_pkg(20202, body)  # CS_DUNGEONS_ENTER
            try:
                sess_g._send_scene_proto(pkg, via="BOSS_UI")
                write_log(f"[BOSS_UI] Injected CS_DUNGEONS_ENTER id={did} times={times} cid={sess_g.conn_id}")
                self._reply_text(
                    200,
                    json.dumps({"ok": True, "dungeon_id": did, "times": times, "conn_id": sess_g.conn_id}, ensure_ascii=False),
                    "application/json; charset=utf-8",
                )
            except Exception as exc:
                self._reply_text(
                    500,
                    json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False),
                    "application/json; charset=utf-8",
                )
            return

        if path == "/leave_dungeon":
            sess_g = get_active_gate_session()
            if sess_g is None:
                self._reply_text(
                    503,
                    json.dumps({"ok": False, "error": "游戏尚未连接"}, ensure_ascii=False),
                    "application/json; charset=utf-8",
                )
                return
            now = time.monotonic()
            with _boss_action_lock:
                if now - _last_boss_action_ts < BOSS_ACTION_COOLDOWN_SEC:
                    self._reply_text(
                        429,
                        json.dumps({"ok": False, "error": "正在切换场景中，请稍候再试"}, ensure_ascii=False),
                        "application/json; charset=utf-8",
                    )
                    return
                _last_boss_action_ts = now
            try:
                # Native client-side safe return to open world (mode=9997)
                ctrl_body = pb_varint(1, 100001001002) + pb_varint(3, 9997)
                sess_g._send_scene_proto(build_cs_msg_pkg(20202, ctrl_body), via="BOSS_UI")
                write_log(f"[BOSS_UI] Injected native return_world (mode=9997) cid={sess_g.conn_id}")
                self._reply_text(
                    200,
                    json.dumps({"ok": True, "action": "return_world"}, ensure_ascii=False),
                    "application/json; charset=utf-8",
                )
            except Exception as exc:
                self._reply_text(
                    500,
                    json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False),
                    "application/json; charset=utf-8",
                )
            return

        if path == "/heal_all":
            sess_g = get_active_gate_session()
            if sess_g is None:
                self._reply_text(
                    503,
                    json.dumps({"ok": False, "error": "游戏尚未连接，请先启动游戏并进入大世界"}, ensure_ascii=False),
                    "application/json; charset=utf-8",
                )
                return
            try:
                sess_g._send_scene_proto(build_cs_msg_pkg(10128, b""), via="BOSS_UI")  # CS_CHARACTER_HEAL_REQ
                write_log(f"[BOSS_UI] Injected CS_CHARACTER_HEAL_REQ (revive/heal all) cid={sess_g.conn_id}")
                self._reply_text(
                    200,
                    json.dumps({"ok": True, "action": "heal_all", "conn_id": sess_g.conn_id}, ensure_ascii=False),
                    "application/json; charset=utf-8",
                )
            except Exception as exc:
                self._reply_text(
                    500,
                    json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False),
                    "application/json; charset=utf-8",
                )
            return

        if path == "/teleport":
            sess_g = get_active_gate_session()
            if sess_g is None:
                self._reply_text(
                    503,
                    json.dumps({"ok": False, "error": "游戏尚未连接，请先进入大世界"}, ensure_ascii=False),
                    "application/json; charset=utf-8",
                )
                return
            try:
                tp_id = int(qs.get("teleport_id", ["0"])[0])
            except ValueError:
                self._reply_text(400, '{"ok": false, "error": "invalid params"}', "application/json; charset=utf-8")
                return
            if tp_id <= 0:
                self._reply_text(400, '{"ok": false, "error": "missing teleport_id"}', "application/json; charset=utf-8")
                return
            now = time.monotonic()
            with _boss_action_lock:
                if now - _last_boss_action_ts < BOSS_ACTION_COOLDOWN_SEC:
                    self._reply_text(
                        429,
                        json.dumps({"ok": False, "error": "正在传送/切换中，请稍候再试"}, ensure_ascii=False),
                        "application/json; charset=utf-8",
                    )
                    return
                _last_boss_action_ts = now
            # Native client-side TravelToTeleportPoint(tp_id) via mode=9998
            ctrl_body = pb_varint(1, tp_id) + pb_varint(3, 9998)
            try:
                sess_g._send_scene_proto(build_cs_msg_pkg(20202, ctrl_body), via="BOSS_UI")
                write_log(f"[BOSS_UI] Injected native TravelToTeleportPoint tp_id={tp_id} cid={sess_g.conn_id}")
                self._reply_text(
                    200,
                    json.dumps({"ok": True, "teleport_id": tp_id}, ensure_ascii=False),
                    "application/json; charset=utf-8",
                )
            except Exception as exc:
                self._reply_text(500, json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), "application/json; charset=utf-8")
            return

        sid = qs.get("sid", ["default"])[0]

        if path == "/connect":
            ip = qs.get("ip", [SCENE_HOST])[0]
            port = int(qs.get("port", [str(SCENE_PORT)])[0])
            with state_lock:
                old = sessions.pop(sid, None)
            if old:
                old.close()
            try:
                sess = BridgeSession(sid, ip, port)
                with sess.cond:
                    if not sess.got_mode_ack:
                        sess.cond.wait(timeout=0.05)
                with state_lock:
                    sessions[sid] = sess
                write_log(f"[Session {sid}] Connected to {ip}:{port}")
                self._reply_text(200, sess.drain_lines(0))
            except Exception as e:
                write_log(f"[Session {sid}] Connect to {ip}:{port} FAILED: {e}")
                self._reply_text(200, "OK\nE:4\n")
            return

        if path == "/disconnect":
            with state_lock:
                old = sessions.pop(sid, None)
            if old:
                old.close()
                write_log(f"[Session {sid}] Disconnected by client")
            self._reply_text(200, "OK\n")
            return

        with state_lock:
            sess = sessions.get(sid)
        if not sess:
            self._reply_text(200, "DOWN\n")
            return

        if path == "/chunk":
            hx = qs.get("hex", [""])[0]
            if hx:
                sess.chunk_buf.extend(bytes.fromhex(hx))
            self._reply_text(200, "OK\n")
            return

        if path == "/tx":
            pkts_str = qs.get("pkts", [""])[0]
            try:
                if pkts_str:
                    for hx in pkts_str.split(","):
                        if not hx:
                            continue
                        if sess.chunk_buf:
                            payload = bytes(sess.chunk_buf) + bytes.fromhex(hx)
                            sess.chunk_buf.clear()
                        else:
                            payload = bytes.fromhex(hx)
                        sess.send_proto(payload)
                self._reply_text(200, sess.drain_lines(wait_ms=20.0))
            except Exception as e:
                write_log(f"[Session {sid}] TX error: {e}")
                self._reply_text(200, "OK\nE:4\n")
            return

        if path == "/poll":
            self._reply_text(200, sess.drain_lines(wait_ms=10.0))
            return

        self._reply_text(404, "Not Found\n")


def main():
    global AUTO_ENTER_MODE, SCENE_HOST, SCENE_PORT
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=30004, help="HTTP helper & legacy bridge port")
    ap.add_argument(
        "--gate-port",
        type=int,
        default=30005,
        help="Native silver-gate-v1 TCP+UDP port (0 to disable)",
    )
    ap.add_argument("--scene-host", default="127.0.0.1", help="Upstream roze-scene-server host")
    ap.add_argument("--scene-port", type=int, default=30003, help="Upstream roze-scene-server TCP port")
    ap.add_argument("--no-udp", action="store_true", help="Disable silver-gate-v1/udp listener (advertises udp_port=0)")
    ap.add_argument("--auto-enter", action="store_true", default=True, help="Auto-trigger ConnectToSelectedServer on login (default: enabled)")
    ap.add_argument("--no-auto-enter", action="store_true", help="Disable auto-enter so user clicks server screen manually")
    args = ap.parse_args()

    AUTO_ENTER_MODE = not args.no_auto_enter
    SCENE_HOST = args.scene_host
    SCENE_PORT = args.scene_port

    gate_srv: Optional[SilverGateServer] = None
    if args.gate_port > 0:
        gate_srv = SilverGateServer(
            host=args.host,
            port=args.gate_port,
            scene_host=SCENE_HOST,
            scene_port=SCENE_PORT,
            enable_udp=not args.no_udp,
        )
        gate_srv.start()

    srv = BridgeHTTPServer((args.host, args.port), BridgeHandler)
    write_log(
        f"Roze Gateway Bridge listening on http://{args.host}:{args.port} "
        f"(gate_port={args.gate_port}) -> Scene TCP {SCENE_HOST}:{SCENE_PORT}"
    )
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if gate_srv is not None:
            gate_srv.stop()
        srv.server_close()


if __name__ == "__main__":
    sys.exit(main())
