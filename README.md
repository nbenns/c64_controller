# C64 Ultimate II+ Remote Demo Engine

A raster-synchronized remote demo engine where a modern host (PC / Raspberry Pi) streams graphics deltas, raster split tables, sprite data, and 25-byte SID audio frames over Ethernet UDP to a real **Commodore 64** equipped with an **Ultimate II+** cartridge.

## Opening in IntelliJ with OpenCode
1. Extract this zip file and open the folder in **IntelliJ IDEA**.
2. Open a terminal inside IntelliJ at the project root and run `opencode`.
3. OpenCode automatically loads `opencode.jsonc`, `AGENTS.md`, and all docs in `docs/` as persistent project context.

## Project Documentation
- [Project Scope & Milestones](docs/PROJECT_SCOPE.md)
- [Incremental Implementation Plan](docs/IMPLEMENTATION_PLAN.md)
- [Binary UDP Wire Protocol](docs/PROTOCOL.md)
- [C64 Memory Map Plan](docs/MEMORY_MAP.md)
- [Ultimate II+ UCI Network Target Hardware Reference](docs/UCI_HARDWARE.md)

## Prerequisites
- **Hardware:** C64 + Ultimate II+ with Ethernet connected and **Command Interface** enabled (`F2 -> C64 and Cartridge Settings -> Command Interface`).
- **C64 Toolchain:** Zero external dependencies needed to build `c64/engine.prg` (`tools/assemble_prg.py` two-pass 6502 assembler in Python 3). Optional: VICE (`x64sc`) for autostart smoke testing; `llvm-mos` / `cc65` for the C skeleton in `c64/src/`.
- **Host Toolchain:** Python 3.10+ for `host/streamer.py` and `host/demo.py` (plus optional standard C compiler GCC/Clang/MSVC to build `libc64streamer`).

## Hardware Testing (Ultimate II+)

1. Assemble and verify: `python3 scripts/verify_vice.py`
2. Upload to the Ultimate: `python3 scripts/deploy_c64.py --host <C64_IP>`
3. On the C64: `LOAD "/Temp/engine.prg",8,1` then `RUN`.
   - Green border = socket ready (red = UCI not detected, purple = UCI command failed/timeout with diagnostics on rows 2/4/5/6).
   - Row 2 shows `LOCAL`/`REMOTE`, the bound port (`PORT=1900` on firmware 3.16+), and the socket handle.
   - Row 0, col 39 (`$0427`) cycles at 50/60 Hz as a vblank raster IRQ heartbeat.
4. From the host (with the C64 already running; add `--ntsc` on NTSC machines for 60 fps and the 1,022,727 Hz SID clock):
   - `python3 host/streamer.py --host <C64_IP> --ping --token 3`
   - `python3 host/streamer.py --host <C64_IP> --ntsc --stream-audio`
   - `python3 host/streamer.py --host <C64_IP> --stream-text`
   - `python3 host/streamer.py --host <C64_IP> --ntsc --stream-copper`
   - `python3 host/demo.py --host <C64_IP> --ntsc` (combined demo: 3-voice filtered SID chiptune, waving copper bars, tear-free double-buffered scroller; `--duration 0` runs until Ctrl+C)
5. Self-tests without hardware:
   - `python3 host/streamer.py --test`
   - `python3 host/demo.py --test`
   - `python3 scripts/verify_vice.py` (includes loopback integration test, 6502 UCI model test, and VICE autostart smoke test)

Firmware **3.16+** supports `OPEN_UDP_LOCAL` and a fixed local port 6400. On older firmware
(e.g. 3.11) the PRG automatically falls back to `OPEN_UDP` and sends `C64U-HELLO` so the host
learns the C64's ephemeral port; use `--wait-hello` when starting with `--ping` on those builds.
See [docs/UCI_HARDWARE.md](docs/UCI_HARDWARE.md) for details.

## Suggested First Prompt for OpenCode
> "Read `AGENTS.md` and `docs/`. Let's implement Milestone 1: a minimal C64 program in `c64/` that verifies the Ultimate II+ Command Interface (`$DF1D == $C9`), opens a UDP listener socket, and flips the border color (`$D020`) when it receives a test packet from a Python script in `host/`."
