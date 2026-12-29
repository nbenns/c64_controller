# Ultimate II+ UCI Network Target — Hardware Reference

Authoritative source: [Ultimate Command Interface Programming Guide](https://1541u-documentation.readthedocs.io/en/latest/uci/index.html)
([Core UCI Architecture](https://1541u-documentation.readthedocs.io/en/latest/uci/core_uci_architecture.html),
[Network Target](https://1541u-documentation.readthedocs.io/en/latest/uci/network_target.html)).

## Command Targets (first byte of every command)

- `$01` / `$02` — Ultimate-DOS instances (NOT network)
- `$03` — **Network Target**
- `$04` — Control Target
- `$06` — Software IEC
- `$07` — HTTP client (firmware 3.15+)

## State Machine ($DF1C)

| State bits (5–4) | Meaning |
|---|---|
| `00` | Idle — ready to accept a command |
| `01` | Command Busy |
| `10` | Data Last |
| `11` | Data More |

A complete transaction **must**:
1. Wait for Idle (`STATE == 00`, `ERROR == 0`, `CMD_BUSY == 0`).
2. Write command bytes to `$DF1D`, then `PUSH_CMD` (`$DF1C = $01`).
3. Wait for `STATE >= 10` (Data Last / Data More).
4. Drain `$DF1E` while `DATA_AV` (bit 7) and `$DF1F` while `STAT_AV` (bit 6).
   The status channel carries an ASCII string such as `00,OK` or `21,UNKNOWN COMMAND`.
5. Write `DATA_ACC` (`$DF1C = $02`) to return to Idle. If `STATE == 11` (Data More),
   step 3–5 repeats until Data Last.

**Critical:** omitting `DATA_ACC` leaves UCI in Data Last; every subsequent `PUSH_CMD`
sets `ERROR` (bit 3). Never push a command while not Idle.

## Network Target ($03) Commands

| Command | Format | Response | Status |
|---|---|---|---|
| IDENTIFY | `$03 $01` | ASCII identification string | `00,OK` |
| OPEN_UDP | `$03 $08 <PORT_LSB> <PORT_MSB> "<HOST_IP>\0"` | 1 byte socket handle | `00,OK` |
| OPEN_UDP_LOCAL | `$03 $0A <RPORT_LSB> <RPORT_MSB> <LPORT_LSB> <LPORT_MSB> "<HOST>\0"` | handle + local port (u16 LE) | `82` for probe with remote port 0; `21` on older firmware |
| CLOSE_SOCKET | `$03 $09 <HANDLE>` | — | `00,OK` |
| READ_SOCKET | `$03 $10 <HANDLE> <LEN_LSB> <LEN_MSB>` | **u16 actual byte count (LSB first) + payload** | `00,OK` |
| WRITE_SOCKET | `$03 $11 <HANDLE> <DATA...>` | u16 bytes written | `00,OK` |

`OPEN_UDP_LOCAL` is probed with remote port `0` and host `"0"`: firmware that implements it
returns `82,PARAMETER(S) OUT OF RANGE`, older firmware returns `21,UNKNOWN COMMAND`.

### Source-port filtering

UDP sockets created by the Network Target are filtered:
- `OPEN_UDP` only accepts datagrams from the specified remote IP **and** source port.
- `OPEN_UDP_LOCAL` with remote host `0.0.0.0` accepts datagrams from **any** sender whose
  **source port equals `<RPORT>`**.

Therefore the host **must bind its outgoing UDP socket to local port 6400**.

`OPEN_UDP_LOCAL` was added in firmware **3.16**. The PRG probes it at startup:
- **3.16+:** opens a fixed local port 6400 socket to `0.0.0.0` (remote port filter 6400);
  host sends to `10.0.0.34:6400`.
- **Older firmware (e.g. 3.11):** probe returns `21,UNKNOWN COMMAND`; PRG falls back to
  `OPEN_UDP` to the host IP on port 6400. That socket uses an **ephemeral local port** that
  the C64 cannot query, so the PRG periodically sends `C64U-HELLO` via `WRITE_SOCKET` to
  `host:6400`. `host/python/streamer.py`, `host/rust/src/bin/c64-streamer.rs`, and `libc64streamer` detect this datagram and switch their
  destination to the C64's source port while still sending from source port 6400.

`READ_SOCKET` is issued in the main loop (never inside a raster IRQ). Its 2-byte length
header counts **payload bytes only**, excluding the header itself. On firmware 3.11 an empty
`READ_SOCKET` blocks up to ~4 s (`SO_RCVTIMEO`); the UCI response timeout in `engine.prg` is
~7.6 s so this is tolerated. Firmware 3.16 answers empty reads immediately with `02,NO DATA`.

## Firmware 3.15+ Details (`command_protocol.vhd`)

- **ID register (`$DF1D`):** Returns `$C9` when idle and `$49` (bit 7 = `irq_n`) when a UCI IRQ is active. Detection masks `$7F` and compares against `$49`.
- **Hardware `/IRQ`:** Asserted only when `state(1) = '1' AND cmd_irq_en = '1'`, where `cmd_irq_en` is latched from **bit 5** of `$DF1C` on `PUSH_CMD`. Because `engine.prg` writes `$01` (bit 5 = 0), UCI never asserts `/IRQ` and the raster IRQ handler never touches `$DF1C`.
- **Status queue (`$DF1F`):** Always gate reads strictly on `STAT_AV` (`$DF1C` bit 6). Reading past the end of the status queue on 3.16 can surface stale buffer bytes.

## Verification

`tools/test_uci_prg.py` executes `c64/engine.prg` on a minimal 6502 CPU against a
spec-faithful UCI Network Target model (both `$0A` and `$08` firmware paths).
Run it via `python3 scripts/verify_vice.py`; this is the only automated check that
actually executes the PRG's UCI state machine.
