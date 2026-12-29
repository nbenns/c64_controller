# C64 Ultimate II+ Remote Demo Engine

A raster-synchronized remote demo engine where a modern host (**Python** or **Rust**, both backed by **`host/c/libc64streamer.so`**) streams graphics, raster split tables, multiplexed sprites, drawing primitives, SID register frames, live camera video + 4-bit digi voice audio, and REU movies over Ethernet UDP to a real **Commodore 64** equipped with an **Ultimate II+** cartridge.

## Features (Wire Protocol `0x01`–`0x0D`)
- **Pure `ca65`/`ld65` C64 receiver (`c64/engine.prg`):** Zero-copy `$DF1E` `READ_SOCKET` streaming up to 1,400 B (multi-block `Data More` safe), burst-drain polling, direct hardware vectors (`$01 = $35`), and automatic `OPEN_UDP_LOCAL` (fw 3.16+) / `OPEN_UDP` + `C64U-HELLO` fallback.
- **Audio:** Lock-free 256-byte SID ring buffer (`SID_FRAME`, 50/60 Hz) **and** 4-bit packed PCM digi playback (`DIGI_PCM`, 1 KB ring buffer at `$C900`–`$CCFF`, CIA2 Timer A NMI with 8580/6581 digi-boost).
- **Display & Effects:** Atomic vblank `FLIP`, double-buffered `RASTER_LIST` (hblank-aligned `line - 1`, back-to-back `$D020`/`$D021` writes), double-buffered multiplexed **`SPRITE_LIST`** (up to 48 sprites, plain-sprite fast path, missed-`$D012` catch-up guard), PackBits **`MEM_RLE`**, **`MEM_SPARSE`**, **`MEM_NIBBLE`**, **`MEM_XOR_RLE`** (O(1) zero-skip), **`ACK_REQ`** flow control, and **`REU_PLAY`** double-buffered 30/60 fps movie playback with synced digi audio.
- **Shared C ABI (`host/c/libc64streamer.so`):** Zero-heap C99 library with `O(1)` `c64_packet_writer_t`, `c64_rle_encode`, `c64_pack_u8_to_digi4`, and `c64_streamer_create_ex` / `c64_streamer_poll_replies`, loaded directly by both `host/python/` and `host/rust/`.

## Project Layout
- **`c64/src/`:** Modular `ca65` receiver — `engine.s`, `zp.inc`, `chunks.inc` (`0x01`–`0x0C` + `nmi_digi`), `reu.inc` (`0x0D`), `uci.inc`, `irq.inc`, `diag.inc`, `ui.inc`.
- **`host/c/`:** Portable zero-heap C99 ABI library (`libc64streamer.so`) + C test binary.
- **`host/python/`:** Python controllers, shared modules (`protocol.py`, `transport.py`, `decoder.py`, `palette.py`, `video_codec.py`), and `C64Session` SDK (`client.py`).
- **`host/rust/`:** Zero-external-dependency Rust crate linking directly to `libc64streamer.so` with 6 matching binaries (`c64-streamer`, `c64-demo`, `c64-bitmap`, `c64-canvas`, `c64-av`, `c64-movie`).
- **`media/`:** Gitignored local `.reu` movies and source clips.

## Project Documentation
- [Project Scope & Milestones](docs/PROJECT_SCOPE.md)
- [Incremental Implementation Plan](docs/IMPLEMENTATION_PLAN.md)
- [Binary UDP Wire Protocol](docs/PROTOCOL.md)
- [C64 Memory Map](docs/MEMORY_MAP.md)
- [Ultimate II+ UCI Network Target Hardware Reference](docs/UCI_HARDWARE.md)

## Prerequisites
- **Hardware:** C64 + Ultimate II+ with Ethernet connected and **Command Interface** enabled (`F2 -> C64 and Cartridge Settings -> Command Interface = Enabled`).
  - For REU movie playback, also set `RAM Expansion Unit = Enabled` and **`REU Size = 16 MB`** (`REU Preload = Disabled`).
- **C64 Toolchain:** `cc65` suite (`ca65` + `ld65`; Fedora: `sudo dnf install cc65`). Optional: Flatpak VICE (`net.sf.VICE`).
- **Host Toolchains:**
  - `gcc`, `make`, and Python 3.10+ (required for `host/c/libc64streamer.so` and `host/python/`).
  - Optional Rust toolchain (`sudo dnf install rust cargo`) to build `host/rust/`.
