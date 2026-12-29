# C64 Ultimate II+ Remote Demo Engine

A raster-synchronized remote demo engine where a modern host (PC / Raspberry Pi) streams graphics, raster split tables, multiplexed sprites, SID register frames, live camera video + 4-bit digi voice audio, and REU movies over Ethernet UDP to a real **Commodore 64** equipped with an **Ultimate II+** cartridge.

## Features (Wire Protocol `0x01`–`0x0D`)
- **Pure `ca65`/`ld65` C64 receiver (`c64/engine.prg`):** Zero-copy `$DF1E` `READ_SOCKET` streaming up to 1,400 B (multi-block `Data More` safe), burst-drain polling, direct hardware vectors (`$01 = $35`), and automatic `OPEN_UDP_LOCAL` (fw 3.16+) / `OPEN_UDP` + `C64U-HELLO` fallback.
- **Audio:** Lock-free 256-byte SID ring buffer (`SID_FRAME`, 50/60 Hz) **and** 4-bit packed PCM digi playback (`DIGI_PCM`, 1 KB ring buffer at `$C900`–`$CCFF`, CIA2 Timer A NMI with 8580/6581 digi-boost).
- **Display & Effects:** Atomic vblank `FLIP`, double-buffered `RASTER_LIST` (same-line coalescing), double-buffered multiplexed **`SPRITE_LIST`** (up to 48 sprites, plain-sprite fast path, missed-`$D012` catch-up guard), PackBits **`MEM_RLE`**, **`MEM_SPARSE`**, **`MEM_NIBBLE`**, **`MEM_XOR_RLE`** (O(1) zero-skip), **`ACK_REQ`** flow control, and **`REU_PLAY`** double-buffered 30/60 fps movie playback with synced digi audio.
- **Host C ABI (`host/c/libc64streamer.so`):** Pure C packet builder required by all Python tools and ready for Scala 3 / Rust / C++ FFI bindings.

## Project Documentation
- [Project Scope & Milestones](docs/PROJECT_SCOPE.md)
- [Incremental Implementation Plan](docs/IMPLEMENTATION_PLAN.md)
- [Binary UDP Wire Protocol](docs/PROTOCOL.md)
- [C64 Memory Map](docs/MEMORY_MAP.md)
- [Ultimate II+ UCI Network Target Hardware Reference](docs/UCI_HARDWARE.md)

## Prerequisites
- **Hardware:** C64 + Ultimate II+ with Ethernet connected and **Command Interface** enabled (`F2 -> C64 and Cartridge Settings -> Command Interface = Enabled`).
  - For REU movie playback (`host/movie.py`), also set `RAM Expansion Unit = Enabled` and **`REU Size = 16 MB`** (`REU Preload = Disabled`).
- **C64 Toolchain:** `cc65` suite (`ca65` + `ld65`; Fedora: `sudo dnf install cc65`) to assemble `c64/src/engine.s` into `c64/engine.prg`. Optional: Flatpak VICE (`net.sf.VICE`) for autostart smoke testing.
- **Host Toolchain:** `gcc`, `make`, and Python 3.10+ (`host/c/libc64streamer.so` is required by all host scripts).
- **Optional Media Tools:** `ffmpeg` (for live camera/mic capture in `host/av_stream.py` and video conversion in `host/movie.py`) and `Pillow` (for PNG/JPG/BMP conversion in `host/bitmap.py` and `host/movie.py`).

## Compile, Test & Deploy

### 1. Build
```bash
make c64        # Assemble c64/src/engine.s -> c64/engine.prg (ca65 + ld65)
make host-lib   # Build required host/c/libc64streamer.so (gcc)
make all        # Build both + run host unit tests
```
Without `make`, you can assemble the C64 binary directly:
```bash
ca65 -t none -o c64/src/engine.o c64/src/engine.s
ld65 -C c64/c64-asm.cfg -o c64/engine.prg c64/src/engine.o
```

### 2. Automated Tests (No Hardware Needed)
```bash
make verify     # Full suite: C ABI test + all Python unit tests + UDP loopback + 6502 UCI/REU model + VICE autostart
make host-test  # C ABI + Python unit tests only (streamer, demo, bitmap, av_stream, movie)
```
Individual self-tests:
```bash
python3 host/streamer.py --test
python3 host/demo.py --test
python3 host/bitmap.py --test
python3 host/av_stream.py --test
python3 host/movie.py --test
python3 -m host.client --test
python3 -m host.canvas --test
python3 tools/check_consistency.py
python3 tools/test_uci_prg.py
python3 -m host.tests.test_integration
```

