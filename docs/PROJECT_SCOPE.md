# Project Scope & Milestones

## Vision
Turn the Commodore 64 into a **cycle-exact, remote-controlled demoscene display and SID synthesizer** driven over Ethernet by a modern host machine. The host handles heavy math, procedural graphics, sequencing, and live coding; the C64 handles timing-critical raster IRQs, double-buffering, and SID playback.

## In Scope
- Ultimate II+ Command Interface (UCI) detection and non-blocking UDP socket receive loop.
- Double-buffered VIC-II display (text, custom charset, or multicolor bitmap).
- Data-driven raster IRQ dispatcher (mid-screen color splits, copper bars, scroll registers).
- Lock-step 50/60 Hz SID register streaming (`$D400`–`$D418`) backed by a ring buffer.
- Compact binary UDP chunk protocol (little-endian, MTU-safe).
- Host-side portable C library (`libc64streamer`) exposing a C ABI for multi-language bindings (Python, Scala 3, Rust, C++).
- Host-side prototype streamer and test harness in Python & C.

## Out of Scope (v1)
- Running a JVM or full Scala runtime on the 6510.
- Raw full-screen bitmap streaming at 50 fps over UCI (exceeds practical polling bandwidth; use deltas, charsets, sprites, and raster tables instead).
- TCP streaming for real-time frames (UDP only for frame data).

## Milestones
All v1 milestones are complete and verified on real **NTSC C64 + Ultimate II+ (firmware 3.16)** hardware:

1. **UCI Handshake & Ping (Done):** Detect `$DF1D` (`$C9`, or `$49` when UCI IRQ active), open UDP socket (`$03 $0A` on 3.16+, `$03 $08` + `C64U-HELLO` fallback on older firmware), receive `PING`, update border color `$D020`.
2. **Audio Streaming (Done):** Lock-free 256-byte SID ring buffer at `$C000` (10×25 B slots, overflow drop) + line-250 vblank raster IRQ popping 25 bytes to `$D400`–`$D418` via an unrolled loop.
3. **Double Buffering & `MEM_WRITE` (Done):** Parse `MEM_WRITE` and stage `FLIP` for atomic vblank updates (`$DD00` upper IEC bits preserved, `$D011` `RST8` masked).
4. **Raster Splits (`RASTER_LIST`) (Done):** Double-buffered `$C100`/`$C200` split tables swapped on vblank, dispatched by `irq_split` with same-line coalescing and VIC-II clamping (`reg_lo < $2F`).
5. **Host Demo Controller (Done):** Standalone `host/python/demo.py` (and Rust `host/rust/src/bin/c64-demo.rs`) streaming a 3-voice filtered SID chiptune, waving copper bars, and a tear-free `$3000`/`$3400` double-buffered `$D016` scroller at 60 fps (`--ntsc`) or 50 fps (PAL).
6. **Bidirectional Input, Games, Dashboard, AI Terminal, YouTube, Graceful Exit & MCP (Done):** Added `INPUT_SUB` (`0x0E`) / `INPUT_STATE` (`0xB6`) with dedicated `OPEN_UDP` TX socket (`ZP_TX_SOCK`, also fixing `ACK_REQ` on fw 3.16+), `EXIT` (`0x0F`) + `C=` + `RUN/STOP` graceful socket-closing reset, `RUN/STOP` return-to-main-screen button, cleaned-up color-coded status screen, `C64Canvas` drawing primitives, zero-dependency 21-tool MCP stdio server (`host/python/mcp_server.py` incl. `flite` `c64_speak`, `c64_read_input`, `c64_exit_engine`, `wait_ack`), 16-binary Rust host crate (`host/rust/`), **18 Python programs** incl. OpenCode AI Terminal (`ai_chat.py` with `F7` reasoning thoughts view & `flite` TTS), YouTube Live Streamer (`youtube.py`, HLS split pipes), 8-mode `av_stream.py` + `youtube.py` (`shade-color`, live `koala`, `hires-gray`, `hires-color` with perceptual OKLab + 2-color k-means + Bill Atkinson diffusion, tuned 4-bit `pack_soft_digi4` audio, `--audio-only`, `-nostdin`), live Desk Companion Dashboard (`dashboard.py`), RSS Conflict & World News Feed (`news_feed.py`), 5-mode Science & Math Visualizer (`science.py` incl. `maxwell` with bold 8×8 C64 font & `--no-audio`), `GRAVITY SIEGE` (`game.py`), 2-player `CRYPT OF ETHER` (`dungeon.py`), Denthor #19 `fire.py`, and showcase demos (`lcars.py`, `horror.py`, `haunted_basic.py`, `cyberpunk.py`).
