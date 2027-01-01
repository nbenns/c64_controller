# Incremental Implementation Plan

This document outlines the step-by-step implementation strategy for the **C64 Ultimate II+ Remote Demo Engine**. Each increment is designed to build complementary components on both the C64 receiver side (`c64/`) and the Host streamer side (`host/`), ensuring small, independently testable milestones.

Host protocol generation is implemented in a portable C library (`host/c/include/c64_streamer.h`, `libc64streamer`), exposing a pure C ABI so it can be loaded via FFI into Python, Scala 3, Rust, C++, or any other modern language.

---

## Increment 1: Protocol Headers, Host C Library Skeleton, UCI Handshake & Ping (Milestone 1)
- **Host Side (`host/c/` & `host/python/streamer.py`):**
  - Implement portable C streamer library (`host/c/include/c64_streamer.h`, `host/c/src/c64_streamer.c`).
  - Implement C API functions: `c64_packet_init()`, `c64_packet_add_ping()`, `c64_streamer_create()`, `c64_streamer_send()`.
  - Provide Python wrapper (`host/python/streamer.py`) loading `libc64streamer` via `ctypes` (required; no pure-Python fallback) and matching Rust crate (`host/rust/`).
  - Add CLI arguments: `--host`, `--port`, `--ping`, `--token`, `--dry-run`, `--test`.
  - Add automated serialization test harness (`python3 host/python/streamer.py --test` and C test binary `host/c/tests/test_streamer`).
- **C64 Side (`c64/`):**
  - Create memory map header (`c64/include/memory_map.h`).
  - Create wire protocol header (`c64/include/protocol.h`).
  - Create VIC-II registers header (`c64/include/vic.h`).
  - Update UCI interface header (`c64/include/uci.h`).
  - Implement `uci_init()`, `uci_open_udp(port)`, non-blocking datagram receive loop, and `PING` chunk handler (flashing border color `$D020`).
- **Verification & Test:**
  - Host test: Running test suite verifies exact hex sequence output (`c6010001052a` for ping token `0x2A`).
  - C64 test: Hardware/emulator test verifying border color flashes on packet arrival.

---

## Increment 2: SID Audio Ring Buffer & Real-Time Audio Streaming (Milestone 2)
- **Host Side (`host/c/` & `host/python/streamer.py`):**
  - Add `c64_packet_add_sid_frame(buf, max_len, regs[25])` to C library.
  - Expose C function to Python ctypes wrapper.
  - Add procedural SID test tone generator in Python/C (`--stream-audio`).
- **C64 Side (`c64/`):**
  - Create SID defines and ring buffer module (`c64/include/sid.h`, `c64/src/sid.c`).
  - Allocate 256-byte page-aligned FIFO ring buffer at `$C000`.
  - Implement top-of-frame VBLANK raster IRQ (50 Hz PAL / 60 Hz NTSC) that pops 25 bytes and updates `$D400`–`$D418`.
- **Verification & Test:**
  - Host test: `python3 host/python/streamer.py --dry-run --stream-audio` verifies packet framing.
  - C64 test: Ring buffer push/pop unit checks; audio playback on real hardware/VICE without audio buffer underflow glitches.

---

## Increment 3: Display Back-Buffering, Memory Writes & Bank Flipping (Milestone 3)
- **Host Side (`host/c/` & `host/python/streamer.py`):**
  - Add `c64_packet_add_mem_write(buf, max_len, addr, len, data)` and `c64_packet_add_flip(...)` to C library.
  - Expose C functions to Python wrapper.
  - Add text/screen pattern generator CLI mode (`--stream-text`).
- **C64 Side (`c64/`):**
  - Implement `MEM_WRITE` chunk decoder to write incoming payloads to VIC back-buffer RAM (`$4000` or `$8000`).
  - Implement `FLIP` chunk decoder and VBLANK atomic bank/register switch (`$DD00`, `$D018`, `$D016`, `$D011`) when `FRAME_READY == 1`.
- **Verification & Test:**
  - Host test: `python3 host/python/streamer.py --dry-run --stream-text` verifies `MEM_WRITE` and `FLIP` framing.
  - C64 test: Glitch-free double-buffered text/graphics rendering during VBLANK.

---

## Increment 4: Raster Split Tables & Copper Bars (Milestone 4)
- **Host Side (`host/c/` & `host/python/streamer.py`):**
  - Add `c64_packet_add_raster_list(buf, max_len, count, entries)` to C library.
  - Add procedural copper rainbow bar generator CLI mode (`--stream-copper`).
- **C64 Side (`c64/`):**
  - Allocate double-buffered raster split tables at `$C100` (back) and `$C200` (front).
  - Implement mid-screen raster split IRQ dispatcher popping line entries and writing to target VIC-II registers.
