# Silver Palace `silver-gate-v1` Wire Protocol Specification

> **Target Binary**: `SilverPalaceClient-Win64-Shipping.exe` (Silver Palace Global 1.0.1.x, `SilverNetPlugin` + `UNetForCommon`)
> **Verification Method**: Static & runtime-decrypted x64 disassembly (`silvernet_code.bin`, base RVA `0x04937000`, `ImageBase = 0x140000000`) cross-checked against official client runtime log (`netsilver_20261217.log`) and live Python cryptographic self-tests.
> **Purpose**: Byte-exact specification for implementing the server side of `silver-gate-v1/tcp` (and optional `silver-gate-v1/udp`) in `roze_bridge.py` (`127.0.0.1:30005`), allowing the native C++ `UNetForCommon` / `UNetForSilver` (`SilverNetPlugin`) pipeline to receive `SC_ROLE_LOGIN` (`cmd = 10008 / 0x2718`, `ret_code = 0`) and trigger `UPakMountExt::OnRoleLoginSuccess` -> `TryMountWorldPaks`.

---

## 1. Installed Python Crypto Primitives (`C:\Python313\python.exe`)

All required primitives are already installed in `C:\Python313\python.exe` (no `pip install` needed):

| Library | Version | Recommended Usage |
|---|---|---|
| `cryptography` | `50.0.0` | `X25519PrivateKey` / `X25519PublicKey` + `AESGCM` (hardware AES-NI) |
| `nacl` (PyNaCl) | `1.6.2` | `nacl.bindings.crypto_kx_keypair`, `crypto_kx_server_session_keys`, `crypto_kx_client_session_keys` (literally calls the same libsodium functions used by the game client!) |
| `hashlib` | stdlib (Python 3.13) | `hashlib.blake2b(..., digest_size=32, key=...)` |
| `Crypto` / `Cryptodome` | `3.23.0` | Available as fallback (not needed when using `cryptography` + `hashlib`) |

---

## 2. Protocol Overview & Zero-Pinning Property

- `SilverNetPlugin` uses **ephemeral X25519** (`libsodium` `crypto_kx_*`) + **BLAKE2b** key derivation + **AES-256-GCM** (`libsodium` `crypto_aead_aes256gcm_*`) with **zero TLS, zero server certificates, and zero static server public-key pinning**.
- Every connection uses a freshly generated ephemeral server X25519 keypair.
- Gate protocol mode (`FSocketWorker::bGateProtocol` at `worker+0x144`) is **always enabled (`true`)** for both `SilverConnectionTcp` and `SilverConnection` (UDP) via vtable slot `+0xc8` -> `0x00b9c4f0` (`mov al, 1; ret`) regardless of the Lua `Config.EncryptType` argument passed to `Init_CPP`.

---

## 3. TCP Stream Framing

There is **NO** extra 4-byte outer length prefix on the TCP stream. Verified in `TCP_Packetizer` (`0x04941e90`), `BuildOutboundFrame` (`0x04940f80`), `PumpSend` (`0x049510f8`), and `FSocketWorker::HandleGateTcpPacket` (`0x04947980`).

Every TCP frame on the wire has a **5-byte header** immediately followed by `body_len` bytes:

```text
+---------------+--------------------+------------------------+
| msg_type (1B) | body_len (4B BE)   | body (body_len bytes)  |
+---------------+--------------------+------------------------+
```

- `msg_type`: `uint8` (`0` is invalid and immediately disconnects with reason `0x23`).
- `body_len`: `uint32` big-endian (`>I`).
- Max packetizer frame size: `5 + body_len <= MaxMsgPkgSize + 5` (returning `-1` disconnects if exceeded; `0` waits for more bytes).
- When encrypted (`msg_type` in `{3, 4, 5, 6}`), `body_len = 12 (nonce) + len(plaintext) + 16 (GCM tag) = len(plaintext) + 28` (minimum `28` bytes = `0x1c`).

### TCP `msg_type` Table

| `msg_type` | Name | Direction | Encrypted? | Sequence Counter | Notes |
|---:|---|---|---|---|---|
| `1` | `ClientHello` | C -> S | Plaintext | N/A | Only outbound type allowed before keys are installed (`0x04941174`) |
| `2` | `ServerHello` | S -> C | Plaintext | N/A | Only inbound type allowed before keys are installed (`0x0494833a`) |
| `3` | `ClientFinished` | C -> S | AES-256-GCM (`tcp_c2s_key`) | `c2s_seq = 0` | Always first encrypted C->S frame |
| `4` | `ServerFinished` | S -> C | AES-256-GCM (`tcp_s2c_key`) | `s2c_seq = 0` | Always first encrypted S->C frame |
| `5` | `Proto` | C <-> S | AES-256-GCM | `seq >= 1` | Raw `msg.CSMsgPkg` protobuf bytes (zero extra framing!) |
| `6` | `Heartbeat` | C <-> S | AES-256-GCM | `seq >= 1` | C->S: 0B plaintext; S->C: 12B plaintext (**must reply** to prevent keepalive timeout!) |

---

## 4. Handshake Sequence & Wire Layouts

