# C64 Ultimate II+ Remote Demo Engine — AI Coding Instructions

You are assisting in building a **raster-synchronized remote demo engine** for the **Commodore 64** equipped with an **Ultimate II+** cartridge (USB stick + Ethernet enabled).

## Project Goal
- **C64 side (`c64/`):** A lightweight, cycle-accurate receiver/display engine written in 6502 assembly and/or C (`llvm-mos` / `cc65`). It opens a **UDP socket** via the Ultimate II+ Command Interface (UCI) and renders double-buffered graphics, raster splits/copper bars, multiplexed sprites, and lock-step 50/60 Hz SID audio frames.
- **Host side (`host/`):**
  - `host/c/`: Portable zero-heap C99 ABI library (`libc64streamer.so`) exposing packet writers, RLE/digi codecs, and UDP transport.
  - `host/python/`: Python controllers and SDK (`C64Session`) loading `libc64streamer.so` via `ctypes`.
  - `host/rust/`: Zero-dependency Rust crate linking directly to `libc64streamer.so` with matching host binaries (`c64-streamer`, `c64-demo`, `c64-bitmap`, `c64-canvas`, `c64-av`, `c64-movie`, `c64-lcars`, `c64-horror`, `c64-haunted-basic`, `c64-cyberpunk`, `c64-science`, `c64-dashboard`, `c64-news`, `c64-game`, `c64-dungeon`, `c64-fire`).

## Core Architecture Rules (MUST FOLLOW)
1. **Never poll UCI inside a raster IRQ.** All Ultimate II+ Command Interface (`$DF1C`–`$DF1F`) reads/writes MUST happen in the **main loop** during spare CPU cycles outside the critical raster display window.
2. **Double-buffer everything.** Never write incoming graphics/text packets directly to the currently visible VIC-II bank/screen. Write to the back buffer, set `FRAME_READY`, and flip `$DD00` / `$D018` atomically inside the vertical-blank / top-of-frame raster IRQ.
3. **Decouple audio with a ring buffer.** Incoming `SID_FRAME` chunks (25 bytes for `$D400`–`$D418`) are pushed into a 256-byte ring buffer in the main loop. The once-per-frame raster IRQ pops exactly 25 bytes and writes them to `$D400`–`$D418` via an unrolled loop.
4. **Use UDP, not TCP, for real-time streaming.** Dropped packets are preferable to head-of-line blocking at 50/60 fps. Keep packets compact and under the Ethernet MTU (ideally <= 512 bytes for low UCI polling overhead).
5. **Respect 6510/VIC-II constraints.**
   - Default to **PAL (50 Hz, 312 raster lines, 63 cycles/line)** with an NTSC (60 Hz) compile-time flag.
   - Avoid dynamic heap allocation (`malloc`/`free`) on the C64 side. Use fixed, page-aligned static buffers.
   - Keep zero-page usage minimal and documented to avoid clobbering `llvm-mos`/`cc65` or KERNAL pointers.

## Ultimate II+ Command Interface (UCI) Quick Reference
Enable in Ultimate II+ menu: `F2 -> C64 and Cartridge Settings -> Command Interface = Enabled`.
- `$DF1C` (Read): Status register (`DATA_AV` bit 7, `STAT_AV` bit 6, `STATE` bits 5–4: `00=Idle, 01=CmdBusy, 10=DataLast, 11=DataMore`, `ERROR` bit 3, `ABORT_P` bit 2, `DATA_ACC` bit 1, `CMD_BUSY` bit 0)
- `$DF1C` (Write): Control register (`CLR_ERR` bit 3, `ABORT` bit 2, `DATA_ACC` bit 1, `PUSH_CMD` bit 0)
- `$DF1D` (Read): Identification register (returns `$C9` when enabled)
- `$DF1D` (Write): Command data register (write command bytes sequentially, then set `PUSH_CMD`)
- `$DF1E` (Read): Response data register
- `$DF1F` (Read): Status data register