Install as an editable package (optional — removes any `sys.path` boilerplate in external scripts):
```bash
pip install -e .             # or: pip install -e ".[images]" for Pillow
```

### Module Layout
- **`c64/src/`:** Modular `ca65` receiver — `engine.s` (boot/main loop), `zp.inc`, `chunks.inc` (`0x01`–`0x0C` + `nmi_digi`), `reu.inc` (`0x0D`), `uci.inc`, `irq.inc`, `diag.inc`, `ui.inc`.
- **`host/c/`:** Zero-heap C99 ABI library (`libc64streamer.so`) with `O(1)` `c64_packet_writer_t`, `c64_rle_encode`, `c64_pack_u8_to_digi4`, and `c64_streamer_create_ex` / `c64_streamer_poll_replies`.
- **Shared Python modules:** `host/protocol.py` (`ctypes` bindings), `host/transport.py` (`UdpClient`), `host/decoder.py` (shared chunk decoder), `host/palette.py` (Pepto palette & Koala/Hires encoders), `host/video_codec.py` (live codecs & charsets), **`host/client.py`** (`C64Session` high-level SDK).
- **Example `C64Session` controller:**
  ```python
  from host.client import C64Session

  with C64Session("10.0.0.34", ntsc=True) as c64:
      c64.ping(3)
      c64.set_copper_bars(4, border_only=True)
      c64.show_image("logo.png", mode="koala")
  # Automatically stops digi/REU and restores the Bank 0 status screen on exit
  ```

### 3. Discover & Deploy to Ultimate II+
```bash
python3 tools/discover_c64.py                    # Optional: scan LAN for Ultimate II+ IP
python3 scripts/deploy_c64.py --host <C64_IP>    # Uploads c64/engine.prg -> /Temp/engine.prg
```
On the C64, load and run `/Temp/engine.prg` (`LOAD "/Temp/engine.prg",8,1` then `RUN`):
- **Green border** = socket ready (`LOCAL` / `REMOTE`, bound port `PORT=1900` on fw 3.16+, socket handle on row 2).
- **Red border** = UCI not detected (enable Command Interface in `F2`).
- **Purple border** = UCI command failed / timeout (diagnostics on rows 2, 4, 5, 6).

---

## Programs & Usage
Add **`--ntsc`** on NTSC C64 machines (60 fps, 1,022,727 Hz SID clock); default is PAL (50 fps, 985,248 Hz). All host programs bind local UDP source port `6400` because Ultimate II+ UCI filters by source port.

### `host/streamer.py` — Individual Feature Tests
```bash
python3 host/streamer.py --host <C64_IP> --ping --token 3
python3 host/streamer.py --host <C64_IP> --ntsc --stream-audio
python3 host/streamer.py --host <C64_IP> --stream-text
python3 host/streamer.py --host <C64_IP> --ntsc --stream-copper --copper-bars 4 --border-only  # 1..8 bars, black bg
python3 host/streamer.py --host <C64_IP> --ntsc --stream-sprites --sprite-count 24   # 1..48 sprites
python3 host/streamer.py --host <C64_IP> --ntsc --stream-canvas --canvas-mode hires  # animated primitives
python3 host/streamer.py --host <C64_IP> --ntsc --stream-canvas --canvas-mode koala  # 16-color animated
```
*(Add `--wait-hello` on firmware < 3.16 when using `--ping`; add `--dry-run` to preview packets without sending.)*

### `host/demo.py` — Combined Demoscene Showcase
3-voice filtered SID chiptune, waving copper bars, **16 multiplexed sine-wave sprites**, and a tear-free `$3000`/`$3400` double-buffered `$D016` scroller:
```bash
python3 host/demo.py --host <C64_IP> --ntsc
python3 host/demo.py --host <C64_IP> --ntsc --duration 0   # Run until Ctrl+C
```

### `host/bitmap.py` — Full-Screen Bitmap Streamer & Converter
Streams **Koala multicolor (160×200)** and **Hires (320×200)** across double-buffered VIC Bank 1 (`$4000/$6000`) and Bank 2 (`$8000/$A000`) with `MEM_RLE` compression:
```bash
python3 host/bitmap.py --host <C64_IP> --ntsc --demo palette                 # 16-color Koala test card
python3 host/bitmap.py --host <C64_IP> --ntsc --demo checker                 # Animated hires (Bank 1 <-> Bank 2)
python3 host/bitmap.py --host <C64_IP> --ntsc --demo plasma --duration 15    # Animated Koala plasma
python3 host/bitmap.py --host <C64_IP> --ntsc --file picture.kla             # Native Koala file
python3 host/bitmap.py --host <C64_IP> --ntsc --file photo.png --mode koala  # PNG/JPG/BMP -> Koala
python3 host/bitmap.py --host <C64_IP> --ntsc --file logo.png --mode hires   # PNG/JPG/BMP -> Hires
```