```text
Client (SilverNetPlugin)                         Server (roze_bridge.py :30005)
------------------------                         ------------------------------
[Generate ephemeral X25519 (c_pk, c_sk)]
  ---- msg_type=1 ClientHello (plaintext, 34B) ---->
                                                 [Generate ephemeral X25519 (s_pk, s_sk)]
                                                 [Assign uint64 conn_id, uint16 udp_port]
  <--- msg_type=2 ServerHello (plaintext, 48B) -----
[Derive rx/tx master + transcript + 4 subkeys]   [Derive rx/tx master + transcript + 4 subkeys]
[Install TCP keys, tx_seq=0, rx_seq=0]           [Install TCP keys, c2s_seq=0, s2c_seq=0]
  ---- msg_type=3 ClientFinished (GCM, seq=0) ----->
                                                 [Verify c2s_seq==0, decrypt 17B]
  <--- msg_type=4 ServerFinished (GCM, seq=0) ------
[Verify s2c_seq==0, decrypt 20B, save token]
[Emit TCP Connected -> Lua OnConnectSuc]
[Trigger UNetForSilver::OnTcpHandshakeOk -> UdpCreateAndConnect]
  <=== msg_type=5 Proto / msg_type=6 Heartbeat ====>
```

### 4.1 `ClientHello` (`msg_type = 1`, Plaintext, C -> S)
Verified in `SilverConnectionTcp::SendClientHello` (`0x04952b00..0x04952b8c`).

- Wire frame length: `5 + 34 = 39` bytes (`body_len = 0x22 = 34`).
- Body (`34` bytes, saved verbatim by client at `this+0x184` as `client_hello_body`):

| Offset | Size | Type | Value / Description |
|---:|---:|---|---|
| `0` | `2` | `uint16 BE` (`>H`) | `version = 1` (bytes `00 01`; `mov word ptr [rsi+0x184], 0x100` on x86 LE) |
| `2` | `32` | `bytes[32]` | `client_pk` (ephemeral X25519 public key from `crypto_kx_keypair`) |

### 4.2 `ServerHello` (`msg_type = 2`, Plaintext, S -> C)
Verified in `SilverConnectionTcp::OnPktServerHello` (`0x0494ca30..0x0494cb9a`).

- Wire frame length: `5 + 48 = 53` bytes (`body_len = 0x30 = 48`; exact length check at `0x0494ca9e`, else disconnect reason `0x32`).
- Body (`48` bytes, `server_hello_body`):

| Offset | Size | Type | Value / Description |
|---:|---:|---|---|
| `0` | `2` | `uint16 BE` (`>H`) | `version` — **MUST be `1`** (else disconnect reason `0x34`) |
| `2` | `4` | `uint32 BE` (`>I`) | `code` — **MUST be `0`** (else disconnect reason `0x31`) |
| `6` | `8` | `uint64 BE` (`>Q`) | `conn_id` — unique non-zero connection ID (e.g. monotonic counter or random uint64; stored at `this+0x100` and used as UDP AAD) |
| `14` | `2` | `uint16 BE` (`>H`) | `udp_port` — UDP port on the same host IP (see §7 for `udp_port` recommendation) |
| `16` | `32` | `bytes[32]` | `server_pk` — ephemeral X25519 public key |

### 4.3 Key Derivation
Verified in `SilverConnectionTcp::OnPktServerHello` (`0x0494cbed..0x0494ce22`) and `KeyDerive` (`0x049435b0`).

1. **X25519 Session Master Keys (`libsodium` `crypto_kx`)**:
   - Client calls `crypto_kx_client_session_keys(client_rx_master, client_tx_master, client_pk, client_sk, server_pk)` (`call 0x492bfb0` at `0x0494cbed`).
   - Server computes the mirror call `crypto_kx_server_session_keys(server_rx_master, server_tx_master, server_pk, server_sk, client_pk)`, where:
     - `server_rx_master == client_tx_master` (Client -> Server direction)
     - `server_tx_master == client_rx_master` (Server -> Client direction)
   - Exact mathematical definition (verified byte-for-byte identical between `nacl.bindings` and `cryptography` + `hashlib.blake2b`):
     ```python
     shared_secret = X25519(server_sk, client_pk)  # 32 bytes (reject all-zero!)
     h = blake2b(shared_secret + client_pk + server_pk, digest_size=64)
     # NOTE: order is ALWAYS (shared_secret || client_pk || server_pk), NOT server_pk first!
     server_tx_master = h[0:32]   # == client_rx_master (Server -> Client)
     server_rx_master = h[32:64]  # == client_tx_master (Client -> Server)
     ```
2. **Handshake Transcript Hash** (`0x0494cd07..0x0494cd77`):
   - **Unkeyed BLAKE2b-256** over the **bodies only** (**NO** 5-byte frame headers; total `34 + 48 = 82` bytes):
     ```python
     transcript_hash = blake2b(client_hello_body_34B + server_hello_body_48B, digest_size=32)
     ```
3. **4 Directional Channel Subkeys** (`KeyDerive` `0x049435b0`):
   - **Keyed BLAKE2b-256** (`key` = 32B master key, `digest_size = 32`, no salt/personalization):
   - Exact 18-byte ASCII domain labels (`r8d = 0x12 = 18`):
     - `LABEL_TCP = b"silver-gate-v1/tcp"` (`0x0a01a930`)
     - `LABEL_UDP = b"silver-gate-v1/udp"` (`0x0a01a948`)
   - Subkey table:

| Subkey Name | Direction | Master Key | Keyed BLAKE2b Input | Client `gate_ctx` Offset |
|---|---|---|---|---|
| `tcp_s2c_key` | Server -> Client (TCP) | `server_tx_master` (`client_rx`) | `b"silver-gate-v1/tcp" \|\| transcript_hash` | `+0x00` (RX) |
| `tcp_c2s_key` | Client -> Server (TCP) | `server_rx_master` (`client_tx`) | `b"silver-gate-v1/tcp" \|\| transcript_hash` | `+0x20` (TX) |
| `udp_s2c_key` | Server -> Client (UDP) | `server_tx_master` (`client_rx`) | `b"silver-gate-v1/udp" \|\| transcript_hash` | `+0x40` (RX) |
| `udp_c2s_key` | Client -> Server (UDP) | `server_rx_master` (`client_tx`) | `b"silver-gate-v1/udp" \|\| transcript_hash` | `+0x60` (TX) |

Immediately after deriving keys, the client installs `(tcp_s2c_key, tcp_c2s_key)` into the TCP socket worker via `ApplyOutboundCommand(op=1)` with `tcp_tx_seq = 0`, `tcp_rx_seq = 0`.

### 4.4 `ClientFinished` (`msg_type = 3`, Encrypted, C -> S)
Verified in `SilverConnectionTcp::OnPktServerHello` (`0x0494ce35..0x0494ce7f`).

- Encrypted with `tcp_c2s_key`, `seq = 0`, AAD = `03 00 00 00 2d` (`body_len = 17 + 28 = 45 = 0x2d`).
- Plaintext (`17` bytes = `0x11`):

| Offset | Size | Type | Value / Description |
|---:|---:|---|---|
| `0` | `1` | `uint8` | `conn_type`: `1` = fresh connection (`hasToken == 0`), `2` = reconnect (`hasToken == 1`) |
| `1` | `16` | `bytes[16]` | `reconnect_token` (16 zero bytes on fresh connect; previous server token on reconnect) |

### 4.5 `ServerFinished` (`msg_type = 4`, Encrypted, S -> C)
Verified in `SilverConnectionTcp::OnPktServerFinished` (`0x0494c430..0x0494c820`).

- Encrypted with `tcp_s2c_key`, `seq = 0`, AAD = `04 00 00 00 30` (`body_len = 20 + 28 = 48 = 0x30`).
- Plaintext (`20` bytes = `0x14`, exact length checked at `0x0494c46b`, else error `0x32`):

| Offset | Size | Type | Value / Description |
|---:|---:|---|---|
| `0` | `4` | `uint32 BE` (`>I`) | `code` — **MUST be `0`** (else disconnect reason `0x31`) |
| `4` | `16` | `bytes[16]` | `reconnect_token` — any 16 bytes (e.g. `os.urandom(16)`), stored at `this+0x1a6`, sets `hasToken = 1` |

Upon valid `ServerFinished`:
1. On fresh connect (`conn_type == 1`), client queues `UNetForSilver::OnTcpHandshakeOk(ip, udp_port, udp_keys, conn_id)` -> `UdpCreateAndConnect(...)` (`0x0494c6ab..0x0494c7f5`, `0x0494d070`).
2. Client emits TCP Connected event (`dl = 2` for fresh connect, `dl = 3` for reconnect) to `UNetForCommon` / Lua (`0x0494c803..0x0494c80e`).

---

## 5. Encrypted TCP Frame Format (AES-256-GCM)

Verified in `BuildOutboundFrame` (`0x04941367..0x049414e0`), `HandleGateTcpPacket` (`0x04947ee7..0x04948155`), and `Decrypt_4943010` (`0x04943010..0x04943120`).

```text
|<-------- 5B Header (AAD) ------->|<------------ body (body_len = 12 + len(pt) + 16) ------------>|
+---------------+------------------+--------------------+------------------------------------------+
| msg_type (1B) | body_len (4B BE) | nonce (12B)        | ciphertext (len(pt) B) || GCM tag (16B)  |
+---------------+------------------+--------------------+------------------------------------------+
```

- **Cipher**: AES-256-GCM (`crypto_aead_aes256gcm_encrypt` / `_decrypt`, standard 16-byte tag appended to ciphertext).
- **AAD**: Exact 5-byte wire header `struct.pack(">BI", msg_type, body_len)`.
- **Nonce (`12` bytes)**:
  ```python
  nonce = struct.pack("<Q", seq) + b"\x00\x00\x00\x00"
  ```
  - Bytes `0..7`: `uint64` **LITTLE-ENDIAN** sequence number (`<Q`).
  - Bytes `8..11`: **MUST be `0x00 0x00 0x00 0x00`** (`Decrypt_4943010` explicitly calls `sodium_is_zero(nonce + 8, 4)` at `0x04943043` and rejects the frame if any of bytes 8..11 are non-zero!).
- **Strict Sequence Gate (TCP)**:
  - Each direction maintains an independent 64-bit unsigned sequence counter starting at `0` (`ClientFinished` is C->S `seq=0`; `ServerFinished` is S->C `seq=0`; first `Proto` or `Heartbeat` after finished is `seq=1`, incrementing by `+1` for every encrypted TCP frame).
  - Client checks `received_seq == expected_tcp_rx_seq` (`0x0494810a`) and disconnects immediately with reason `0x26` (`gate tcp: seq gate rejected`) on **any** gap or mismatch.
  - Because `msg_type=6` (Heartbeat) shares the same TCP `seq` stream as `msg_type=5` (Proto), **all server->client encrypted TCP writes must be serialized under a single lock** so frames are written to the TCP socket in strictly ascending `s2c_seq` order.

