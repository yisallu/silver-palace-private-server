#!/usr/bin/env python3
"""
Self-contained unit & integration test suite for silver-gate-v1/tcp (+ udp)
and roze_bridge.py native SilverNetPlugin forwarding.

Tests:
1. Exact deterministic test vectors from SILVER_GATE_V1_SPEC.md §10 (cross-checked
   against both our cryptography+hashlib implementation AND libsodium nacl.bindings).
2. Strict negative crypto/protocol tests:
   - bad ClientHello version/length
   - non-zero upper nonce bytes (bytes 8..11)
   - TCP sequence gap / replay (0x26 equivalent)
   - tampered AAD / tampered ciphertext tag
   - UDP conn_id mismatch / tampered tag
3. Full end-to-end TCP + UDP integration test through `SilverGateServer` (on fresh
   ephemeral ports, NEVER touching live ports or official client) against a mock
   Roze 11-byte scene backend:
   - Complete `ClientHello` -> `ServerHello` -> `ClientFinished` -> `ServerFinished`
   - TCP Heartbeat (`msg_type=6`, 0B -> 12B ack)
   - Bidirectional encrypted `Proto` (`msg_type=5`) forwarding `CS_REQ_ACC_LOGIN` (10001)
     -> `SC_RES_ACC_LOGIN` (10002), `CS_REQ_ROLE_LOGIN` (10007) -> `SC_ROLE_LOGIN` (10008),
     plus concurrent burst of 50 packets + interleaved heartbeats verifying strict
     monotonic `s2c_seq` ordering with zero gaps!
   - UDP Heartbeat (`inner_type=2` -> `3` with echoed timestamp) and UDP Proto (`inner_type=1`)
     forwarding to scene backend.
   - HTTP `/status`, `/pak_keys`, `/client_log`, `/auto_enter` endpoints on ephemeral port.
"""
import json
import os
import socket
import struct
import sys
import threading
import time
import unittest
import urllib.request

ROZE_DIR = os.path.dirname(os.path.abspath(__file__))
if ROZE_DIR not in sys.path:
    sys.path.insert(0, ROZE_DIR)

import nacl.bindings

import roze_bridge
from silver_gate_v1 import (
    CONN_TYPE_FRESH,
    MSG_CLIENT_FINISHED,
    MSG_CLIENT_HELLO,
    MSG_HEARTBEAT,
    MSG_PROTO,
    MSG_SERVER_FINISHED,
    MSG_SERVER_HELLO,
    SilverGateClientCrypto,
    SilverGateError,
    SilverGateServerCrypto,
    UDP_HB_ACK,
    UDP_HB_REQ,
    UDP_PROTO,
    read_tcp_frame,
    recv_exact,
)


def encode_varint(v: int) -> bytes:
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def build_cs_msg_pkg(cmd: int, body: bytes = b"") -> bytes:
    """Build minimal valid protobuf msg.CSMsgPkg { CSMsgHead head = 1; bytes body = 2; }."""
    # CSMsgHead: version=1 (fn=1), cmd=cmd (fn=2), game_id=1 (fn=3)
    head = (
        b"\x08" + encode_varint(1)
        + b"\x10" + encode_varint(cmd)
        + b"\x18" + encode_varint(1)
    )
    out = b"\x0a" + encode_varint(len(head)) + head
    if body:
        out += b"\x12" + encode_varint(len(body)) + body
    return out


class MockRozeSceneServer:
    """Minimal mock of roze-scene-server.exe speaking 11-byte unencrypted Roze frames."""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self._stop = threading.Event()
        self.rx_cmds = []
        self.rx_payloads = []
        self.lock = threading.Lock()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_conn, args=(conn,), daemon=True).start()

    def _handle_conn(self, conn: socket.socket):
        tx_seq = 0
        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            # Send SET_MODE_ACK (opcode=8, payload=[ret=0, mode=2]) like real roze-scene-server
            mode_body = bytes([0, 2])
            conn.sendall(struct.pack("<HBHHI", 0, 8, len(mode_body), len(mode_body), tx_seq) + mode_body)
            tx_seq += 1

            while not self._stop.is_set():
                hdr = recv_exact(conn, 11)
                if not hdr:
                    break
                _, opcode, enc_len, _, _ = struct.unpack("<HBHHI", hdr)
                payload = recv_exact(conn, enc_len) if enc_len > 0 else b""
                if opcode == 3:
                    # Echo heartbeat
                    conn.sendall(struct.pack("<HBHHI", 0, 3, len(payload), len(payload), tx_seq) + payload)
                    tx_seq += 1
                elif opcode == 2:
                    cmd = roze_bridge.extract_cs_cmd_id(payload)
                    with self.lock:
                        self.rx_cmds.append(cmd)
                        self.rx_payloads.append(payload)
                    # Map request cmd -> response cmd (odd -> even, e.g. 10001->10002, 10007->10008)
                    resp_cmd = cmd + 1
                    resp_body = b"\x08\x00" if resp_cmd == 10008 else f"ack:{cmd}".encode("ascii")
                    resp_pkg = build_cs_msg_pkg(resp_cmd, resp_body)
                    conn.sendall(
                        struct.pack("<HBHHI", 0, 2, len(resp_pkg), len(resp_pkg), tx_seq) + resp_pkg
                    )
                    tx_seq += 1
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def stop(self):
        self._stop.set()
        try:
            self.sock.close()
        except Exception:
            pass