### `host/av_stream.py` — Live Camera Video + Microphone Audio
Streams V4L2 webcam video (`/dev/video0`) and mic audio (PipeWire/PulseAudio or ALSA) via `ffmpeg` using `MEM_SPARSE`, `MEM_NIBBLE`, `MEM_XOR_RLE`, `DIGI_PCM`, and automatic `ACK_REQ` flow control:
```bash
# Default: 80x50 4-level shaded grayscale (256-char charset at $3800) + 3000 Hz 4-bit digi voice
python3 host/av_stream.py --host <C64_IP> --ntsc --mode shade --color 1      # White/gray
python3 host/av_stream.py --host <C64_IP> --ntsc --mode shade --color 13     # Phosphor green

# Other live video modes
python3 host/av_stream.py --host <C64_IP> --ntsc --mode quarter --color 13   # 80x50 2x2 tinted
python3 host/av_stream.py --host <C64_IP> --ntsc --mode color                # 40x25 16-color blocks
python3 host/av_stream.py --host <C64_IP> --ntsc --mode hires --interlace --color 1
python3 host/av_stream.py --host <C64_IP> --ntsc --mode hires --hires-style dither --interlace --color 1

# Synthetic test (no camera/mic needed) or stream an audio file
python3 host/av_stream.py --host <C64_IP> --ntsc --test-pattern --test-tone
python3 host/av_stream.py --host <C64_IP> --ntsc --audio-file song.mp3 --audio-rate 3500
```
Useful flags: `--fps N`, `--audio-rate HZ` (`1500..6000`, default `3000`), `--no-audio`, `--no-xor`, `--no-ack`, `--pkt-delay-us N`, `--no-mirror`, `--gain F`, `--duration S`.

### `host/canvas.py` — Drawing Primitives Canvas
In-memory C64 bitmap canvas supporting `point`, `line`, `rect`, `circle`, and `ellipse` (outline and filled) in both **Hires (320×200)** and **Koala multicolor (160×200)** modes, flushing minimal `MEM_SPARSE`/`MEM_RLE` deltas (or atomic Bank 1 ↔ Bank 2 `flip()`):
```bash
python3 -m host.canvas --host <C64_IP> --ntsc --mode hires
python3 -m host.canvas --host <C64_IP> --ntsc --mode koala
```

### `host/movie.py` — REU Full-Screen Movie Encoder & Remote Player
Packs Koala or Hires frames + synchronized 4-bit digi audio into a `"C64M"` `.reu` image (`10,240 B`/frame; up to **1,638 frames** in a 16 MB REU), uploads via FTP, and plays back double-buffered from REU DMA at 15/20/30/60 fps:
```bash
# 1. Generate & upload a 6s 30 fps Koala plasma-tunnel demo movie -> /Temp/movie.reu
python3 host/movie.py --demo --duration 6 --fps 30 --ntsc --upload --host <C64_IP>

# 2. Or convert any video file (.mp4/.mkv/.mov/.gif/.webm) & upload
python3 host/movie.py --input clip.mp4 --mode koala --fps 20 --duration 15 --ntsc --upload --host <C64_IP>
#    (For black-and-white/pillarboxed films, try: --mode hires --mono --crop-43)

# 3. On Ultimate II+: Enable REU (16 MB), highlight /Temp/movie.reu -> RETURN -> "Load into REU",
#    load & run /Temp/engine.prg, then trigger playback remotely:
python3 host/movie.py --loop --host <C64_IP>   # or --play (once)
python3 host/movie.py --stop --host <C64_IP>   # stop & restore status screen
```

## Firmware Compatibility
Firmware **3.16+** supports `OPEN_UDP_LOCAL` and a fixed local port `6400`. On older firmware (e.g. `3.11`), `engine.prg` automatically falls back to `OPEN_UDP` and periodically sends `C64U-HELLO` so the host learns the C64's ephemeral port. See [docs/UCI_HARDWARE.md](docs/UCI_HARDWARE.md) for details.