---

## 6. TCP Heartbeat (`msg_type = 6`) & Keepalive Timeout

Verified in `TCP_slot_b8` (`0x04949cb0`), `TCP_HB_build` (`0x04956ce0`), `TCP_HB_parse` (`0x04956d00`), and `SilverConnectionTcp::OnWorkerTimeout` (`0x0494fd80..0x04950100`).

> [!IMPORTANT]
> **Implementing TCP Heartbeat acks in `roze_bridge.py` is mandatory.** If the server does not reply to TCP `msg_type=6` probes, `SilverConnectionTcp::OnWorkerTimeout` logs `tcp keepalive timeout -> treat as net cut` and `tcp ntf reconnect event of weak net (worker timeout)` and tears down the session into reconnect loop!

- **Client -> Server (`msg_type = 6`, encrypted)**:
  - Plaintext: **0 bytes (`b""`)**.
  - Wire `body_len = 28` (`0x1c`), `body = nonce(12B) || tag(16B)`.
- **Server -> Client (`msg_type = 6`, encrypted)**:
  - Plaintext: **12 bytes (`0x0c`)** exact (if `len != 12`, client logs `tcp malformed HB ack reached game thread`):

| Offset | Size | Type | Value / Description |
|---:|---:|---|---|
| `0` | `8` | `uint64 BE` (`>Q`) | `server_time_ms` (e.g. `int(time.time() * 1000)`) — stored as server time for `GetServerTimeMS_CPP` |
| `8` | `4` | `uint32 BE` (`>I`) | `server_metric_us` (e.g. `1000` or `0`) — client divides by `1000` (`mul 0x10624dd3; shr edx, 6`) and stores at `worker+0x1f0` |

---

## 7. Optional UDP Channel (`silver-gate-v1/udp`) & `udp_port` Recommendation

Verified in `UNetForSilver::OnTcpHandshakeOk` (`0x0494d070`), `UNetForSilver::UdpCreateAndConnect` (`0x04958a20`), `HandleGateUdpDatagram` (`0x049486f0`), `BuildOutboundFrame` (`0x04941827`), `UDP_HB_build` (`0x04958960`), `UDP_HB_parse` (`0x04959730`), `SilverConnection::OnWorkerGatePacket` (`0x0494e9f0`), and `SilverConnection::OnWorkerTimeout` (`0x0494fb80`).

### Behavior of `udp_port`
- After `ServerFinished` (fresh connect), `OnTcpHandshakeOk` **unconditionally** calls `UdpCreateAndConnect(tcp_ip, udp_port, udp_keys, conn_id)`.
- `SilverConnection::OnWorkerTimeout` **ONLY logs `udp net timeout`** and does **NOT** disconnect TCP (verified in both disassembly `0x0494fb80..0x0494fd59` and `netsilver_20261217.log`).
- **Recommendation for `roze_bridge.py`**:
  - **Minimal (works immediately)**: Returning `udp_port = 0` (or any non-listening port) will **NOT** break TCP or login — `ConnectInfo.lua` routes non-UDP commands over TCP, and `SilverConnection::OnWorkerTimeout` does not kill TCP. However, UDP `IsConnect_CPP(UDP)` will stay down / log `udp net timeout` periodically, and `UDPCMDid` messages (e.g. combat/movement sync if any) would fail `IsConnect_CPP(ECONNECT_TYPE_UDP)` unless UDP is active.
  - **Recommended (clean, ~30 lines of code)**: Return `udp_port = 30005` (same port number on UDP) and bind a `SOCK_DGRAM` socket on `127.0.0.1:30005` indexed by `conn_id`:
    - Reply to UDP HB request (`inner_type = 2`) with UDP HB ack (`inner_type = 3`), keeping UDP healthy with ~1 ms RTT and zero `udp net timeout` spam.
    - Forward any UDP proto datagram (`inner_type = 1`) into the same `CSMsgPkg` bridge to `roze-scene-server.exe:30003` (and if needed return responses over TCP `msg_type = 5` or UDP `inner_type = 1`).

### UDP Encrypted Datagram Wire Layout
```text
|<-- 8B Header (AAD) -->|<----------- Encrypted Body (12 + 1 + len(payload) + 16) ----------->|
+-----------------------+---------------+-----------------------------------------------------+
| conn_id (8B BE)       | nonce (12B)   | AES-256-GCM(key, nonce, [inner_type:1B || payload]) |
+-----------------------+---------------+-----------------------------------------------------+
```

- **AAD**: Exact 8-byte big-endian `conn_id` (`struct.pack(">Q", conn_id)`).
- **Nonce (`12` bytes)**: Same as TCP: `struct.pack("<Q", udp_seq) + b"\x00\x00\x00\x00"`, starting at `udp_seq = 0` per direction (`udp_c2s_key` for C->S, `udp_s2c_key` for S->C). Client enforces a replay window on inbound UDP `seq`.
- **Decrypted UDP Plaintext**: `[inner_type: uint8][payload: bytes]`:

| `inner_type` | Direction | Payload Layout |
|---:|---|---|
| `1` | C <-> S | `Proto` — raw `msg.CSMsgPkg` protobuf bytes (verified: `SilverConnection::SendUDP` passes `r9b=1` at `0x04954d40`; `SilverConnection::OnWorkerGatePacket` checks `sub edx, 1; je 0x494ed13` at `0x0494ea29`) |
| `2` | C -> S | `UDP HB Request` — `16` bytes: `[client_ts_ms: uint64 BE][0: uint64 BE]` (`0x04958960`) |
| `3` | S -> C | `UDP HB Ack` — `16` bytes: `[echo_client_ts_ms: uint64 BE][server_time_ms: uint64 BE]` (`0x04959730`; client computes `rtt = now_ms - echo_client_ts_ms`) |

---

## 8. Inner `Proto` Payload & `OnRoleLoginSuccess` (`TryMountWorldPaks`) Chain

Verified in `UNetForSilver::SendTcp` (`0x04953f50`), `SilverConnectionTcp::SendMsg` (`0x04953b10`), `SilverConnectionTcp::OnPktProto` (`0x0494c040`), `ConnectInfo.lua` (`OnSendMsg` L545-572), and `UNetForCommon` receive handler (`0x04b9ed40..0x04b9ee20`).

1. **Zero extra framing inside `msg_type = 5` (TCP `Proto`)**:
   - Outbound: Lua encodes `msg.CSMsgPkg { CSMsgHead head = 1; bytes body = 2; }` and passes the raw protobuf bytes directly to `NetConnector:Send_CPP(bytes, #bytes, MsgType)` -> `UNetForSilver::SendTcp` -> `SilverConnectionTcp::SendMsg` (`dl = 5`).
   - Inbound: `SilverConnectionTcp::OnPktProto` copies the decrypted `msg_type = 5` bytes **verbatim** into `TArray<uint8>` and invokes `MsgHandle_` (`UNetForCommon` callback at `0x04b9ed40`).
   - Therefore `roze_bridge.py` simply strips/adds the 11-byte Roze frame (`<HBHHI`) when talking to `roze-scene-server.exe:30003`, and puts the raw `CSMsgPkg` protobuf bytes directly as the plaintext of TCP `msg_type = 5`.
2. **How C++ `OnRoleLoginSuccess` triggers (`0x04b9ed40..0x04b9ee20`)**:
   - Every inbound `TArray<uint8>` from `SilverConnectionTcp::OnPktProto` hits `0x04b9ed40` **before** queuing to Lua `RecvMsg_CPP`:
     - Calls `0x04b9f910(data, len, &cmd)` to parse `CSMsgPkg.head.cmd`.
     - If `cmd == 0x2718` (`10008` = `SC_ROLE_LOGIN`):
       - Calls `0x04b9fb70(data, len, &ret_code)` to parse `ret_code` from the `SC_ROLE_LOGIN` body.
       - If **`ret_code == 0`**, calls `0x04b87280` (`UPakMountExt::OnRoleLoginSuccess`) -> `TryMountWorldPaks`!
     - If `cmd == 0x271c` (`10012` = `SC_ROLE_LOGOUT`), calls `OnRoleLogout`.
3. **Notes for `@client-patcher` (`ConnectInfo.lua` / `UNetForCommon`)**:
   - Restoring native `self.NetConnector = UE.UNetForCommon.CreateNetConnector()` (or whatever original factory `ConnectInfo.lua` used before `CreateRozeNetConnector()` replaced it) and pointing `Connect_CPP(ECONNECT_TYPE_TCP, "127.0.0.1", 30005, 0)` at `roze_bridge.py` automatically enables `silver-gate-v1/tcp` (`bGateProtocol` is hardcoded `true` in vtable `+0xc8`!).
   - Keep `ConnectInfo:InitAndConnect` calling `Init_CPP(...)` with the original `ConnectConfig` parameters before `Connect_CPP(...)`.
   - `ChgUDPConncect` / `Connect_CPP(ECONNECT_TYPE_UDP, ...)` is **NOT** what initiates the gate UDP channel; the gate UDP channel is automatically created inside C++ `UNetForSilver::OnTcpHandshakeOk` using the TCP IP (`127.0.0.1`) + `udp_port` from `ServerHello`! (If Lua later calls `ChgUDPConncect` with a different IP/port, verify whether `ConnectInfo.lua` needs to redirect that port too.)
   - **Important**: Verify `roze-scene-server.exe`'s `SC_ROLE_LOGIN` (`10008`) response has `ret_code == 0` (omitted/default proto3 `int32` = `0` satisfies this).

---

## 9. Verified Assembly Address Table (`ImageBase = 0x140000000`)

