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
1. **UCI Handshake & Ping:** Detect `$DF1D == $C9`, open UDP socket, receive a packet, flash border color `$D020`.
2. **Audio Streaming:** Implement 256-byte SID ring buffer + 50/60 Hz raster IRQ popping 25 bytes to `$D400`–`$D418`.
3. **Double Buffering & `MEM_WRITE`:** Parse `MEM_WRITE` and `FLIP` chunks to update the back buffer and flip atomically on vblank.
4. **Raster Splits (`RASTER_LIST`):** Drive mid-screen `$D020`/`$D021`/`$D016` changes from host-sent tables.
5. **Host Live-Coding / Demo Controller:** Build effects generator (plasma, copper bars, scroller, SID playback) in Python or Scala 3.