- **Optional Media Tools:** `ffmpeg` (live camera/mic capture and video conversion) and `Pillow` (PNG/JPG/BMP conversion in Python).

## Compile, Test & Deploy

### 1. Build
```bash
make c64        # Assemble c64/src/engine.s -> c64/engine.prg + c64/engine.dbg
make host-lib   # Build host/c/libc64streamer.so (gcc)
make rust       # Build release Rust binaries in host/rust/target/release/ (cargo)
make all        # Build C64 PRG + C library + run C & Python unit tests
```
Optional editable Python install:
```bash
pip install -e .             # or: pip install -e ".[images]" for Pillow
```

### 2. Automated Tests (No Hardware Needed)
```bash
make verify     # Full suite: C ABI + Python + consistency + UDP loopback + 6502 UCI/REU model + VICE autostart
make host-test  # C ABI + all Python unit tests
make rust-test  # Rust unit tests (requires rustc + cargo)
```
Individual checks:
```bash
python3 host/python/streamer.py --test
python3 host/python/demo.py --test
python3 host/python/bitmap.py --test
python3 host/python/av_stream.py --test
python3 host/python/movie.py --test
python3 -m host.python.client --test
python3 -m host.python.canvas --test
python3 -m host.python.mcp_server --test
python3 tools/check_consistency.py
python3 tools/test_uci_prg.py
python3 -m host.python.tests.test_integration
```

### 3. Discover & Deploy to Ultimate II+
```bash
python3 tools/discover_c64.py                    # Optional: scan LAN for Ultimate II+ IP
python3 scripts/deploy_c64.py --host <C64_IP>    # Uploads c64/engine.prg -> /Temp/engine.prg
```
On the C64, load and run `/Temp/engine.prg`:
- **Green border** = socket ready (`LOCAL`/`REMOTE`, bound port `PORT=1900` on fw 3.16+, socket handle on row 2).
- **Red border** = UCI not detected (enable Command Interface in `F2`).
- **Purple border** = UCI command failed / timeout (diagnostics on rows 2, 4, 5, 6).

---

## Programs & Usage
Add **`--ntsc`** on NTSC machines (60 fps, 1,022,727 Hz SID clock); default is PAL (50 fps, 985,248 Hz). All host programs bind local UDP source port `6400`.

### Python (`host/python/`)

#### `host/python/streamer.py` — Individual Feature Tests
```bash
python3 host/python/streamer.py --host <C64_IP> --ping --token 3
python3 host/python/streamer.py --host <C64_IP> --ntsc --stream-audio
python3 host/python/streamer.py --host <C64_IP> --stream-text
python3 host/python/streamer.py --host <C64_IP> --ntsc --stream-copper --copper-bars 4 --border-only
python3 host/python/streamer.py --host <C64_IP> --ntsc --stream-sprites --sprite-count 24
python3 host/python/streamer.py --host <C64_IP> --ntsc --stream-canvas --canvas-mode hires
python3 host/python/streamer.py --host <C64_IP> --ntsc --stream-canvas --canvas-mode koala
```

#### `host/python/demo.py` — Combined Demoscene Showcase
```bash
python3 host/python/demo.py --host <C64_IP> --ntsc
python3 host/python/demo.py --host <C64_IP> --ntsc --duration 0
```

#### `host/python/bitmap.py` — Full-Screen Koala & Hires Streamer/Converter
```bash
python3 host/python/bitmap.py --host <C64_IP> --ntsc --demo palette
python3 host/python/bitmap.py --host <C64_IP> --ntsc --demo checker
python3 host/python/bitmap.py --host <C64_IP> --ntsc --demo plasma --duration 15
python3 host/python/bitmap.py --host <C64_IP> --ntsc --file picture.kla
python3 host/python/bitmap.py --host <C64_IP> --ntsc --file photo.png --mode koala
python3 host/python/bitmap.py --host <C64_IP> --ntsc --file logo.png --mode hires
```

#### `host/python/canvas.py` — Drawing Primitives Canvas
```bash
python3 -m host.python.canvas --host <C64_IP> --ntsc --mode hires
python3 -m host.python.canvas --host <C64_IP> --ntsc --mode koala
```
```python
from host.python.client import C64Session

with C64Session("10.0.0.34", ntsc=True) as c64:
    cv = c64.canvas(mode="hires", fg=1, bg=6)
    cv.present(c64)
    cv.rect(10, 10, 300, 180)
    cv.line(10, 10, 309, 189)
    cv.circle(160, 100, 50)
    cv.ellipse(160, 100, 100, 40)
    cv.flush(c64)
```