| RVA | Symbol / Function | Key Verified Behavior |
|---:|---|---|
| `0x0491fb10` | `crypto_aead_aes256gcm_decrypt` | Called by `Decrypt_4943010` |
| `0x0491fdb0` | `crypto_aead_aes256gcm_encrypt` | Called by `BuildOutboundFrame` |
| `0x04924ad0` | `crypto_generichash_blake2b_final` | Transcript & subkey finalization |
| `0x04924ae0` | `crypto_generichash_blake2b_init` | Unkeyed (transcript) & 32B-keyed (subkeys) |
| `0x04924af0` | `crypto_generichash_blake2b_update` | Feeds bodies / labels + transcript |
| `0x0492bfb0` | `crypto_kx_client_session_keys` | Called at `0x0494cbed` in `OnPktServerHello` |
| `0x0492c180` | `crypto_kx_keypair` | Called in `SendClientHello` (`0x04952b00`) |
| `0x0493b800` | `sodium_is_zero` | Validates `nonce[8..11] == 0` at `0x04943043` |
| `0x04940710` | `FSocketWorker::ApplyOutboundCommand` | Installs TCP/UDP keys (`op=1`) & zeros seq counters |
| `0x04940f80` | `FSocketWorker::BuildOutboundFrame` | TCP plaintext (`msg_type=1`) & AES-GCM TCP/UDP framing |
| `0x04941e90` | `TCP_Packetizer` | Reads `[msg_type:1][body_len:4 BE]`, total frame = `5 + body_len` |
| `0x04943010` | `Decrypt_4943010` | Enforces `len >= 28`, `nonce[8..11] == 0`, AES-GCM decrypt, unpacks `LE64` seq |
| `0x049435b0` | `KeyDerive` | Derives 4 subkeys with `"silver-gate-v1/tcp"` & `"silver-gate-v1/udp"` |
| `0x04947980` | `FSocketWorker::HandleGateTcpPacket` | Plaintext `msg_type=2`, GCM decrypt + strict `seq == rx_seq` check (`0x26`) |
| `0x049486f0` | `FSocketWorker::HandleGateUdpDatagram` | `conn_id` BE8 AAD + GCM decrypt + 1B inner `msg_type` strip |
| `0x04949b20` | `SilverConnection::GetHbConfig` (vtable `+0xb8`) | UDP HB req `type=2`, ack `type=3`, build `0x04958960`, parse `0x04959730` |
| `0x04949cb0` | `SilverConnectionTcp::GetHbConfig` (vtable `+0xb8`) | TCP HB req/ack `type=6`, build `0x04956ce0`, parse `0x04956d00` |
| `0x0494c040` | `SilverConnectionTcp::OnPktProto` | Passes decrypted `msg_type=5` bytes verbatim to `MsgHandle_` |
| `0x0494c430` | `SilverConnectionTcp::OnPktServerFinished` | Expects 20B `[code:BE4 == 0][token:16]`, triggers `OnTcpHandshakeOk` |
| `0x0494ca30` | `SilverConnectionTcp::OnPktServerHello` | Expects 48B `[ver==1][code==0][conn_id][udp_port][server_pk]`, sends `ClientFinished` |
| `0x0494d070` | `UNetForSilver::OnTcpHandshakeOk` | Logs `udpPort, connId` and invokes `UdpCreateAndConnect` (`0x04958a20`) |
| `0x0494e9f0` | `SilverConnection::OnWorkerGatePacket` | UDP inner dispatch: `1` = Proto, `3` = HB ack |
| `0x0494fb80` | `SilverConnection::OnWorkerTimeout` | Logs `udp net timeout` only (does **not** kill TCP) |
| `0x0494fd80` | `SilverConnectionTcp::OnWorkerTimeout` | **Tears down TCP** (`tcp keepalive timeout -> treat as net cut`) |
| `0x04952b00` | `SilverConnectionTcp::SendClientHello` | Sends `msg_type=1`, 34B `[0x00, 0x01][client_pk:32]` |
| `0x04953b10` | `SilverConnectionTcp::SendMsg` | Sends raw `CSMsgPkg` with TCP `msg_type=5` |
| `0x049542c0` | `SilverConnection::SendUDP` | Sends raw `CSMsgPkg` with UDP `inner_type=1` |
| `0x04956ce0` | `TCP_HB_build` | 0-byte plaintext for C->S TCP `msg_type=6` |
| `0x04956d00` | `TCP_HB_parse` | 12-byte plaintext `[ts_ms:BE8][metric_us:BE4]` for S->C TCP `msg_type=6` |
| `0x04958960` | `UDP_HB_build` | 16-byte plaintext `[client_ts:BE8][0:BE8]` for C->S UDP `inner_type=2` |
| `0x04959730` | `UDP_HB_parse` | 16-byte plaintext `[echo_ts:BE8][server_ts:BE8]` for S->C UDP `inner_type=3` |
| `0x04b9ed40` | `UNetForCommon` inbound hook | Checks `cmd == 0x2718` (`10008`), `ret_code == 0` -> `0x04b87280` (`OnRoleLoginSuccess`) |
| `0x0a01a930` | `.rdata` string | `"silver-gate-v1/tcp"` (18 bytes) |
| `0x0a01a948` | `.rdata` string | `"silver-gate-v1/udp"` (18 bytes) |

### Client Disconnect Reason Codes (Useful for Debugging)

| Code | Meaning |
|---:|---|
| `0x23` | Invalid `msg_type == 0` or unexpected plaintext frame type |
| `0x25` | TCP AES-GCM decrypt failed (wrong key / nonce / AAD / tag, or `nonce[8..11] != 0`) |
| `0x26` | TCP strict sequence gate rejected (`nonce_seq != expected_tcp_rx_seq`) |
| `0x31` | Non-zero `code` in `ServerHello` or `ServerFinished` |
| `0x32` | Wrong body/plaintext length (`ServerHello != 48` or `ServerFinished != 20`) |
| `0x34` | `ServerHello.version != 1` |
| `0x37` | `KeyDerive` failed |
| `0x38` | Unexpected handshake state (e.g. `ServerFinished` before `ServerHello`) |

