# Host Programs & CLI Reference

Complete parameter reference for all **18 host programs** (Python modules in `host/python/` and 16 matching Rust binaries in `host/rust/target/release/`), the **MCP server** (`host/python/mcp_server.py`), and hardware setup/deploy helpers.

All programs talk to `c64/engine.prg` over UDP port **6400** (source port must also be **6400** because Ultimate II+ UCI UDP sockets filter by source port).

---

## C64 Receiver Controls (`c64/engine.prg`)

| Key / Shortcut | Action |
|---|---|
| `RUN/STOP` | Force return to the main status screen (**keeps UDP sockets open**; stops SID/DIGI/REU/sprites/raster splits and restores Bank 0 text mode + saved `NET IDENT`/`UDP MODE`/`PORT`/`H:`). |
| `C=` + `RUN/STOP` | Gracefully shut down IRQs/NMI/SID/sprites, close both UDP sockets (`$03 $09`), restore `$01 = $37` ROMs, and warm-reset to `READY.` (`$FCE2`). |

**Border Status Legend:** `Green` = socket open & ready · `Red` = UCI not detected (enable in Ultimate II+ `F2` menu) · `Purple` = UCI command failed / timeout (diagnostics on rows 2, 5, 6).

---

## Program Index

| Program | Python Module | Rust Binary | Summary |
|---|---|---|---|
| [Streamer / Diagnostics](#1-streamerpy--c64-streamer) | `host.python.streamer` | `c64-streamer` | Low-level protocol tests, ping, copper bars, sprites, input monitor, remote `--exit` |
| [Combined Demo](#2-demopy--c64-demo) | `host.python.demo` | `c64-demo` | 3-voice SID chiptune + waving copper bars + double-buffered `$D016` scroller |
| [Full-Screen Bitmap](#3-bitmappy--c64-bitmap) | `host.python.bitmap` | `c64-bitmap` | Procedural or image-converted Koala (160×200) / Hires (320×200) streamer |
| [Drawing Canvas](#4-canvaspy--c64-canvas) | `host.python.canvas` | `c64-canvas` | Bitmap drawing primitives (`point`/`line`/`rect`/`circle`/`ellipse`) + delta flush |
| [Live A/V Streamer](#5-av_streampy--c64-av) | `host.python.av_stream` | `c64-av` | Live webcam video (`shade`/`quarter`/`color`/`hires*`, `--full-frame`) + mic/file 4-bit `DIGI_PCM` audio |
| [REU Movie Encoder/Player](#6-moviepy--c64-movie) | `host.python.movie` | `c64-movie` | Offline `"C64M"` `.reu` encoder, FTP uploader & remote `REU_PLAY` controller |
| [Star Trek LCARS](#7-lcarspy--c64-lcars) | `host.python.lcars` | `c64-lcars` | TNG Okudagram hires console, pulsing sprite LED pips & boot chime |
| [Haunted CRT Horror](#8-horrorpy--c64-horror) | `host.python.horror` | `c64-horror` | Calm/screaming skull animation, eye sprite & SID drone/shriek |
| [Haunted BASIC V2](#9-haunted_basicpy--c64-haunted-basic) | `host.python.haunted_basic` | `c64-haunted-basic` | Possessed BASIC typing sequence + `espeak-ng` whispered `DIGI_PCM` |
| [Cyberpunk 2084](#10-cyberpunkpy--c64-cyberpunk) | `host.python.cyberpunk` | `c64-cyberpunk` | NEO-TOKYO skyline, flying spinner sprite & dark-synthwave SID |
| [Science & Math](#11-sciencepy--c64-science) | `host.python.science` | `c64-science` | 60 fps sprite visualizers: Lissajous, Lorenz, Bohr atom, solar system & Maxwell EM wave (bold 8×8 C64 font) |
| [Desk Dashboard](#12-dashboardpy--c64-dashboard) | `host.python.dashboard` | `c64-dashboard` | Cell-diffed system, GPU, Podman, net, weather, Git/CI dashboard + spoken alerts |
| [News Feed Terminal](#13-news_feedpy--c64-news) | `host.python.news_feed` | `c64-news` | Live paginated RSS conflict & world news terminal (BBC/UN/Al Jazeera/NYT) |
| [Gravity Siege](#14-gamepy--c64-game) | `host.python.game` | `c64-game` | 60 fps N-body arcade shooter with 11 sprites, HUD & AI autopilot |
| [Crypt of Ether](#15-dungeonpy--c64-dungeon) | `host.python.dungeon` | `c64-dungeon` | 2-player 4×4 dungeon crawler (C64 P1 + Web CRT or 2nd C64 P2) |
| [Denthor #19 Fire](#16-firepy--c64-fire) | `host.python.fire` | `c64-fire` | Real-time flame effect (`--res low` 40×25 or `--res high` 80×50 shade) |
| [OpenCode AI Terminal](#17-ai_chatpy) | `host.python.ai_chat` | — | Interactive AI chat on the C64 keyboard powered by `opencode run`, optional SID TTS |
| [YouTube Live Streamer](#18-youtubepy) | `host.python.youtube` | — | Stream YouTube URLs, direct URLs, or local video files live with `DIGI_PCM` audio |

> **Common defaults:** Unless noted otherwise, `--host` defaults to the target C64 IP (pass your C64's IP explicitly, e.g., `--host <C64_IP>`), `--port` defaults to `6400`, `--source-port` defaults to `6400`, and timing defaults to **PAL (50 Hz)** unless `--ntsc` (**60 Hz**) is passed. All Python modules support `--test` for offline self-tests.

---

## 1. `streamer.py` / `c64-streamer`
Low-level diagnostic & protocol test tool covering ping, SID, text, copper bars, sprites, canvas animation, live input monitoring, and remote engine shutdown.

```bash
python3 -m host.python.streamer --host <C64_IP> --ntsc --ping --token 6
python3 -m host.python.streamer --host <C64_IP> --ntsc --stream-copper --copper-bars 3
python3 -m host.python.streamer --host <C64_IP> --ntsc --stream-sprites --sprite-count 16
python3 -m host.python.streamer --host <C64_IP> --ntsc --stream-input --duration 10
python3 -m host.python.streamer --host <C64_IP> --exit
host/rust/target/release/c64-streamer --host <C64_IP> --exit
```

| Flag | Default | Description |
|---|---|---|
| `--host` | *(required for live)* | C64 Ultimate II+ IP address |
| `--port` | `6400` | Target UDP port on C64 |
| `--source-port` | `6400` | Local UDP source port (must match Ultimate II+ filter) |
| `--ping` | off | Send `PING` (`0x05`) datagrams |
| `--token` | `0x05` | `PING` token byte (lower 4 bits set `$D020` border color) |
| `--stream-audio` | off | Stream real-time SID frames (`0x02`) |
| `--stream-text` | off | Stream double-buffered text frames |
| `--stream-copper` | off | Stream animated `RASTER_LIST` (`0x03`) copper bars |
| `--copper-bars` | `1` | Distinct colored copper bars (`1..8`) |
| `--border-only` | off | Update only `$D020` border for `--stream-copper` (keeps bg black) |
| `--copper-stripes` | `auto` | Gradient stripes per bar (`auto`, `3`, `5`, `7`) *(Python)* |
| `--stream-sprites` | off | Stream standalone multiplexed `SPRITE_LIST` (`0x06`) test |
| `--sprite-count` | `16` | Sprite count for `--stream-sprites` (`1..48`) |
| `--stream-canvas` | off | Animate drawing primitives on C64 bitmap canvas |
| `--canvas-mode` | `hires` | Bitmap mode for `--stream-canvas` (`hires` 320×200, `koala` 160×200) |
| `--stream-input` | off | Subscribe via `INPUT_SUB` (`0x0E`), verify `ACK_REQ`, print `INPUT_STATE` (`0xB6`) |
| `--duration` | `20.0` | Duration in seconds for `--stream-input` (`0` = until Ctrl+C) |
| `--exit` | off | Send `EXIT` (`0x0F`) to close both UCI sockets and warm-reset C64 to `READY.` |
| `--ntsc` | off | Use NTSC timing (60 fps, 1,022,727 Hz SID clock); default PAL (50 fps) |
| `--wait-hello` | off | Wait up to 10 s for `C64U-HELLO` (firmware `< 3.16`) *(Python)* |
| `--dry-run` | off | Print packet hex instead of transmitting |
| `--test` | off | Run serialization unit tests *(Python)* |

---

## 2. `demo.py` / `c64-demo`
Combined remote demoscene showcase: 3-voice filtered SID chiptune, waving copper bars, and a tear-free `$3000`/`$3400` double-buffered `$D016` scroller.

```bash
python3 -m host.python.demo --host <C64_IP> --ntsc --message "HELLO C64"
host/rust/target/release/c64-demo --host <C64_IP> --ntsc --duration 30
```

| Flag | Default | Description |
|---|---|---|
| `--host` | — | C64 Ultimate II+ IP address |
| `--port` | `6400` | Target UDP port on C64 |
| `--source-port` | `6400` | Local UDP source port *(Python)* |
| `--ntsc` | off | NTSC 60 fps / 1,022,727 Hz SID clock (default PAL 50 fps) |
| `--duration` | `30.0` | Duration in seconds (`0` = until Ctrl+C) |
| `--message` | built-in | Custom scroller message text *(Python)* |
| `--dry-run` | off | Print frame stats without sending UDP |
| `--test` | off | Run demo packet self-tests *(Python)* |

---

## 3. `bitmap.py` / `c64-bitmap`
Full-screen Koala (`.kla`/`.koa`, 160×200 multicolor) or Hires (320×200) image converter and procedural demo streamer using RLE compression across VIC Bank 1 / Bank 2.

```bash
python3 -m host.python.bitmap --host <C64_IP> --ntsc --demo plasma --duration 15
python3 -m host.python.bitmap --host <C64_IP> --ntsc --file photo.png --mode koala
python3 -m host.python.bitmap --host <C64_IP> --ntsc --file sketch.png --mode hires --no-dither
host/rust/target/release/c64-bitmap --host <C64_IP> --demo plasma --duration 15
```

| Flag | Default | Description |
|---|---|---|
| `--host` | — | C64 Ultimate II+ IP address |
| `--port` | `6400` | Target UDP port on C64 |
| `--source-port` | `6400` | Local UDP source port *(Python)* |
| `--ntsc` | off | NTSC timing note (60 Hz) *(Python)* |
| `--demo` | — | Built-in procedural graphic (`palette`, `checker`, `plasma`) |
| `--file` | — | Path to a Koala (`.kla`/`.koa`) or PNG/JPG/BMP image *(Pillow required for raster images in Python)* |
| `--mode` | `koala` | Output mode when converting images (`koala`, `hires`) *(Python)* |
| `--no-dither` | off | Disable Floyd-Steinberg dithering *(Python)* |
| `--duration` | `0` | Display/animation duration in seconds (`0` = until Ctrl+C) |
| `--pkt-delay` | auto | Inter-packet delay in seconds (default: auto-paced for 6502/UCI) *(Python)* |
| `--dry-run` | off | Print packet stats instead of sending |
| `--test` | off | Run bitmap self-tests *(Python)* |

---

## 4. `canvas.py` / `c64-canvas`
Demonstrates the `C64Canvas` bitmap drawing primitive library (`clear`, `point`, `line`, `rect`, `circle`, `ellipse`) with minimal delta flushes.

```bash
python3 -m host.python.canvas --host <C64_IP> --ntsc --mode hires --duration 10
host/rust/target/release/c64-canvas --host <C64_IP> --mode koala --duration 10
```

| Flag | Default | Description |
|---|---|---|
| `--host` | — | C64 Ultimate II+ IP address |
| `--port` | `6400` | Target UDP port |
| `--ntsc` | off | Use NTSC timing *(Python)* |
| `--mode` | `hires` | Bitmap mode (`hires`, `koala`) |
| `--duration` | `6.0` | Hold final drawing for `N` seconds |
| `--dry-run` | off | Simulate without sending UDP *(Rust)* |
| `--test` | off | Run canvas primitive self-tests *(Python)* |

---

## 5. `av_stream.py` / `c64-av`
Real-time webcam video + microphone (or audio file) streamer combining 8 C64 video modes (`shade`, `shade-color`, `quarter`, `color`, `koala`, `hires`, `hires-gray`, `hires-color`) with tuned 4-bit `DIGI_PCM` audio via CIA2 Timer A NMI. Requires `ffmpeg` for capture/audio filtering.

```bash
python3 -m host.python.av_stream --host <C64_IP> --ntsc --mode shade-color
python3 -m host.python.av_stream --host <C64_IP> --ntsc --mode koala --full-frame
python3 -m host.python.av_stream --host <C64_IP> --ntsc --mode hires --hires-style clean --brightness 1.2
python3 -m host.python.av_stream --host <C64_IP> --ntsc --mode hires-gray --full-frame --hires-style dither --no-audio
python3 -m host.python.av_stream --host <C64_IP> --ntsc --mode hires-gray --hires-style wide --attr-deadband 24 --no-audio
python3 -m host.python.av_stream --host <C64_IP> --ntsc --mode hires-color --hires-style atkinson --full-frame --no-audio
python3 -m host.python.av_stream --host <C64_IP> --ntsc --test-pattern --test-tone --duration 10
python3 -m host.python.av_stream --host <C64_IP> --ntsc --audio-file track.mp3 --no-mirror
host/rust/target/release/c64-av --host <C64_IP> --ntsc --device /dev/video0
```

| Flag | Default | Description |
|---|---|---|
| `--host` | — | C64 Ultimate II+ IP address |
| `--port` | `6400` | Target UDP port |
| `--source-port` | `6400` | Local UDP source port *(Python)* |
| `--ntsc` | off | NTSC timing (3,576 Hz digi); default PAL (3,445 Hz) |
| `--mode` | `shade` | Video mode: `shade` (80×50 4-level), `shade-color` (80×50 64 perceived colors), `quarter` (80×50 1-bit), `color` (40×25), `koala` (160×200 4-color/cell), `hires` (320×200 mono), `hires-gray` (320×200 5-level grayscale), `hires-color` (320×200 16-color per-cell fg/bg) *(Python)* |
| `--hires-style` | `clean` | Hires style: `clean` (fast crisp), `wide` (160×100 2×2), `dither` (Bayer), `atkinson` (OKLab + 2-means + Bill Atkinson diffusion) *(Python)* |
| `--hires-solver` | `fast` | Color-pair solver for `hires-color`: `fast` (RGB LUT) or `oklab` (perceptual OKLab + 2-color k-means) *(Python)* |
| `--brightness` | `1.0` | Luma brightness multiplier for `hires` / `hires-gray` / `hires-color` (e.g. `1.25` lifts shadows) *(Python)* |
| `--attr-deadband` | `18` | Per-cell `$4000` color hysteresis in `hires-gray` / `hires-color` delta mode (`0` disables) *(Python)* |
| `--no-xor` | off | Stateless cell-aligned updates in `hires` / `hires-gray` / `hires-color` (no XOR ghosting) *(Python)* |
| `--full-frame` | off | Send complete full frame every time (zero deltas/XOR; double-buffered Bank 1 ↔ Bank 2 with atomic `FLIP` for `hires`/`hires-gray`/`hires-color`) *(Python)* |
| `--interlace` | off | Alternate even/odd scanlines in `hires` / `hires-gray` / `hires-color` (~2× smaller deltas) *(Python)* |
| `--pkt-delay-us` | `85` | Per-byte pacing delay in microseconds (used when `ACK_REQ` is disabled/unavailable) *(Python)* |
| `--no-ack` | off | Disable `ACK_REQ` flow-control auto-pacing (when enabled, opens `ZP_TX_SOCK` via `INPUT_SUB` `interval=255` so fw 3.16+ replies work, and closes it on exit) *(Python)* |
| `--color` | `1` | Tint color `0..15` for `quarter`/`hires` (e.g. `1` white, `13` green) |
| `--device` | `/dev/video0` | V4L2 camera device |
| `--fps` | auto | Delta mode: `15` (`shade`/`quarter`/`color`), `6` (`hires*`). With `--full-frame`: `8` (`shade`/`quarter`/`color`), `2` (`hires*`). |
| `--threshold` | `-1` | Fixed luma threshold for `quarter`/`hires` mode (`-1` = outlier-resistant `p45` auto in `hires`) *(Python)* |
| `--no-mirror` | off | Disable horizontal mirror on webcam |
| `--no-audio` | off | Disable audio streaming |
| `--audio-only` | off | Stream audio only (blanks screen `$D011=$0B` for zero VIC badline jitter) *(Python)* |
| `--audio-rate` | `5000` | 4-bit digi sample rate in Hz (`1500..6000`; `0` = native `3576`/`3445`) |
| `--audio-device` | `default` | PulseAudio/PipeWire or ALSA source name |
| `--raw-audio` | off | Disable highpass/lowpass/EQ/gate/compressor filter chain |
| `--denoise` | off | Enable FFT broadband denoise (`afftdn`) *(Python)* |
| `--gate-threshold` | `0.010` | Noise gate threshold (`0.01..0.2`, raise to cut echo) |
| `--audio-file` | — | Stream audio from file (mp3/wav/etc.) instead of mic *(Python)* |
| `--gain` | `2.5` | Audio gain multiplier for 4-bit digi (soft `tanh` limiter) |
| `--test-pattern` | off | Synthetic video instead of camera *(Python)* |
| `--test-tone` | off | Synthetic arpeggio instead of mic *(Python)* |
| `--duration` | `0` | Duration in seconds (`0` = until Ctrl+C) |
| `--test` | off | Run A/V self-tests *(Python)* |

> **Anti-flicker & flow-control notes:**
> - **Auto-exposure (`hires`):** Uses the **45th percentile (`p45`)** instead of `(min+max)//2` so bright lamps or windows do not crush indoor faces to black.
> - **Delta anti-flicker (`hires-gray`/`hires-color`):** Applies motion-adaptive temporal smoothing (`|Δ| < 14` blends `0.25*new + 0.75*prev`; `|Δ| ≥ 14` passes straight through), per-cell `$4000` hysteresis (`--attr-deadband`), and rolling 1-row self-heal (`320 B` bitmap + `40 B` attrs) every 2nd frame when XOR is enabled.
> - **Grayscale vs. color:** `hires-gray` restricts cells to the 5 true C64 grays (`0`, `11`, `12`, `15`, `1`) — zero chroma noise and tight `$4000` compression. `shade-color` adds per-cell Color RAM (`MEM_NIBBLE`) to `shade` (64 perceived colors in hires text mode); `koala` gives 160×200 4-color-per-cell multicolor. Use `--full-frame` for tear-free double-buffered Bank 1 ↔ Bank 2 refresh, or `--hires-style atkinson` / `--hires-solver oklab` for perceptual OKLab + 2-color k-means.
> - **Tuned audio & terminal safety:** Uses the shared `pack_soft_digi4()` `tanh` limiter (`--gain 2.5`), 24 dB/oct brickwall anti-alias lowpass, `+4 dB` presence EQ (`1.4 kHz`), relaxed `agate` (`0.010`), 3-stage prime + ACK'd `rate_chunk`, spaced standalone sends, `a_ok`/`a_miss` counters, and `-nostdin` / `stdin=DEVNULL` so `Ctrl+C` never corrupts terminal echo.

---

## 6. `movie.py` / `c64-movie`
Offline `"C64M"` REU movie encoder (for Ultimate II+ 16 MB REU), FTP uploader (`/Temp/movie.reu`), and remote `REU_PLAY` (`0x0D`) playback controller.

```bash
# Encode a 3D procedural plasma movie, upload via FTP, and loop on hardware:
python3 -m host.python.movie --demo --output media/demo.reu --ntsc --upload --host <C64_IP> --loop

# Encode an MP4 in monochrome hires cropped to 4:3:
python3 -m host.python.movie --input clip.mp4 --output media/clip.reu --mode hires --mono --crop-43 --fps 30 --duration 12 --ntsc

# Remote playback control (after loading /Temp/movie.reu in Ultimate II+):
python3 -m host.python.movie --host <C64_IP> --play
python3 -m host.python.movie --host <C64_IP> --loop
python3 -m host.python.movie --host <C64_IP> --stop
host/rust/target/release/c64-movie --host <C64_IP> --loop
```

| Flag | Default | Description |
|---|---|---|
| `--input` | — | Input video file (`.mp4`/`.mkv`/`.mov`/`.gif`/`.webm`) *(Python)* |
| `--demo` | off | Generate procedural 3D plasma-tunnel movie *(Python)* |
| `--output` | — | Output `.reu` file path |
| `--mode` | `koala` | Bitmap mode (`koala`, `hires`) *(Python)* |
| `--fps` | `30` | Target FPS (`15`, `20`, `30`, `60`) |
| `--duration` | `6` | Max movie duration in seconds |
| `--reu-mb` | `16` | Target REU size in MB *(Python)* |
| `--ntsc` | off | NTSC timing (60 Hz); default PAL (50 Hz) |
| `--no-audio` | off | Encode video without digi audio *(Python)* |
| `--audio-rate` | `3600` | Target 4-bit digi rate in Hz (`1500..8000`; auto-capped to 220 B/frame) |
| `--no-dither` | off | Disable dithering *(Python)* |
| `--mono` | off | Clean monochrome white-on-black hires (ideal for B&W films) *(Python)* |
| `--crop-43` | off | Center-crop source video to 4:3 (removes pillarboxes) *(Python)* |
| `--upload` | off | Upload `.reu` to `/Temp/movie.reu` over FTP *(Python)* |
| `--host` | — | C64 Ultimate II+ IP address |
| `--port` | `6400` | Target UDP port |
| `--play` | off | Send `REU_PLAY(1)` (play once) |
| `--loop` | off | Send `REU_PLAY(2)` (loop) |
| `--stop` | off | Send `REU_PLAY(0)` (stop) |
| `--test` | off | Run REU movie self-tests *(Python)* |

---

## 7. `lcars.py` / `c64-lcars`
Star Trek: TNG LCARS Okudagram console with pulsing sprite LED pips and computer boot chime.

```bash
python3 -m host.python.lcars --host <C64_IP> --ntsc --duration 20
host/rust/target/release/c64-lcars --host <C64_IP> --ntsc --hold
```

| Flag | Default | Description |
|---|---|---|
| `--host` | — | Ultimate II+ IP address |
| `--port` | `6400` | Target UDP port |
| `--ntsc` | off | NTSC timing (default PAL) |
| `--duration` | `0` | Pulse LED pips for `N` seconds (`0` = until Ctrl+C) |
| `--hold` | off | Leave LCARS displayed on exit (don't restore status screen) |
| `--no-sound` | off | Skip the TNG boot chime |
| `--dry-run` | off | Build packets without sending UDP |
| `--test` | off | Run self-tests *(Python)* |

---

## 8. `horror.py` / `c64-horror`
Haunted CRT horror animation switching between calm and screaming skull bitmaps with tracking eye sprite and SID drone/shriek.

```bash
python3 -m host.python.horror --host <C64_IP> --ntsc
host/rust/target/release/c64-horror --host <C64_IP> --ntsc --hold --no-sound
```

| Flag | Default | Description |
|---|---|---|
| `--host` | — | Ultimate II+ IP address |
| `--port` | `6400` | Target UDP port |
| `--ntsc` | off | NTSC 60 Hz timing (default PAL 50 Hz) |
| `--no-sound` | off | Run silently without SID drone/shriek |
| `--hold` | off | Leave final skull on screen on exit |
| `--dry-run` | off | Build packets without sending UDP |
| `--test` | off | Run self-tests *(Python)* |

---

## 9. `haunted_basic.py` / `c64-haunted-basic`
Possessed C64 BASIC V2 horror sequence that types itself out, glitches into dual-bank bitmaps, and speaks whispered `DIGI_PCM` voice via `espeak-ng`.

```bash
python3 -m host.python.haunted_basic --host <C64_IP> --ntsc
host/rust/target/release/c64-haunted-basic --host <C64_IP> --ntsc --no-voice
```

| Flag | Default | Description |
|---|---|---|
| `--host` | — | Ultimate II+ IP address |
| `--port` | `6400` | Target UDP port |
| `--ntsc` | off | NTSC 60 Hz timing (default PAL 50 Hz) |
| `--no-sound` | off | Disable SID audio & whispers |
| `--no-voice` | off | Skip `espeak-ng` whispered `DIGI_PCM` voice |
| `--hold` | off | Leave `GOODNIGHT.` screen visible on exit |
| `--dry-run` | off | Build packets without sending UDP |
| `--test` | off | Run self-tests *(Python)* |

---

## 10. `cyberpunk.py` / `c64-cyberpunk`
NEO-TOKYO 2084 cyberpunk skyline bitmap with flying spinner sprite and dark-synthwave SID soundtrack.

```bash
python3 -m host.python.cyberpunk --host <C64_IP> --ntsc --duration 30
host/rust/target/release/c64-cyberpunk --host <C64_IP> --ntsc --hold
```

| Flag | Default | Description |
|---|---|---|
| `--host` | — | Ultimate II+ IP address |
| `--port` | `6400` | Target UDP port |
| `--ntsc` | off | NTSC 60 Hz timing (default PAL 50 Hz) |
| `--duration` | `0` | Duration in seconds (`0` = until Ctrl+C) |
| `--no-sound` | off | Run silently without synthwave SID audio |
| `--hold` | off | Leave cyber-city displayed on exit |
| `--dry-run` | off | Build packets without sending UDP |
| `--test` | off | Run self-tests *(Python)* |

---

## 11. `science.py` / `c64-science`
Five 60 fps hardware-sprite science & math visualizers over static 320×200 hires backdrops with SID harmonic sonification: `lissajous`, `lorenz`, `bohr`, `solar`, and **`maxwell`** (3D EM wave + bold 8×8 Maxwell's equations).

**C64 Controls:** `SPACE` or Joystick Fire cycles scenes.

```bash
python3 -m host.python.science --host <C64_IP> --ntsc
python3 -m host.python.science --host <C64_IP> --ntsc --mode maxwell
python3 -m host.python.science --host <C64_IP> --ntsc --mode lorenz
host/rust/target/release/c64-science --host <C64_IP> --ntsc --mode all --seconds 15
```

| Flag | Default | Description |
|---|---|---|
| `--host` | — | Ultimate II+ IP address |
| `--port` | `6400` | Target UDP port |
| `--ntsc` | off | Use NTSC 60 Hz timing |
| `--mode` | `all` | Scene: `all`, `lissajous`, `lorenz`, `bohr`, `solar`, `maxwell` *(Python)* |
| `--seconds` | `12.0` | Seconds per scene in `--mode all` |
| `--no-sound` / `--no-audio` | off | Disable SID harmonic sonification (`--no-audio` alias in Python) |
| `--dry-run` | off | Simulate without sending UDP |
| `--test` | off | Run self-tests *(Python)* |

---

## 12. `dashboard.py` / `c64-dashboard`
Live Desk Companion rendering a cell-diffed 320×200 hires dashboard (clock, hostname, CPU/GPU, RAM/swap, load/uptime/Docker-Podman/temp/disk, net RX/TX sparkline, optional weather via `open-meteo.com`, Git branch/commit & GitHub Actions CI) with 50/60 Hz border status effects and non-blocking spoken alerts (`espeak-ng` + `ffmpeg`).

**C64 Controls (via `INPUT_STATE` `0xB6`):**
- `B` / Joystick Fire — cycle border mode (`black` → `status` → `copper`)
- `R` — refresh weather + git immediately

```bash
python3 -m host.python.dashboard --host <C64_IP> --ntsc
python3 -m host.python.dashboard --host <C64_IP> --ntsc --lat 40.71 --lon -74.01 --city "NYC" --border copper
host/rust/target/release/c64-dashboard --host <C64_IP> --ntsc --no-voice
```

| Flag | Default | Description |
|---|---|---|
| `--host` | — | Ultimate II+ IP address |
| `--port` | `6400` | Target UDP port |
| `--ntsc` | off | Use NTSC timing |
| `--lat` | auto | Weather latitude (auto-detected if omitted) *(Python)* |
| `--lon` | auto | Weather longitude (auto-detected if omitted) *(Python)* |
| `--city` | auto | Weather panel label (auto-detected if omitted) |
| `--no-weather` | off | Disable `open-meteo` weather fetches *(Python)* |
| `--no-ci` | off | Disable GitHub Actions CI status checks |
| `--repo` | auto | GitHub `owner/repo` for CI (auto-detected from `origin`) |
| `--no-alerts` | off | Disable SID chime and spoken alerts on WARN/ALERT |
| `--no-voice` | off | Disable spoken `DIGI_PCM` alerts (keep SID chime) |
| `--border` | `status` | Initial border mode (`status`, `black`, `copper`) |
| `--dry-run` | off | Build packets without sending UDP |
| `--test` | off | Run self-tests *(Python)* |

---

## 13. `news_feed.py` / `c64-news`
Live paginated Conflict & World News RSS terminal pulling BBC World, UN Peace & Security, Al Jazeera, and NYT World into crisp 5-item 320×200 hires cards.

**C64 Controls (via `INPUT_STATE` `0xB6`):**
- `N` / Joy Right / Fire — next page
- `P` / Joy Left — previous page
- `F` — toggle `WAR` vs `ALL` world news filter
- `R` — force-refresh RSS feeds

```bash
python3 -m host.python.news_feed --host <C64_IP> --ntsc
python3 -m host.python.news_feed --host <C64_IP> --ntsc --filter all --page-seconds 15
host/rust/target/release/c64-news --host <C64_IP> --ntsc --filter war
```

| Flag | Default | Description |
|---|---|---|
| `--host` | — | Ultimate II+ IP address |
| `--port` | `6400` | Target UDP port |
| `--ntsc` | off | Use NTSC timing |
| `--filter` | `war` | `'war'`, `'all'`, or comma-separated keywords |
| `--page-seconds` | `0` | Auto-advance interval per page (`0` = manual only) |
| `--refresh-seconds` | `300.0` | RSS refresh interval in seconds *(Python)* |
| `--dry-run` | off | Render offline sample without sending UDP |
| `--test` | off | Run self-tests *(Python)* |

---

## 14. `game.py` / `c64-game`
**GRAVITY SIEGE** — 60 fps host-powered arcade shooter featuring N-body gravity well physics, boids swarmers, 11 custom sprites, dynamic `RASTER_LIST` neon horizon, hires HUD, 3-voice SID music/SFX, and AI attract mode.

**C64 Controls:** Joystick 2 (or 1) or keyboard `WASD` + `SPACE` / `RETURN` (starts playing from autopilot when you press Fire/`SPACE`).

```bash
python3 -m host.python.game --host <C64_IP> --ntsc
python3 -m host.python.game --host <C64_IP> --ntsc --autopilot
host/rust/target/release/c64-game --host <C64_IP> --ntsc
```

| Flag | Default | Description |
|---|---|---|
| `--host` | — | Ultimate II+ IP address |
| `--port` | `6400` | Target UDP port |
| `--ntsc` | off | NTSC 60 Hz timing (default PAL 50 Hz) |
| `--autopilot` | off | Let the AI play continuously |
| `--no-sound` | off | Disable SID music & SFX |
| `--dry-run` | off | Simulate frames without UDP |
| `--test` | off | Run self-tests *(Python)* |

---

## 15. `dungeon.py` / `c64-dungeon`
**CRYPT OF ETHER** — 2-player networked 4×4 dungeon crawler (16 rooms) with custom tile charset, sprites, co-op rendezvous/revive, and Sanctum Lich boss. Player 2 defaults to a zero-dependency C64-styled Web CRT client (`http://127.0.0.1:8080`).

**Controls:**
- **Player 1 (C64):** Joystick 2 (or 1) or `WASD` + `SPACE` (attack)
- **Player 2 (Web CRT):** `WASD`/Arrows + `SPACE` (attack) + `E` (heal/revive)

```bash
python3 -m host.python.dungeon --host <C64_IP> --ntsc
python3 -m host.python.dungeon --host <P1_IP> --p2-host <P2_IP> --ntsc
python3 -m host.python.dungeon --host <C64_IP> --ntsc --solo
host/rust/target/release/c64-dungeon --host <C64_IP> --ntsc --web-port 8080
```

| Flag | Default | Description |
|---|---|---|
| `--host` | — | Player 1 Ultimate II+ IP address |
| `--port` | `6400` | Target UDP port for Player 1 |
| `--p2-host` | — | Optional second real C64 IP for Player 2 *(Python)* |
| `--p2-port` | `6400` | UDP port for second real C64 *(Python)* |
| `--web-host` | `127.0.0.1` | Bind host for Player 2 Web CRT client *(Python)* |
| `--web-port` | `8080` | Port for Player 2 Web CRT client |
| `--no-browser` | off | Do not auto-open P2 browser window *(Python)* |
| `--solo` | off | Single-player mode (P1 only) |
| `--ntsc` | off | Use NTSC 60 Hz timing |
| `--dry-run` | off | Simulate frames without UDP |
| `--test` | off | Run self-tests *(Python)* |

---

## 16. `fire.py` / `c64-fire`
Denthor/Asphyxia VGA Trainer #19 real-time flame effect with 5 switchable palettes, random coals, 4-neighbor cooling, wind, intensity, and optional fireplace crackle SID audio.

**C64 Controls (via `INPUT_STATE` `0xB6`):**
- `Up` / `W` — raise intensity
- `Down` / `S` — lower intensity
- `Left` / `A` · `Right` / `D` — wind direction
- `Fire` / `SPACE` — cycle palette (`denthor` → `fire` → `plasma` → `arcane` → `venom`)

```bash
python3 -m host.python.fire --host <C64_IP> --ntsc --res high
python3 -m host.python.fire --host <C64_IP> --ntsc --res low --palette arcane
host/rust/target/release/c64-fire --host <C64_IP> --ntsc --res high --duration 30
```

| Flag | Default | Description |
|---|---|---|
| `--host` | — | Ultimate II+ IP address |
| `--port` | `6400` | Target UDP port |
| `--ntsc` | off | Use NTSC timing |
| `--res` | `low` | `low` = 40×25 per-cell Color RAM (`MEM_NIBBLE`, ~512 B/frame); `high` = 80×50 2×2 shade sub-pixels + Color RAM (~877 B/frame) |
| `--palette` | `denthor` | Initial palette (`denthor`, `fire`, `plasma`, `arcane`, `venom`) |
| `--duration` | `0` | Duration in seconds (`0` = until Ctrl+C) |
| `--no-sound` | off | Disable fireplace crackle SID audio |
| `--dry-run` | off | Simulate without sending UDP |
| `--test` | off | Run self-tests *(Python)* |

---

## 17. `ai_chat.py`
Interactive **OpenCode AI Terminal** running natively in crisp **40×25 C64 text mode** (`$3000` Screen RAM + `$D800` Color RAM + ROM charset). Type directly on the C64 keyboard (via `INPUT_STATE` `0xB6`) or host stdin; prompts invoke `opencode run --format json` on the host with multi-turn session memory and optional SID TTS replies (`espeak-ng` + `DIGI_PCM`).

**C64 Controls:**
- Letters / numbers / `SHIFT`ed punctuation — type prompt (max 76 chars)
- `RETURN` — send prompt to OpenCode
- `DEL` — backspace (with key repeat) · `HOME` — clear input line
- `CRSR_D` / `SHIFT+CRSR_D` — scroll active view (chat or thoughts) down / up
- `F1` — clear active view · `F3` — start new OpenCode session (clears both) · `F5` — toggle SID voice TTS · **`F7` — toggle `CHAT` ↔ `THOUGHTS` view** (shows AI reasoning traces from `--thinking`; `THK` badge lights in header when new thoughts arrive)

```bash
python3 -m host.python.ai_chat --host <C64_IP> --ntsc
python3 -m host.python.ai_chat --host <C64_IP> --ntsc --voice
python3 -m host.python.ai_chat --host <C64_IP> --ntsc --model google/gemini-2.5-flash
python3 -m host.python.ai_chat --host <C64_IP> --ntsc --standalone
```

| Flag | Default | Description |
|---|---|---|
| `--host` | `192.168.1.64` | Ultimate II+ IP address |
| `--port` | `6400` | Target UDP port |
| `--source-port` | `6400` | Local UDP source port |
| `--ntsc` | off | Use NTSC timing (default PAL) |
| `--model` | — | Optional OpenCode model (`provider/model[#variant]`) |
| `--agent` | — | Optional OpenCode agent name |
| `--session` | — | Resume an existing OpenCode session ID |
| `--server` | — | Connect to an existing OpenCode server URL |
| `--standalone` | off | Use a private standalone OpenCode server |
| `--no-hint` | off | Send prompts verbatim without the 40-col plain-ASCII formatting hint |
| `--voice` | off | Speak AI replies aloud via C64 SID `DIGI_PCM` (toggle anytime with `F5`) |
| `--voice-engine` | `auto` | TTS engine: `auto` (prefers `flite`), `flite`, or `espeak-ng` |
| `--tts-voice` | `slt` / `en-us` | Voice name (`flite`: `slt`, `rms`, `awb`, `kal16`; `espeak-ng`: `en-us`, `en-gb`, etc.) |
| `--voice-rate` | `4800` | `DIGI_PCM` sample rate in Hz (`1500..6000`) |
| `--no-sound` | off | Disable keyboard click & chime SFX |
| `--dry-run` | off | Do not transmit UDP packets |
| `--test` | off | Run self-tests |

---

## 18. `youtube.py`
Stream **YouTube videos**, direct media URLs (`.mp4`/`.mkv`/`.webm`/`.m3u8`), or local video files live to the C64 with synchronized 4-bit `DIGI_PCM` audio, `ACK_REQ` flow control (auto-opens `ZP_TX_SOCK` on fw `3.16+`), and **all 8 C64 video modes** (`shade`, `shade-color`, `quarter`, `color`, `koala`, `hires`, `hires-gray`, `hires-color`). Uses HLS (`m3u8`) split `yt-dlp` pipes in isolated temp directories/process groups (clean `Ctrl+C`, no `--Frag*` races) and a lossless blocking audio reader.

**Prerequisites:** `sudo dnf install -y yt-dlp ffmpeg` *(Fedora; `yt-dlp` is only needed for YouTube/page URLs — local files and direct `.mp4` URLs only need `ffmpeg`)*.

```bash
python3 -m host.python.youtube --host <C64_IP> --ntsc --mode shade-color "https://www.youtube.com/watch?v=..."
python3 -m host.python.youtube --host <C64_IP> --ntsc --mode koala --full-frame "<URL>"
python3 -m host.python.youtube --host <C64_IP> --ntsc --mode hires-color --hires-style atkinson --full-frame "<URL>"
python3 -m host.python.youtube --host <C64_IP> --ntsc --mode color --crop-43 "<URL>"
python3 -m host.python.youtube --host <C64_IP> --ntsc --audio-only "<URL>"
python3 -m host.python.youtube --host <C64_IP> --ntsc --start 0:30 --duration 60 "<URL>"
python3 -m host.python.youtube --host <C64_IP> --ntsc clip.mp4
```

| Flag | Default | Description |
|---|---|---|
| `source` | — | YouTube URL, direct video URL, or local video file path |
| `--host` | `192.168.1.64` | Ultimate II+ IP address |
| `--port` / `--source-port` | `6400` | Target / local UDP port |
| `--ntsc` | off | Use NTSC timing (default PAL) |
| `--mode` | `shade` | `shade`, `shade-color` (80×50 64-shade color), `quarter`, `color`, `koala` (160×200 4-color/cell), `hires`, `hires-gray`, `hires-color` |
| `--hires-style` | `wide` | `clean`, `wide`, `dither`, `atkinson` (OKLab + 2-means + Atkinson diffusion) for `hires*` modes |
| `--hires-solver` | `fast` | Color-pair solver for `hires-color`: `fast` (RGB LUT) or `oklab` (perceptual OKLab + 2-color k-means) |
| `--brightness` | `1.0` | Gamma/contrast lift in `ffmpeg` across all 6 modes (e.g. `1.35` for dark games) |
| `--attr-deadband` | `18` | Per-cell `$4000` hysteresis in `hires-gray` / `hires-color` delta mode |
| `--full-frame` | off | Double-buffered full frame refresh (Bank 1 ↔ 2 for `hires*`) |
| `--no-xor` / `--interlace` | off | Stateless cell updates / alternate scanlines in `hires*` delta mode |
| `--crop-43` | off | Center-crop 16:9 YouTube video to authentic 4:3 C64 aspect ratio |
| `--color` | `1` | Tint color `0..15` for `quarter` / `hires` |
| `--fps` | auto | `12`/`5` in delta mode, `8`/`2` with `--full-frame` |
| `--start` | — | Seek start timestamp (e.g. `0:30` or `01:15:00`) |
| `--duration` | `0` | Max seconds to play (`0` = full video) |
| `--max-height` | `360` | Max `yt-dlp` source video height (prefers HLS `m3u8` to avoid 403s) |
| `--cookies-from-browser` | — | Pass browser cookies to `yt-dlp` (e.g. `firefox`, `chrome`) |
| `--no-audio` | off | Disable `DIGI_PCM` audio |
| `--audio-only` | off | Stream audio only (blanks screen `$D011=$0B` for zero VIC badline jitter) |
| `--audio-rate` | `5000` | 4-bit digi sample rate in Hz (`1500..6000`, `5000` = bright `2.2 kHz` voice; `0` = native `3576`/`3445`) |
| `--gain` | `2.5` | Audio gain multiplier for 4-bit digi (soft `tanh` limiter) |
| `--pkt-delay-us` | `85` | Open-loop pacing delay µs/byte (when `--no-ack`) |
| `--no-ack` | off | Disable `ACK_REQ` flow control |
| `--test-pattern` | off | Stream synthetic video/audio without a URL |
| `--test` | off | Run self-tests |

---

## MCP Server (`host/python/mcp_server.py`)
Zero-dependency JSON-RPC 2.0 stdio MCP server exposing **21 C64 control tools** (configured in `opencode.jsonc` under `mcp.servers.c64`; binds UDP port `6400` lazily on first send):

| Tool | Description |
|---|---|
| `c64_status` | Return current connection settings, sequence counter, sent packet count, and canvas state |
| `c64_configure` | Update target C64 IP, port, NTSC/PAL timing, or `dry_run` mode |
| `c64_discover` | Scan local `/24` subnets for Ultimate II+ FTP servers (port 21) |
| `c64_ping` | Send a `PING` chunk (flashes border `$D020` on the status screen); optional `wait_ack: true` verifies `ACK_REQ` (`0x0C`/`0xA6`) RTT |
| `c64_read_input` | Subscribe via `INPUT_SUB` (`0x0E`) and read live C64 joystick & 8×8 keyboard state (`INPUT_STATE` `0xB6`) |
| `c64_exit_engine` | Send `EXIT` (`0x0F`) to close both UCI UDP sockets on the C64, warm-reset to `READY.`, and release port `6400` |
| `c64_disconnect` | Restore Bank 0 status screen (stopping audio/REU/overlays) and release UDP port `6400` (keeps `engine.prg` running) |
| `c64_canvas_init` | Create/reset persistent bitmap canvas (`hires` 320×200 or `koala` 160×200) |
| `c64_canvas_draw` | Draw batch primitives (`clear`, `point`, `line`, `rect`, `circle`, `ellipse`) & flush deltas |
| `c64_canvas_present` | Send full canvas bitmap and flip VIC-II to display it (retries `FLIP` 3×) |
| `c64_canvas_flush` | Push minimal delta updates (`MEM_SPARSE`/`MEM_RLE`/`MEM_WRITE`) |
| `c64_write_text` | Write ASCII text to screen RAM (default `$0400`) with optional color & flip to Bank 0 text |
| `c64_show_bitmap` | Display built-in bitmap (`palette`, `checker`, `plasma`) or convert `.kla`/`.koa`/image |
| `c64_set_copper_bars` | Display waving copper bars via `RASTER_LIST` (`bar_count=0` clears) |
| `c64_set_sprites` | Display multiplexed sprites (`0` disables, `1..48` orb layout, or explicit array) |
| `c64_play_sid_note` | Play a SID tone (`freq_hz`), mute (`mute=true`), or send raw 25-byte `regs_hex` |
| `c64_reu_movie` | Control REU movie playback from `"C64M"` image at REU `$000000` |
| `c64_mem_write` | Write raw bytes to C64 RAM or I/O registers (max 1,390 B/call) |
| `c64_flip` | Send atomic vblank `FLIP` (`$DD00`, `$D018`, `$D016`, `$D011`) |
| `c64_speak` | Synthesize speech (`espeak-ng` or `flite`) and stream via 4-bit `DIGI_PCM` |
| `c64_deploy` | Upload `c64/engine.prg` to `/Temp/engine.prg` over Ethernet FTP |

---

## Setup, Deploy & Verification Helpers

| Script | Usage | Purpose |
|---|---|---|
| `tools/discover_c64.py` | `python3 tools/discover_c64.py` | Scan local `/24` subnets for active Ultimate II+ FTP servers (port 21) |
| `scripts/deploy_c64.py` | `python3 scripts/deploy_c64.py --host <C64_IP>` | Upload `c64/engine.prg` to `/Temp/engine.prg` over Ethernet FTP |
| `scripts/verify_vice.py` | `make verify` / `python3 scripts/verify_vice.py` | Build C/asm, run all unit/self/consistency/integration/6502-UCI tests + VICE smoke check |