#### `host/python/av_stream.py` — Live Camera Video + Microphone Audio
```bash
python3 host/python/av_stream.py --host <C64_IP> --ntsc --mode shade --color 13
python3 host/python/av_stream.py --host <C64_IP> --ntsc --mode quarter --color 13
python3 host/python/av_stream.py --host <C64_IP> --ntsc --mode color
python3 host/python/av_stream.py --host <C64_IP> --ntsc --mode hires --interlace --color 1
python3 host/python/av_stream.py --host <C64_IP> --ntsc --test-pattern --test-tone
```
Audio flags: `--audio-rate HZ` (default `3000`), `--audio-device NAME`, `--gain F` (default `1.4`), `--gate-threshold F` (default `0.035`), `--denoise` (opt-in `afftdn`), `--raw-audio`, `--no-audio`, `--audio-file PATH`.

#### `host/python/mcp_server.py` — OpenCode MCP Server
Zero-dependency JSON-RPC 2.0 stdio MCP server exposing the full C64 engine to AI agents (configured in `opencode.jsonc` under `mcp.servers.c64`). UDP port `6400` is opened lazily on the first send command and released by `c64_disconnect` (default `restore: true`).
- **Tools:** `c64_status`, `c64_configure`, `c64_discover`, `c64_ping`, `c64_disconnect`, `c64_canvas_init`, `c64_canvas_draw` (batched `clear`/`point`/`line`/`rect`/`circle`/`ellipse`), `c64_canvas_present`, `c64_canvas_flush`, `c64_write_text`, `c64_show_bitmap`, `c64_set_copper_bars`, `c64_set_sprites`, `c64_play_sid_note`, `c64_speak`, `c64_reu_movie`, `c64_mem_write`, `c64_flip`, `c64_deploy`.
- **Env overrides:** `C64_HOST` (default `10.0.0.34`), `C64_PORT` (`6400`), `C64_NTSC` (`1`), `C64_DRY_RUN` (`0`).

### `host/python/movie.py` — REU Full-Screen Movie Encoder & Remote Player
```bash
python3 host/python/movie.py --demo --duration 6 --fps 30 --ntsc --upload --host <C64_IP>
python3 host/python/movie.py --input media/steamboat_clip.mp4 --mode hires --fps 20 --audio-rate 3600 --ntsc --upload --host <C64_IP>
python3 host/python/movie.py --loop --host <C64_IP>   # or --play / --stop
```

---

### Rust (`host/rust/`)
After building with `make rust` (binaries live in `host/rust/target/release/`):
```bash
host/rust/target/release/c64-streamer --host <C64_IP> --ping --token 3
host/rust/target/release/c64-streamer --host <C64_IP> --ntsc --stream-audio
host/rust/target/release/c64-streamer --host <C64_IP> --stream-text
host/rust/target/release/c64-streamer --host <C64_IP> --ntsc --stream-copper --copper-bars 4 --border-only
host/rust/target/release/c64-streamer --host <C64_IP> --ntsc --stream-sprites --sprite-count 24
host/rust/target/release/c64-streamer --host <C64_IP> --ntsc --stream-canvas --canvas-mode hires

host/rust/target/release/c64-demo --host <C64_IP> --ntsc
host/rust/target/release/c64-bitmap --host <C64_IP> --ntsc --demo palette
host/rust/target/release/c64-bitmap --host <C64_IP> --ntsc --demo plasma --duration 15
host/rust/target/release/c64-bitmap --host <C64_IP> --ntsc --file picture.kla
host/rust/target/release/c64-canvas --host <C64_IP> --ntsc --mode hires
host/rust/target/release/c64-av --host <C64_IP> --ntsc --color 13
host/rust/target/release/c64-movie --output media/movie.reu --fps 30 --duration 6 --ntsc
host/rust/target/release/c64-movie --loop --host <C64_IP>
```

## Firmware Compatibility
Firmware **3.16+** supports `OPEN_UDP_LOCAL` and a fixed local port `6400`. On older firmware (e.g. `3.11`), `engine.prg` automatically falls back to `OPEN_UDP` and periodically sends `C64U-HELLO`. See [docs/UCI_HARDWARE.md](docs/UCI_HARDWARE.md) for details.