---

## 10. Minimal Python Server Reference & Verified Test Vector

```python
import hashlib
import os
import struct
import time
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

LABEL_TCP = b"silver-gate-v1/tcp"
LABEL_UDP = b"silver-gate-v1/udp"

MSG_CLIENT_HELLO = 1
MSG_SERVER_HELLO = 2
MSG_CLIENT_FINISHED = 3
MSG_SERVER_FINISHED = 4
MSG_PROTO = 5
MSG_HEARTBEAT = 6

UDP_PROTO = 1
UDP_HB_REQ = 2
UDP_HB_ACK = 3


class SilverGateServerCrypto:
    """Server-side silver-gate-v1 session crypto (TCP + optional UDP)."""

    def __init__(self, conn_id: int, udp_port: int = 30005, server_sk_bytes: bytes | None = None):
        self.conn_id = conn_id
        self.udp_port = udp_port
        self._sk = (
            X25519PrivateKey.from_private_bytes(server_sk_bytes)
            if server_sk_bytes is not None
            else X25519PrivateKey.generate()
        )
        self.server_pk = self._sk.public_key().public_bytes_raw()
        self.tcp_s2c_aead: AESGCM | None = None
        self.tcp_c2s_aead: AESGCM | None = None
        self.udp_s2c_aead: AESGCM | None = None
        self.udp_c2s_aead: AESGCM | None = None
        self.tcp_s2c_seq = 0
        self.tcp_c2s_seq = 0
        self.udp_s2c_seq = 0

    def handle_client_hello(self, ch_body: bytes) -> bytes:
        """Process 34B ClientHello body, derive all 4 subkeys, return 53B ServerHello wire frame."""
        if len(ch_body) != 34:
            raise ValueError(f"bad ClientHello len: {len(ch_body)}")
        version = struct.unpack(">H", ch_body[:2])[0]
        if version != 1:
            raise ValueError(f"unsupported version: {version}")
        client_pk = ch_body[2:34]

        # Build 48B ServerHello body
        sh_body = struct.pack(">HIQH", 1, 0, self.conn_id, self.udp_port) + self.server_pk
        assert len(sh_body) == 48

        # libsodium crypto_kx_server_session_keys equivalent:
        #   h = BLAKE2b-512(X25519(server_sk, client_pk) || client_pk || server_pk)
        #   server_tx = client_rx = h[0:32]
        #   server_rx = client_tx = h[32:64]
        shared = self._sk.exchange(X25519PublicKey.from_public_bytes(client_pk))
        if shared == b"\x00" * 32:
            raise ValueError("all-zero X25519 shared secret")
        kx = hashlib.blake2b(shared + client_pk + self.server_pk, digest_size=64).digest()
        server_tx_master = kx[:32]
        server_rx_master = kx[32:]

        # Transcript = unkeyed BLAKE2b-256(client_hello_body || server_hello_body)
        transcript = hashlib.blake2b(ch_body + sh_body, digest_size=32).digest()

        # 4 directional subkeys via keyed BLAKE2b-256
        tcp_s2c_key = hashlib.blake2b(LABEL_TCP + transcript, key=server_tx_master, digest_size=32).digest()
        udp_s2c_key = hashlib.blake2b(LABEL_UDP + transcript, key=server_tx_master, digest_size=32).digest()
        tcp_c2s_key = hashlib.blake2b(LABEL_TCP + transcript, key=server_rx_master, digest_size=32).digest()
        udp_c2s_key = hashlib.blake2b(LABEL_UDP + transcript, key=server_rx_master, digest_size=32).digest()

        self.tcp_s2c_aead = AESGCM(tcp_s2c_key)
        self.tcp_c2s_aead = AESGCM(tcp_c2s_key)
        self.udp_s2c_aead = AESGCM(udp_s2c_key)
        self.udp_c2s_aead = AESGCM(udp_c2s_key)
        self.tcp_s2c_seq = 0
        self.tcp_c2s_seq = 0
        self.udp_s2c_seq = 0

        return struct.pack(">BI", MSG_SERVER_HELLO, len(sh_body)) + sh_body

    def encrypt_tcp(self, msg_type: int, plaintext: bytes) -> bytes:
        """Encrypt and frame a server->client TCP packet (caller must serialize writes!)."""
        seq = self.tcp_s2c_seq
        self.tcp_s2c_seq += 1
        nonce = struct.pack("<Q", seq) + b"\x00\x00\x00\x00"
        body_len = 12 + len(plaintext) + 16
        hdr = struct.pack(">BI", msg_type, body_len)
        ct = self.tcp_s2c_aead.encrypt(nonce, plaintext, hdr)
        return hdr + nonce + ct

    def decrypt_tcp(self, msg_type: int, body: bytes) -> bytes:
        """Decrypt and sequence-verify a client->server TCP frame body."""
        if len(body) < 28:
            raise ValueError("encrypted TCP body too short")
        nonce = body[:12]
        if nonce[8:12] != b"\x00\x00\x00\x00":
            raise ValueError("non-zero upper nonce bytes")
        seq = struct.unpack("<Q", nonce[:8])[0]
        if seq != self.tcp_c2s_seq:
            raise ValueError(f"TCP seq mismatch: got {seq}, expected {self.tcp_c2s_seq}")
        hdr = struct.pack(">BI", msg_type, len(body))
        pt = self.tcp_c2s_aead.decrypt(nonce, body[12:], hdr)
        self.tcp_c2s_seq += 1
        return pt

    def build_server_finished(self, token: bytes | None = None) -> bytes:
        tok = token if token is not None else os.urandom(16)
        assert len(tok) == 16
        return self.encrypt_tcp(MSG_SERVER_FINISHED, struct.pack(">I", 0) + tok)

    def build_tcp_hb_ack(self, server_time_ms: int | None = None, metric_us: int = 1000) -> bytes:
        ts = server_time_ms if server_time_ms is not None else int(time.time() * 1000)
        return self.encrypt_tcp(MSG_HEARTBEAT, struct.pack(">QI", ts, metric_us))

    def decrypt_udp(self, dgram: bytes) -> tuple[int, int, int, bytes]:
        """Decrypt a client->server UDP datagram -> (conn_id, seq, inner_type, payload)."""
        if len(dgram) < 8 + 12 + 1 + 16:
            raise ValueError("UDP datagram too short")
        aad = dgram[:8]
        cid = struct.unpack(">Q", aad)[0]
        nonce = dgram[8:20]
        if nonce[8:12] != b"\x00\x00\x00\x00":
            raise ValueError("non-zero UDP nonce tail")
        seq = struct.unpack("<Q", nonce[:8])[0]
        pt = self.udp_c2s_aead.decrypt(nonce, dgram[20:], aad)
        return cid, seq, pt[0], pt[1:]

    def encrypt_udp(self, inner_type: int, payload: bytes) -> bytes:
        """Encrypt a server->client UDP datagram."""
        seq = self.udp_s2c_seq
        self.udp_s2c_seq += 1
        aad = struct.pack(">Q", self.conn_id)
        nonce = struct.pack("<Q", seq) + b"\x00\x00\x00\x00"
        ct = self.udp_s2c_aead.encrypt(nonce, bytes([inner_type]) + payload, aad)
        return aad + nonce + ct
```