**Network Target is `$03` (not `$02`, which is Ultimate-DOS).** Commands: `$03 $01` IDENTIFY,
`$03 $08` OPEN_UDP, `$03 $0A` OPEN_UDP_LOCAL, `$03 $10` READ_SOCKET (response = u16 length +
payload), `$03 $11` WRITE_SOCKET. Every command must drain `$DF1E`/`$DF1F` and write
`DATA_ACC` (`$DF1C = $02`) to return UCI to Idle; otherwise the next `PUSH_CMD` sets `ERROR`.
Host must send from **source port 6400** because UCI UDP sockets filter by source port.
See `docs/UCI_HARDWARE.md` for the full authoritative spec.

## Repository Structure
- `c64/` — C64 receiver engine (`src/`, `include/`, `Makefile`)
- `host/` — Host-side UDP streamer & demo controller
- `docs/` — Project scope, wire protocol spec, and C64 memory map
- `Makefile` — Top-level helper targets

## Verification & Style Rules
- Always verify C64 memory map conflicts before adding or moving buffers.
- Document cycle counts for critical raster IRQ handlers.
- Keep wire protocol structs packed and **little-endian** (6510 native byte order) to eliminate byte-swapping overhead on the C64.
- Single Unified C64 Binary: `c64/engine.prg` MUST be a single, unified binary that runs identically on both real Ultimate II+ hardware and VICE emulator via auto-detection in `c64/src/uci.c`.

## Automated Testing Strategy & Requirements for AI Agents

Whenever implementing or modifying features in this repository, AI agents MUST maintain and execute the following 3 layers of testing:

### 1. Host Binary Serialization Unit Tests (`python3 host/python/streamer.py --test` & `host/c/tests/test_streamer.c`)
- **Purpose:** Verifies that host-side packet and chunk encoders (`build_packet`, `chunk_ping`, `chunk_sid_frame`, `chunk_mem_write`, `chunk_flip`, `chunk_raster_list`) produce byte-exact binary layouts matching `docs/PROTOCOL.md`.
- **Rule:** Every new chunk type or protocol change MUST include an assertion in `run_unit_tests()` in `host/python/streamer.py` and `host/c/tests/test_streamer.c`.

### 2. Simulated Network Integration Tests (`python3 -m host.python.tests.test_integration`)
- **Purpose:** Runs a local UDP socket loopback server (`127.0.0.1:6400`) that emulates the C64's `main.c`, `uci.c`, and hardware register state machine (`$D020` border, `$D400` SID registers, back-buffer RAM, raster split tables).
- **Rule:** Agents MUST run this test to verify end-to-end socket parsing and state transitions without physical C64 hardware.

### 3. UCI PRG Execution + Headless Emulator Verification (`python3 scripts/verify_vice.py` / `make verify`)
- **Purpose:** Assembles `c64/src/engine.s` into `c64/engine.prg` via `ca65`/`ld65` (`c64/c64-asm.cfg`), runs the simulated integration test, executes `c64/engine.prg` on a 6502 CPU against a spec-faithful UCI Network Target model (`tools/test_uci_prg.py`), and boots Flatpak VICE (`net.sf.VICE`) in headless cycle-limited mode as an autostart smoke test.
- **Rule:** Before marking any milestone or feature complete, agents MUST run `python3 scripts/verify_vice.py` and ensure all checks print `PASSED!`. Note that the VICE check only verifies autostart; VICE has no Ultimate II+ UCI, so `tools/test_uci_prg.py` is the authoritative check of the PRG's UCI state machine.

### Hardware Deployment & Discovery Helpers
- **Auto-Discovery:** `python3 tools/discover_c64.py` scans local subnets for the active Ultimate II+ IP.
- **Ethernet FTP Upload:** `python3 scripts/deploy_c64.py --host <IP>` uploads `c64/engine.prg` directly to `/Temp/engine.prg` on real Ultimate II+ hardware.