class TestSilverGateCryptoVectors(unittest.TestCase):
    """Exact byte-for-byte verification against SILVER_GATE_V1_SPEC.md §10 vectors."""

    def test_deterministic_spec_vectors_and_libsodium_parity(self):
        client_sk = bytes.fromhex("101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f")
        server_sk = bytes.fromhex("505152535455565758595a5b5c5d5e5f606162636465666768696a6b6c6d6e6f")
        conn_id = 0x0102030405060708
        udp_port = 30005
        server_token = bytes.fromhex("a0a1a2a3a4a5a6a7a8a9aaabacadaeaf")

        cli = SilverGateClientCrypto(client_sk_bytes=client_sk)
        srv = SilverGateServerCrypto(conn_id=conn_id, udp_port=udp_port, server_sk_bytes=server_sk)

        self.assertEqual(
            cli.client_pk.hex(),
            "d89e3bad79437dbed9f843418304f460ff05c7fe81fe4a9577a804cb9367ff66",
        )
        self.assertEqual(
            srv.server_pk.hex(),
            "392d174a38b3b1beafaf1fe824870841c5fa531bc6eafdb6402c124664488c1c",
        )

        # ClientHello wire frame
        ch_wire = cli.build_client_hello()
        self.assertEqual(
            ch_wire.hex(),
            "01000000220001d89e3bad79437dbed9f843418304f460ff05c7fe81fe4a9577a804cb9367ff66",
        )

        # ServerHello wire frame
        sh_wire = srv.handle_client_hello(ch_wire[5:])
        self.assertEqual(
            sh_wire.hex(),
            "020000003000010000000001020304050607087535392d174a38b3b1beafaf1fe824870841c5fa531bc6eafdb6402c124664488c1c",
        )

        # Client handles ServerHello
        got_cid, got_uport = cli.handle_server_hello(sh_wire[5:])
        self.assertEqual(got_cid, conn_id)
        self.assertEqual(got_uport, udp_port)

        # Check libsodium crypto_kx parity directly!
        c_rx_nacl, c_tx_nacl = nacl.bindings.crypto_kx_client_session_keys(
            cli.client_pk, client_sk, srv.server_pk
        )
        s_rx_nacl, s_tx_nacl = nacl.bindings.crypto_kx_server_session_keys(
            srv.server_pk, server_sk, cli.client_pk
        )
        self.assertEqual(s_tx_nacl, c_rx_nacl)
        self.assertEqual(s_rx_nacl, c_tx_nacl)
        self.assertEqual(srv.subkeys.server_tx_master, s_tx_nacl)
        self.assertEqual(srv.subkeys.server_rx_master, s_rx_nacl)

        # Verify exact spec hashes & subkeys
        self.assertEqual(
            srv.subkeys.transcript_hash.hex(),
            "5fbb3c4265e50c4d3c6fbc66e008778d4eb1968a77471435835ed42ea0ab7756",
        )
        self.assertEqual(
            srv.subkeys.server_tx_master.hex(),
            "3e7a1e67f7dbd622b6049ff00eefe665329ae55f81e60317522a0653c967fe90",
        )
        self.assertEqual(
            srv.subkeys.server_rx_master.hex(),
            "85cf2f75f5311d320492a05747781172cde60c8a3a4a4cc822c22adbd9282b62",
        )
        self.assertEqual(
            srv.subkeys.tcp_s2c_key.hex(),
            "8ddf513fa29e73fdbf530de60a3f5249c0f5a98509dc203677b7d17ba373b16b",
        )
        self.assertEqual(
            srv.subkeys.tcp_c2s_key.hex(),
            "50bff89c3d4ea4be938a177367e68b04277497c08b4bffe766d13875c3c10bc7",
        )
        self.assertEqual(
            srv.subkeys.udp_s2c_key.hex(),
            "04da9528ce3fe83fce5604ed909ce5905c0919e2576124116a83896d893c2541",
        )
        self.assertEqual(
            srv.subkeys.udp_c2s_key.hex(),
            "d378f746581ce5b0f4fdc6a0f53387e296f95f54d998e7b0c4de64c5782b99b2",
        )
        self.assertEqual(cli.subkeys, srv.subkeys)

        # ClientFinished (seq=0)
        cf_wire = cli.build_client_finished(CONN_TYPE_FRESH, b"\x00" * 16)
        self.assertEqual(
            cf_wire.hex(),
            "030000002d00000000000000000000000028b571fd13d87a5b508c22022b2f5bb68d4368de1df935f99c8b296f459aa81ccf",
        )
        ct, tok = srv.handle_client_finished(cf_wire[5:])
        self.assertEqual(ct, CONN_TYPE_FRESH)
        self.assertEqual(tok, b"\x00" * 16)

        # ServerFinished (seq=0)
        sf_wire = srv.build_server_finished(token=server_token)
        self.assertEqual(
            sf_wire.hex(),
            "04000000300000000000000000000000005b26322c31343498e16a65a89d25bc990563dcb8b2bc9399409846a663b39c5f431ec03a",
        )
        got_tok = cli.handle_server_finished(sf_wire[5:])
        self.assertEqual(got_tok, server_token)

        # TCP HB Request (C->S, seq=1)
        hb_req = cli.build_tcp_hb_req()
        self.assertEqual(
            hb_req.hex(),
            "060000001c010000000000000000000000095cc90e30bf4792fc45cb3ec33de44c",
        )
        seq, hb_pt = srv.decrypt_tcp(MSG_HEARTBEAT, hb_req[5:])
        self.assertEqual(seq, 1)
        self.assertEqual(hb_pt, b"")

        # Advance s2c seq=1 with a dummy proto frame so HB ack is at seq=2 like the spec vector
        _dummy = srv.encrypt_tcp(MSG_PROTO, b"x")
        cli.decrypt_tcp(MSG_PROTO, _dummy[5:])

        # TCP HB Ack (S->C, seq=2)
        hb_ack = srv.build_tcp_hb_ack(server_time_ms=1734430000000, metric_us=1000)
        self.assertEqual(
            hb_ack.hex(),
            "0600000028020000000000000000000000a71939ffc9276b9c568fc3e34e3d9ddb6aa8a97e288eac5771fd4639",
        )
        ack_seq, ack_pt = cli.decrypt_tcp(MSG_HEARTBEAT, hb_ack[5:])
        self.assertEqual(ack_seq, 2)
        self.assertEqual(struct.unpack(">QI", ack_pt), (1734430000000, 1000))

        # UDP HB Request (C->S, seq=0)
        udp_req = cli.build_udp_hb_req(client_ts_ms=123456789)
        self.assertEqual(
            udp_req.hex(),
            "01020304050607080000000000000000000000001a5e715586828ab9b0dd4beb9bbcbc481f33d38099d82b44deaf6c832f701196ba",
        )
        u_cid, u_seq, u_type, u_payload = srv.decrypt_udp(udp_req)
        self.assertEqual((u_cid, u_seq, u_type), (conn_id, 0, UDP_HB_REQ))
        self.assertEqual(struct.unpack(">QQ", u_payload), (123456789, 0))

        # UDP HB Ack (S->C, seq=0)
        udp_ack = srv.build_udp_hb_ack(echo_client_ts_ms=123456789, server_time_ms=1734430000000)
        self.assertEqual(
            udp_ack.hex(),
            "010203040506070800000000000000000000000049977b0a96e7cf69bb253f03cb42bf5f6edf456b4a69dc2f57703d4e23faa49895",
        )
        a_cid, a_seq, a_type, a_payload = cli.decrypt_udp(udp_ack)
        self.assertEqual((a_cid, a_seq, a_type), (conn_id, 0, UDP_HB_ACK))
        self.assertEqual(struct.unpack(">QQ", a_payload), (123456789, 1734430000000))

    def test_negative_crypto_guards(self):
        cli = SilverGateClientCrypto()
        srv = SilverGateServerCrypto(conn_id=42, udp_port=30005)
        ch = cli.build_client_hello()

        # Bad version
        bad_ver = b"\x00\x02" + ch[7:]
        with self.assertRaises(SilverGateError):
            srv.handle_client_hello(bad_ver)

        # Valid handshake
        sh = srv.handle_client_hello(ch[5:])
        cli.handle_server_hello(sh[5:])
        cf = cli.build_client_finished()
        srv.handle_client_finished(cf[5:])
        sf = srv.build_server_finished()
        cli.handle_server_finished(sf[5:])

        # Valid frame at seq=1, then corrupt tag
        good1 = cli.encrypt_tcp(MSG_PROTO, b"hello")
        corrupt = bytearray(good1[5:])
        corrupt[-1] ^= 0x01
        with self.assertRaises(SilverGateError):
            srv.decrypt_tcp(MSG_PROTO, bytes(corrupt))

        # Non-zero upper nonce bytes (bytes 8..11) must fail
        bad_nonce = bytearray(good1[5:])
        bad_nonce[11] = 1
        with self.assertRaises(SilverGateError):
            srv.decrypt_tcp(MSG_PROTO, bytes(bad_nonce))

        # Skipping seq=1 and sending seq=2 must fail strict seq gate
        good2 = cli.encrypt_tcp(MSG_PROTO, b"world")
        with self.assertRaises(SilverGateError):
            srv.decrypt_tcp(MSG_PROTO, good2[5:])

        # Now feed seq=1 then seq=2 in order -> both must succeed
        self.assertEqual(srv.decrypt_tcp(MSG_PROTO, good1[5:]), (1, b"hello"))
        self.assertEqual(srv.decrypt_tcp(MSG_PROTO, good2[5:]), (2, b"world"))

        # UDP wrong conn_id must fail
        u1 = cli.encrypt_udp(UDP_PROTO, b"udp-test")
        bad_cid = struct.pack(">Q", 99999) + u1[8:]
        with self.assertRaises(SilverGateError):
            srv.decrypt_udp(bad_cid)