### Verified Deterministic Test Vector

Cross-verified with both `nacl.bindings.crypto_kx_client_session_keys` / `crypto_kx_server_session_keys` and `cryptography` (`X25519` + `AESGCM`) + `hashlib.blake2b` in `C:\Python313\python.exe`:

```text
client_sk     = 101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f
server_sk     = 505152535455565758595a5b5c5d5e5f606162636465666768696a6b6c6d6e6f
conn_id       = 0x0102030405060708
udp_port      = 30005 (0x7535)
server_token  = a0a1a2a3a4a5a6a7a8a9aaabacadaeaf

client_pk     = d89e3bad79437dbed9f843418304f460ff05c7fe81fe4a9577a804cb9367ff66
server_pk     = 392d174a38b3b1beafaf1fe824870841c5fa531bc6eafdb6402c124664488c1c

ClientHello   = 01000000220001d89e3bad79437dbed9f843418304f460ff05c7fe81fe4a9577a804cb9367ff66
ServerHello   = 020000003000010000000001020304050607087535392d174a38b3b1beafaf1fe824870841c5fa531bc6eafdb6402c124664488c1c
transcript    = 5fbb3c4265e50c4d3c6fbc66e008778d4eb1968a77471435835ed42ea0ab7756
s_tx (c_rx)   = 3e7a1e67f7dbd622b6049ff00eefe665329ae55f81e60317522a0653c967fe90
s_rx (c_tx)   = 85cf2f75f5311d320492a05747781172cde60c8a3a4a4cc822c22adbd9282b62

tcp_s2c_key   = 8ddf513fa29e73fdbf530de60a3f5249c0f5a98509dc203677b7d17ba373b16b
tcp_c2s_key   = 50bff89c3d4ea4be938a177367e68b04277497c08b4bffe766d13875c3c10bc7
udp_s2c_key   = 04da9528ce3fe83fce5604ed909ce5905c0919e2576124116a83896d893c2541
udp_c2s_key   = d378f746581ce5b0f4fdc6a0f53387e296f95f54d998e7b0c4de64c5782b99b2

ClientFinished (seq=0, fresh conn_type=1, 16x00 token):
  030000002d00000000000000000000000028b571fd13d87a5b508c22022b2f5bb68d4368de1df935f99c8b296f459aa81ccf

ServerFinished (seq=0, code=0, server_token):
  04000000300000000000000000000000005b26322c31343498e16a65a89d25bc990563dcb8b2bc9399409846a663b39c5f431ec03a

TCP HB Request (C->S, seq=1, 0B plaintext):
  060000001c010000000000000000000000095cc90e30bf4792fc45cb3ec33de44c

TCP HB Ack (S->C, seq=2, ts=1734430000000, metric=1000):
  0600000028020000000000000000000000a71939ffc9276b9c568fc3e34e3d9ddb6aa8a97e288eac5771fd4639

UDP HB Request (C->S, seq=0, inner=2, client_ts=123456789, zero=0):
  01020304050607080000000000000000000000001a5e715586828ab9b0dd4beb9bbcbc481f33d38099d82b44deaf6c832f701196ba

UDP HB Ack (S->C, seq=0, inner=3, echo_ts=123456789, server_ts=1734430000000):
  010203040506070800000000000000000000000049977b0a96e7cf69bb253f03cb42bf5f6edf456b4a69dc2f57703d4e23faa49895
```