- **Verification & Test:**
  - Host test: `python3 host/python/streamer.py --dry-run --stream-copper` checks raster table byte layout.
  - C64 test: Mid-screen color split rendering without jitter or raster tearing.

---

## Increment 5: Integrated Demo Controller & Polish (Milestone 5)
- **Host Side (`host/python/demo.py` & `host/rust/src/bin/c64-demo.rs`):**
  - Standalone combined effect engine driving a tear-free `$3000`/`$3400` double-buffered `$D016` scroller, waving copper split tables, and a 3-voice filtered SID chiptune in sync (50 fps PAL / 60 fps `--ntsc`).
- **C64 Side (`c64/src/engine.s` + `c64/c64-asm.cfg` → `c64/engine.prg`):**
  - Pure 6502 `ca65`/`ld65` assembly with cycle-documented vblank and split IRQs, UCI `STAT_AV`-gated draining, `OPEN_UDP_LOCAL` + `OPEN_UDP`/`C64U-HELLO` fallback, and automated 6502 UCI model verification (`tools/test_uci_prg.py`).

---

## Completed Polish Tasks
- **Hblank-aligned copper bar splits (`schedule_next_irq` in `c64/src/engine.s`):** Arms `RASTER_LIST` splits 1 scanline early (`line - 1`, clamped at 0) so `sta $D000,y` lands inside horizontal blanking right before the target scanline (eliminating the right-edge bend without extra scanlines or jitter-loop overhead).
- **Auto 3-stripe gradient for `7–8` non-`--border-only` copper bars (`host/python/streamer.py` & `c64-streamer`):** Uses 3-stripe 15 px bars (`step = 5`) for `bars >= 7` so all 8 bars fit well under the 80-entry `RASTER_LIST` cap with zero truncation; also exposed `--copper-stripes {auto,3,5,7}` in Python.
- **Higher-rate REU movie audio (`host/python/movie.py` & `c64-movie`):** Exposed `--audio-rate` (`1500..8000` Hz, default `3600`, auto-capped to the 220 B/frame slot) with adaptive anti-aliasing low-pass cutoff (`min(3400, 0.44 * rate)`).
- **Bidirectional input & dedicated TX socket (`0x0E` `INPUT_SUB` / `0xB6` `INPUT_STATE`, `c64/src/input.inc`):** Scans Joy2 (`$DC00`), Joy1 (`$DC01`), and the full 8×8 keyboard matrix atomically in the main loop; opens a dedicated `OPEN_UDP` TX socket (`ZP_TX_SOCK`) which also fixes `ACK_REQ` (`0x0C`) replies on fw `3.16+`. Verified live on hardware (`9.4 ms` RTT ping, `12.6 ms` `spr+rst+sid+flip`, `25–31 ms` 480 B `MEM_RLE`).
- **Host applications & AI integration:** Added `host/python/canvas.py`, `host/python/mcp_server.py` (21 tools incl. `flite` `c64_speak`, `c64_read_input`, `c64_exit_engine`, and `c64_ping(wait_ack=True)`), `host/rust/` (16 matching zero-dep binaries), `host/python/ai_chat.py` (OpenCode AI Terminal with `F7` reasoning thoughts view, `flite` TTS & full 1500-char playback), `host/python/youtube.py` (HLS `m3u8` split pipes, isolated temp dirs/process groups, lossless blocking audio reader, all 8 video modes), `host/python/av_stream.py` (8 modes incl. `shade-color`, live `koala`, `hires-gray`, `hires-color` w/ perceptual OKLab + 2-color k-means + Atkinson diffusion, `--full-frame` Bank 1↔2 double buffering, `p45` auto-threshold, `--brightness`, `$4000` `--attr-deadband`, motion-adaptive `temporal_smooth`, `ZP_TX_SOCK` `ACK_REQ`, tuned 24 dB/oct brickwall + `pack_soft_digi4` audio, `--audio-only`, `-nostdin`), `host/python/dashboard.py` (CPU/GPU/RAM/Docker-Podman/net/weather/GitHub Actions CI/pulsing alert border/spoken alerts), `host/python/news_feed.py` (BBC/UN/Al Jazeera/NYT RSS terminal, manual paging default), `host/python/science.py` (5-mode 60 fps `lissajous`/`lorenz`/`bohr`/`solar`/`maxwell` visualizer with bold 8×8 C64 font, SID sonification & `--no-audio`), `host/python/fire.py` (Denthor #19 `--res low|high`), `host/python/game.py`, `host/python/dungeon.py` (4×4 co-op dungeon + Web CRT P2 client), `host/python/lcars.py`, `host/python/horror.py`, `host/python/haunted_basic.py`, and `host/python/cyberpunk.py`.