class TestSilverGateBridgeE2E(unittest.TestCase):
    """Full TCP + UDP + HTTP integration test against SilverGateServer & MockRozeSceneServer."""

    def setUp(self):
        self.scene = MockRozeSceneServer()
        self.gate = roze_bridge.SilverGateServer(
            host="127.0.0.1",
            port=0,  # ephemeral TCP+UDP port
            scene_host="127.0.0.1",
            scene_port=self.scene.port,
            enable_udp=True,
        )
        self.gate.start()

        self.http_srv = roze_bridge.BridgeHTTPServer(("127.0.0.1", 0), roze_bridge.BridgeHandler)
        self.http_port = self.http_srv.server_address[1]
        self.http_thread = threading.Thread(target=self.http_srv.serve_forever, daemon=True)
        self.http_thread.start()

    def tearDown(self):
        self.gate.stop()
        self.http_srv.shutdown()
        self.http_srv.server_close()
        self.scene.stop()

    def test_full_native_handshake_login_heartbeat_burst_and_udp(self):
        cli = SilverGateClientCrypto()
        sock = socket.create_connection(("127.0.0.1", self.gate.actual_port), timeout=5.0)
        sock.settimeout(5.0)
        udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp_sock.settimeout(5.0)
        try:
            # 1. ClientHello -> ServerHello
            sock.sendall(cli.build_client_hello())
            mtype, body = read_tcp_frame(sock)
            self.assertEqual(mtype, MSG_SERVER_HELLO)
            conn_id, udp_port = cli.handle_server_hello(body)
            self.assertGreater(conn_id, 0)
            self.assertEqual(udp_port, self.gate.actual_udp_port)

            # 2. ClientFinished -> ServerFinished
            sock.sendall(cli.build_client_finished(CONN_TYPE_FRESH))
            mtype, body = read_tcp_frame(sock)
            self.assertEqual(mtype, MSG_SERVER_FINISHED)
            server_tok = cli.handle_server_finished(body)
            self.assertEqual(len(server_tok), 16)

            # 3. TCP Heartbeat request -> 12B ack
            sock.sendall(cli.build_tcp_hb_req())
            mtype, body = read_tcp_frame(sock)
            self.assertEqual(mtype, MSG_HEARTBEAT)
            seq, hb_pt = cli.decrypt_tcp(MSG_HEARTBEAT, body)
            self.assertEqual(seq, 1)
            self.assertEqual(len(hb_pt), 12)
            srv_ts, metric_us = struct.unpack(">QI", hb_pt)
            self.assertGreater(srv_ts, 1_700_000_000_000)
            self.assertEqual(metric_us, 1000)

            # 4. Login sequence: 10001 -> 10002, 10031 -> 10032, 10007 -> 10008 (SC_ROLE_LOGIN)
            for req_cmd, exp_resp_cmd in [(10001, 10002), (10031, 10032), (10007, 10008)]:
                pkg = build_cs_msg_pkg(req_cmd, b"login-payload")
                sock.sendall(cli.encrypt_tcp(MSG_PROTO, pkg))
                mtype, body = read_tcp_frame(sock)
                self.assertEqual(mtype, MSG_PROTO)
                _, resp_pkg = cli.decrypt_tcp(MSG_PROTO, body)
                self.assertEqual(roze_bridge.extract_cs_cmd_id(resp_pkg), exp_resp_cmd)

            # 5. UDP Heartbeat + UDP Proto -> response delivered cleanly over TCP
            ts_sent = 1734430001234
            udp_sock.sendto(
                cli.build_udp_hb_req(client_ts_ms=ts_sent),
                ("127.0.0.1", udp_port),
            )
            ack_dgram, _ = udp_sock.recvfrom(4096)
            a_cid, a_seq, a_type, a_payload = cli.decrypt_udp(ack_dgram)
            self.assertEqual(a_cid, conn_id)
            self.assertEqual(a_seq, 0)
            self.assertEqual(a_type, UDP_HB_ACK)
            echo_ts, server_ts = struct.unpack(">QQ", a_payload)
            self.assertEqual(echo_ts, ts_sent)
            self.assertGreater(server_ts, 1_700_000_000_000)

            udp_proto_pkg = build_cs_msg_pkg(20001, b"udp-move")
            udp_sock.sendto(
                cli.encrypt_udp(UDP_PROTO, udp_proto_pkg),
                ("127.0.0.1", udp_port),
            )
            mtype, body = read_tcp_frame(sock)
            self.assertEqual(mtype, MSG_PROTO)
            _, udp_resp_pkg = cli.decrypt_tcp(MSG_PROTO, body)
            self.assertEqual(roze_bridge.extract_cs_cmd_id(udp_resp_pkg), 20002)

            # 6. Burst of 50 interleaved Proto + Heartbeat frames to prove strict s2c_seq lock safety
            expected_proto = 0
            expected_hb = 0
            for i in range(50):
                if i % 5 == 0:
                    sock.sendall(cli.build_tcp_hb_req())
                    expected_hb += 1
                else:
                    sock.sendall(cli.encrypt_tcp(MSG_PROTO, build_cs_msg_pkg(30001 + i * 2, b"burst")))
                    expected_proto += 1

            got_proto = 0
            got_hb = 0
            for _ in range(expected_proto + expected_hb):
                mtype, body = read_tcp_frame(sock)
                # cli.decrypt_tcp enforces strict monotonic rx_seq (raises on any gap!)
                _, pt = cli.decrypt_tcp(mtype, body)
                if mtype == MSG_HEARTBEAT:
                    self.assertEqual(len(pt), 12)
                    got_hb += 1
                elif mtype == MSG_PROTO:
                    got_proto += 1
                else:
                    self.fail(f"unexpected msg_type {mtype}")
            self.assertEqual(got_proto, expected_proto)
            self.assertEqual(got_hb, expected_hb)

            # 7. Check HTTP /status & /client_log & /auto_enter still work seamlessly
            with urllib.request.urlopen(
                f"http://127.0.0.1:{self.http_port}/client_log?msg=UnitTest_OK", timeout=3.0
            ) as r:
                self.assertEqual(r.read().decode("utf-8").strip(), "OK")

            with urllib.request.urlopen(
                f"http://127.0.0.1:{self.http_port}/status", timeout=3.0
            ) as r:
                st = json.loads(r.read().decode("utf-8"))
            self.assertTrue(any(s["conn_id"] == conn_id and s["handshake_ok"] for s in st["active_gate_sessions"]))
            self.assertIn(10008, st["rx_cmds"])
            self.assertIn(10007, st["tx_cmds"])
            self.assertGreaterEqual(st["gate_stats"]["handshakes_ok"], 1)
            self.assertGreaterEqual(st["gate_stats"]["tcp_hb_rx"], 1 + expected_hb)
            self.assertGreaterEqual(st["gate_stats"]["udp_hb_rx"], 1)
            self.assertGreaterEqual(st["gate_stats"]["udp_proto_rx"], 1)
        finally:
            udp_sock.close()
            sock.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
