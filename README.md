# C64 Ultimate II+ Remote Demo Engine

A raster-synchronized remote demo engine where a modern host (**Python** or **Rust**, both backed by **`host/c/libc64streamer.so`**) streams graphics, raster split tables, multiplexed sprites, drawing primitives, SID register frames, live camera video + 4-bit digi voice audio, text-to-speech, and REU movies over Ethernet UDP to a real **Commodore 64** equipped with an **Ultimate II+** cartridge.

---

## Features (Wire Protocol `0x01`–`0x0F`)
- **Pure `ca65`/`ld65` C64 receiver (`c64/engine.prg`, `5,704 B`):** Zero-copy `$DF1E` `READ_SOCKET` streaming up to 1,400 B (multi-block `Data More` safe), burst-drain polling, direct hardware vectors (`$01 = $35`), and automatic `OPEN_UDP_LOCAL` (fw 3.16+) / `OPEN_UDP` + `C64U-HELLO` fallback.
- **Graceful Shutdown (`EXIT` `0x0F` / `C=` + `RUN/STOP`):** Stops IRQs/NMI/SID/sprites, closes both `ZP_TX_SOCK` and `ZP_SOCK` (`$03 $09`), restores `$01 = $37` ROMs, and warm-resets cleanly to `READY.` (`$FCE2`) so Ultimate II+ never keeps stale open UDP sockets.
- **Bidirectional Input (`INPUT_SUB` `0x0E` / `INPUT_STATE` `0xB6`):** Opens a dedicated `OPEN_UDP` TX socket (`ZP_TX_SOCK`) so upstream joystick (`$DC00`/`$DC01`), full 8×8 keyboard matrix scans, and **`ACK_REQ` (`0x0C`)** replies work cleanly on both fw `3.16+` and `3.11`.
- **Audio:** Lock-free 256-byte SID ring buffer (`SID_FRAME`, 50/60 Hz) **and** 4-bit packed PCM digi playback (`DIGI_PCM`, 1 KB ring buffer at `$C900`–`$CCFF`, CIA2 Timer A NMI with 8580/6581 digi-boost, runtime-tunable 1,500–6,000 Hz via `$DD04`/`$DD05`).
- **Display & Effects:** Atomic vblank `FLIP`, double-buffered `RASTER_LIST` (hblank-aligned `line - 1`, back-to-back `$D020`/`$D021` writes), double-buffered multiplexed **`SPRITE_LIST`** (up to 48 sprites, plain-sprite fast path, missed-`$D012` catch-up guard), PackBits **`MEM_RLE`**, **`MEM_SPARSE`**, **`MEM_NIBBLE`**, **`MEM_XOR_RLE`** (O(1) zero-skip), **`ACK_REQ`** flow control, and **`REU_PLAY`** double-buffered 30/60 fps movie playback with synced digi audio.
- **Shared C ABI (`host/c/libc64streamer.so`):** Zero-heap C99 library with `O(1)` `c64_packet_writer_t`, `c64_rle_encode`, `c64_pack_u8_to_digi4`, and `c64_streamer_create_ex` / `c64_streamer_poll_replies` / `c64_streamer_get_last_input`, loaded directly by both `host/python/` and `host/rust/`.
- **AI Agent Integration (MCP):** Zero-dependency JSON-RPC 2.0 stdio MCP server (`host/python/mcp_server.py`) with 19 tools including batched canvas drawing, hardware sprites, copper bars, SID notes, and `c64_speak` TTS.

---

## Project Layout
- **`c64/src/`:** Modular `ca65` receiver — `engine.s`, `zp.inc`, `chunks.inc` (`0x01`–`0x0C` + `nmi_digi`), `input.inc` (`0x0E` + `0xB6`), `reu.inc` (`0x0D`), `uci.inc`, `irq.inc`, `diag.inc`, `ui.inc`.
- **`host/c/`:** Portable zero-heap C99 ABI library (`libc64streamer.so`) + C test binary.
- **`host/python/`:** Core SDK & modules (`protocol.py`, `transport.py`, `decoder.py`, `palette.py`, `video_codec.py`, `client.py`, `canvas.py`, `mcp_server.py`), utilities/streamers (`streamer.py`, `demo.py`, `bitmap.py`, `av_stream.py`, `movie.py`, `dashboard.py`, `news_feed.py`), interactive games (`game.py`, `dungeon.py`), and demos (`science.py`, `fire.py`, `lcars.py`, `horror.py`, `haunted_basic.py`, `cyberpunk.py`).
- **`host/rust/`:** Zero-external-dependency Rust crate linking directly to `libc64streamer.so` with 16 matching binaries (`c64-streamer`, `c64-demo`, `c64-bitmap`, `c64-canvas`, `c64-av`, `c64-movie`, `c64-lcars`, `c64-horror`, `c64-haunted-basic`, `c64-cyberpunk`, `c64-science`, `c64-dashboard`, `c64-news`, `c64-game`, `c64-dungeon`, `c64-fire`).
- **`scripts/`:** `verify_vice.py` (automated build + test suite), `run_vice.py` (launch Flatpak VICE), `deploy_c64.py` (FTP upload).
- **`tools/`:** `discover_c64.py` (LAN scanner), `check_consistency.py` (cross-language checks), `test_uci_prg.py` (6502 CPU + UCI/VIC/CIA/REU simulator).
- **`media/`:** Gitignored local `.reu` movies and source clips.

---

## Detailed Setup Guide

### 1. Host Toolchain Prerequisites

#### Fedora (recommended)
```bash
# Required core build & C64 toolchain
sudo dnf install -y gcc make cc65 python3 python3-pillow

# Optional: Rust host binaries (host/rust/)
sudo dnf install -y rust cargo

# Optional: Live camera/mic streaming, REU movie transcoding, and c64_speak TTS
sudo dnf install -y ffmpeg espeak-ng flite
```

#### Ubuntu / Debian
```bash
sudo apt-get update
sudo apt-get install -y gcc make cc65 python3 python3-pil

# Optional
sudo apt-get install -y rustc cargo ffmpeg espeak-ng flite
```

#### Python Package (optional)
Everything runs directly from the repo root with `python3 -m host.python.<module>`. If you want an editable install:
```bash
pip install -e .             # core
pip install -e ".[images]"   # adds Pillow for PNG/JPG/BMP conversion
```

#### Build Everything
```bash
make c64        # Assemble c64/src/engine.s -> c64/engine.prg + c64/engine.dbg
make host-lib   # Build host/c/libc64streamer.so (gcc)
make all        # Build C64 PRG + C library + run C & Python unit tests
make rust       # Build release Rust binaries in host/rust/target/release/ (optional)
```

---

### 2. Real Hardware Setup (C64 + Ultimate II+)

#### Step A: Ultimate II+ Cartridge Settings
Press **`F2`** on the C64 to enter the Ultimate II+ menu and configure:
1. **`C64 and Cartridge Settings` → `Command Interface` = `Enabled`** *(required — enables `$DF1C`–`$DF1F`)*.
2. **`Network Settings`:** Connect Ethernet and verify the cartridge has a LAN IP (note it, e.g. `10.0.0.34`).
3. **`Network Settings` → `FTP Server` = `Enabled`** *(needed for `scripts/deploy_c64.py`)*.
4. *(Optional, for REU movies only)* **`C64 and Cartridge Settings`:**
   - `RAM Expansion Unit` = `Enabled`
   - `REU Size` = `16 MB`
   - `REU Preload` = `Disabled`
5. Save and exit the menu, then reboot/reset the C64 so settings take effect.

#### Step B: Find the Ultimate II+ IP (Optional)
```bash
python3 tools/discover_c64.py
# or: make discover
```
Scans your local `/24` subnets for port `21` (FTP) and prints banners.

#### Step C: Upload & Run `c64/engine.prg`
```bash
make c64
python3 scripts/deploy_c64.py --host <C64_IP>
# Example: python3 scripts/deploy_c64.py --host 10.0.0.34
```
This uploads `c64/engine.prg` via anonymous FTP to the first writable folder it finds (`/Temp/engine.prg`, `/Usb/engine.prg`, `/Flash/engine.prg`, or `/sd/engine.prg`).

On the C64, open the Ultimate II+ file browser, navigate to `Temp/` (or `Usb/`), select **`engine.prg`**, and press **`RETURN`**.

#### Step D: Read the Startup Status Screen
| Border Color | Meaning | Action |
|---|---|---|
| **Green** | Socket ready (`LOCAL`/`REMOTE`, `PORT=1900` = `6400` on fw 3.16+, socket handle on row 2) | Ready to stream! |
| **Red** | UCI not detected (`$DF1D & $7F != $49`) | Enable `Command Interface` in `F2` menu and reset |
| **Purple** | UCI command failed or timed out | Check diagnostic codes on rows 2, 4, 5, and 6 |

#### Step E: Host Networking & Port `6400` Rules
- **Source port `6400` is mandatory:** Ultimate II+ UDP sockets filter incoming packets by source port. Every host program binds local UDP port **`6400`**.
- **Only one process can bind port `6400` at a time.** Before running `make verify` (which binds `127.0.0.1:6400` for its loopback test) or switching between streamers/MCP tools, stop any other running streamer or call `c64_disconnect`.
- **Linux firewall:** If replies (`C64U-HELLO` / `ACK_REQ`) don't arrive, allow UDP port `6400` inbound from your LAN subnet (e.g., `sudo firewall-cmd --add-port=6400/udp`).
- **Firmware differences:**
  - **Firmware 3.16+:** Uses `OPEN_UDP_LOCAL` (`$03 $0A`) bound to fixed local port `6400`.
  - **Older firmware (e.g. 3.11):** Automatically falls back to `OPEN_UDP` (`$03 $08`) and periodically sends `C64U-HELLO` so the host learns the C64's ephemeral port.
  - See [docs/UCI_HARDWARE.md](docs/UCI_HARDWARE.md) for the full hardware spec.

#### Step F: Quick Hardware Smoke Test
Add **`--ntsc`** for NTSC machines (60 Hz, 1,022,727 Hz SID clock); omit it for PAL (50 Hz, 985,248 Hz SID clock).
```bash
python3 host/python/streamer.py --host <C64_IP> --ntsc --ping --token 3
```
You should see the border flash **cyan** on the status screen (or use `--stream-copper --copper-bars 4 --border-only`).

#### Step G: Optional USB Webcam Autosuspend Fix (for `av_stream.py`)
Some USB webcams (e.g. Logitech C920) stutter when Linux suspends their USB port. If needed, disable autosuspend via a udev rule (replace `idVendor`/`idProduct` from `lsusb`):
```bash
echo 'ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="046d", ATTR{idProduct}=="082d", ATTR{power/autosuspend}="-1"' \
  | sudo tee /etc/udev/rules.d/99-c920-no-autosuspend.rules
sudo udevadm control --reload-rules && sudo udevadm trigger
```

---

### 3. VICE Emulator Setup (Flatpak `net.sf.VICE`)

> **Important limitation:** Released **VICE 3.10** does **not** emulate the Ultimate II+ Command Interface (`$DF1C`–`$DF1F`) — its `-cartuc2` / **UC-2** option is for the unrelated Universal Cartridge 2 flash cart. When `c64/engine.prg` boots in VICE, it will auto-start cleanly and display a **red border** ("UCI not detected") — **this is expected**. *(Upstream [VICE Patch #456](https://sourceforge.net/p/vice-emu/patches/456) adds UCI network/HTTP emulation for future/custom builds.)*
>
> To test the full UCI receiver, packet decoding, `MEM_WRITE`, `MEM_RLE`, `FLIP`, `RASTER_LIST`, `SPRITE_LIST`, `DIGI_PCM`, `REU_PLAY`, and `INPUT_SUB`/`INPUT_STATE` without physical hardware, use **`tools/test_uci_prg.py`** (runs the real `c64/engine.prg` on a 6502 CPU simulator) and **`host.python.tests.test_integration`** (UDP loopback simulator), both included in **`make verify`**.

#### Step A: Install Flatpak VICE
```bash
# Add Flathub if not already configured
flatpak remote-add --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo

# Install VICE
flatpak install -y flathub net.sf.VICE

# Verify it launches
flatpak run net.sf.VICE --help | head -n 5
```

#### Step B: Run the Verification Suite (Headless VICE Smoke Test + 6502 UCI Model)
```bash
make verify
# Runs:
#   1. host/c/libc64streamer.so build + C unit tests
#   2. All Python unit tests (streamer, demo, bitmap, av_stream, movie, client, canvas, mcp_server, lcars, horror, haunted_basic, cyberpunk, game, dungeon, dashboard)
#   3. ca65/ld65 assembly of c64/engine.prg (enforces end address < $3000)
#   4. tools/check_consistency.py (chunk IDs, ZP symbols, RAM buffers, docs/MEMORY_MAP.md)
#   5. host.python.tests.test_integration (UDP loopback simulator on 127.0.0.1:6400)
#   6. tools/test_uci_prg.py (executes engine.prg on 6502 against spec-faithful UCI/VIC/CIA/REU model)
#   7. Flatpak VICE headless autostart check (-limitcycles 2000000 -autostart c64/engine.prg)
```

#### Step C: Launch VICE Interactively
```bash
make run-vice
# Equivalent to:
python3 scripts/run_vice.py --stream
```
Useful flags for `scripts/run_vice.py`:
- `--stream` — sends a test `PING` packet to `127.0.0.1:6400` after VICE boots
- `--stream-audio` — streams SID arpeggio frames
- `--stream-text` — streams double-buffered text frames
- `--host <IP> --port <PORT>` — override target address/port

*(If you run `net.sf.VICE` with a GUI on a machine without a display, e.g. CI/SSH, run the non-VICE checks individually: `make all && python3 tools/check_consistency.py && python3 tools/test_uci_prg.py && python3 -m host.python.tests.test_integration`.)*

---

### 4. MCP Server Setup (OpenCode & AI Agents)

This repo ships a **zero-dependency JSON-RPC 2.0 stdio MCP server** at **`host/python/mcp_server.py`** that lets an AI agent draw canvases, plot graphs, display bitmaps, place sprites, animate copper bars, play SID notes, speak via TTS, control REU movies, and deploy `engine.prg`.

#### Step A: Prerequisites
- Required: `host/c/libc64streamer.so` built via **`make host-lib`** and Python 3.10+.
- Optional:
  - `Pillow` (`python3-pillow`) for PNG/JPG/BMP conversion in `c64_show_bitmap`.
  - `ffmpeg` + `espeak-ng` (and optionally `flite`) for **`c64_speak`** TTS over SID `DIGI_PCM`.

#### Step B: Configure in OpenCode (`opencode.jsonc`)
This repository already includes the config in **`opencode.jsonc`** (OpenCode V2 schema — servers live under **`mcp.servers`**):
```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "instructions": [
    "AGENTS.md",
    "docs/PROJECT_SCOPE.md",
    "docs/PROTOCOL.md",
    "docs/MEMORY_MAP.md"
  ],
  "mcp": {
    "servers": {
      "c64": {
        "type": "local",
        "protocol": "legacy",
        "command": ["python3", "-m", "host.python.mcp_server"],
        "cwd": ".",
        "environment": {
          "C64_HOST": "10.0.0.34",
          "C64_NTSC": "1"
        }
      }
    }
  }
}
```
Update **`C64_HOST`** to match your Ultimate II+ IP and set **`C64_NTSC`** to `"0"` for PAL machines.

- **`protocol: "legacy"`** skips the OpenCode 2026-07-28 `server/discover` probe so the classic `initialize` stdio handshake connects immediately.
- To make it available globally across all projects instead of just this repo, copy the `c64` block into `~/.config/opencode/opencode.jsonc`.
- Verify connection status with:
  ```bash
  opencode mcp list
  ```
- After editing `host/python/mcp_server.py`, run **`/reload`** in OpenCode to pick up new or changed tools.

#### Step C: Environment Overrides
| Variable | Default | Purpose |
|---|---|---|
| `C64_HOST` | `10.0.0.34` | Target Ultimate II+ IP address |
| `C64_PORT` | `6400` | Target UDP port |
| `C64_SOURCE_PORT` | `6400` | Local UDP source port (keep `6400` for UCI) |
| `C64_NTSC` | `1` | `1`/`true` for NTSC 60 Hz, `0`/`false` for PAL 50 Hz |
| `C64_DRY_RUN` | `0` | `1`/`true` to build packets without transmitting UDP |
| `C64_MCP_DEBUG` | *(unset)* | Set to `1` to include Python tracebacks in tool error payloads |

#### Step D: Port `6400` Lifecycle (Lazy Socket)
- The MCP server opens UDP port **`6400` lazily** on the **first send tool call**, so leaving it registered in OpenCode does not block standalone streamers or `make verify` while idle.
- After using the MCP tools, call **`c64_disconnect`** (`restore: true` by default restores the Bank 0 status screen and silences SID/digi/REU/overlays; pass `restore: false` to leave the current drawing on screen while freeing port `6400`).

#### Step E: Available MCP Tools (19)
| Category | Tools |
|---|---|
| Connection & Setup | `c64_status`, `c64_configure`, `c64_discover`, `c64_ping`, `c64_disconnect`, `c64_deploy` |
| Drawing Canvas | `c64_canvas_init`, `c64_canvas_draw` (batched `clear`/`point`/`line`/`rect`/`circle`/`ellipse`), `c64_canvas_present`, `c64_canvas_flush` |
| Graphics & Overlays | `c64_write_text`, `c64_show_bitmap`, `c64_set_copper_bars`, `c64_set_sprites` |
| Audio & Speech | `c64_play_sid_note`, `c64_speak` (`espeak-ng` or `flite`, 1,500–6,000 Hz `DIGI_PCM`) |
| Movies & Low-Level | `c64_reu_movie`, `c64_mem_write`, `c64_flip` |

#### Step F: Standalone / Other MCP Clients
Any stdio MCP client can launch it with:
```bash
python3 -m host.python.mcp_server
```
Smoke-test the JSON-RPC protocol and all 19 tools offline:
```bash
python3 -m host.python.mcp_server --test
```

#### Step G: Troubleshooting
- **`Address already in use` on port `6400`:** Another streamer or an active MCP session still holds UDP port `6400`. Call `c64_disconnect` or stop the other process.
- **No sound / garbled speech from `c64_speak`:** Ensure `espeak-ng` (or `flite`) and `ffmpeg` are installed. The tool sends `DIGI_PCM` **before** `set_digi_rate()` so `engine.prg` doesn't overwrite `$DD04`/`$DD05` back to 3,576 Hz.
- **New MCP tool missing in OpenCode:** Run `/reload` in OpenCode after pulling or editing `host/python/mcp_server.py`.

---

## Automated Tests (No Hardware Needed)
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
python3 -m host.python.lcars --test
python3 -m host.python.horror --test
python3 -m host.python.haunted_basic --test
python3 -m host.python.cyberpunk --test
python3 -m host.python.game --test
python3 -m host.python.dungeon --test
python3 -m host.python.dashboard --test
python3 -m host.python.science --test
python3 -m host.python.news_feed --test
python3 -m host.python.fire --test
python3 tools/check_consistency.py
python3 tools/test_uci_prg.py
python3 -m host.python.tests.test_integration
```

---

## Programs & Usage
Add **`--ntsc`** on NTSC machines (60 fps); omit for PAL (50 fps).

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
python3 host/python/streamer.py --host <C64_IP> --ntsc --stream-input         # live joy/key + ACK test
python3 host/python/streamer.py --host <C64_IP> --exit                        # close sockets & reset to READY.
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

#### `host/python/lcars.py` — Star Trek: TNG LCARS Console
```bash
python3 -m host.python.lcars --host <C64_IP> --ntsc               # 15s pulsing LED pips + TNG chime
python3 -m host.python.lcars --host <C64_IP> --ntsc --duration 0 --hold
```

#### `host/python/horror.py` — Haunted CRT Horror Sequence
```bash
python3 -m host.python.horror --host <C64_IP> --ntsc               # 16s 4-act scare sequence
python3 -m host.python.horror --host <C64_IP> --ntsc --hold        # keep final skull visible
```

#### `host/python/haunted_basic.py` — Possessed C64 BASIC V2 Sequence
```bash
python3 -m host.python.haunted_basic --host <C64_IP> --ntsc        # fake boot + whispers + scare
python3 -m host.python.haunted_basic --host <C64_IP> --ntsc --hold # leave GOODNIGHT. on screen
```

#### `host/python/cyberpunk.py` — NEO-TOKYO 2084 Synthwave Demo
```bash
python3 -m host.python.cyberpunk --host <C64_IP> --ntsc            # 18s skyline + spinners + synthwave
python3 -m host.python.cyberpunk --host <C64_IP> --ntsc --duration 0 --hold
```

#### `host/python/fire.py` — Denthor/Asphyxia #19 Flame Effect (`--res low|high`)
Implements **Denthor/Asphyxia VGA Trainer #19**: full `0..255` precision heat buffer, random hot/cold coals on the bottom seed rows, classic 4-neighbor average directly underneath (`(1+2+3+4) >> 2`), and the **`black → blue → red → orange → yellow → white`** palette.
- **`--res low` (40×25, default):** True per-cell **Color RAM (`$D800`)** over solid `$A0` ROM blocks via two 250-pair **`MEM_NIBBLE` (`0x0A`, 512 B/frame)** chunks.
- **`--res high` (80×50):** 4× sharper sub-pixel flames (4,000 live pixels) using a 256-char 2×2 shade charset at `$3800`, double-buffered across `$3000` ↔ `$3400` via `MEM_RLE`.
```bash
python3 -m host.python.fire --host <C64_IP> --ntsc --res low
python3 -m host.python.fire --host <C64_IP> --ntsc --res high
```

#### `host/python/news_feed.py` — Live Conflict & World News Feed Terminal
Polls public RSS feeds (**BBC World**, **UN Peace & Security**, **Al Jazeera**, **NYT World** — zero API key), filters conflict/war headlines (toggleable to `ALL`), and renders crisp double-buffered 5-headline pages in 320×200 hires with **manual paging by default** (`N`/`P`/Fire page, `F` toggle `WAR`/`ALL`, `R` refresh; pass `--page-seconds 12` to auto-cycle).
```bash
python3 -m host.python.news_feed --host <C64_IP> --ntsc               # conflict/war headlines
python3 -m host.python.news_feed --host <C64_IP> --ntsc --filter all  # all world news
```

#### `host/python/science.py` — Science & Math 60 fps Visualizer Suite
Four silky-smooth hardware-sprite animations over crisp static 320×200 hires scientific backdrops with SID harmonic sonification (`SPACE`/Fire cycles scenes): **`lissajous`** (oscilloscope trail + exact `(a:b)` musical interval), **`lorenz`** (live RK4 butterfly effect with two diverging trajectories `Δx = 0.001`), **`bohr`** (3D tilted atomic shells + photon emission chimes), and **`solar`** (Keplerian solar orrery + comet).
```bash
python3 -m host.python.science --host <C64_IP> --ntsc               # auto-cycle all 4 scenes
python3 -m host.python.science --host <C64_IP> --ntsc --mode lorenz # single scene
```

#### `host/python/dashboard.py` — C64 Desk Companion Dashboard
Live 1 Hz cell-diffed 320×200 hires hardware dashboard showing **clock/date**, **CPU % + sparkline + GPU usage/temp** (`nvidia-smi`/AMD sysfs), **RAM/swap bars**, **load/uptime/Docker or Podman containers/temp/disk**, **live RX/TX network + sparkline**, **local weather** (auto-detected or `--lat`/`--lon`/`--city` via `open-meteo.com`, no API key), and **Git branch/state/HEAD + GitHub Actions CI status** (`gh` CLI or REST API). Includes **50/60 Hz border modes** (`B`/Fire cycles `black` / `status` [green, amber on CI run, pulsing red on alert/CI fail] / smooth `copper`; `R` refreshes) and **non-blocking spoken `DIGI_PCM` alerts** (`--no-voice` / `--no-alerts` to mute).
```bash
python3 -m host.python.dashboard --host <C64_IP> --ntsc
python3 -m host.python.dashboard --host <C64_IP> --ntsc --border status
```

#### `host/python/dungeon.py` — CRYPT OF ETHER (2-Player Co-op Dungeon Crawler)
Host-coordinated **4×4 (16-room)** flip-screen dungeon crawler with independent cameras per hero (zero scrolling lag, zero Color RAM streaks!). **P1 (Knight)** plays on the real C64 (Joystick 2/1 or `WASD`+`SPACE`); **P2 (Mage)** plays in a C64-styled Web CRT viewport at `http://127.0.0.1:8080` *(VICE does not emulate Ultimate II+ UCI, so the web client stands in for P2 — or pass `--solo`)*. Split up to grab both keys (`(3,0)` & `(2,3)`), track each other via HUD coords, meet in the same room to see & revive each other, and slay the **Lich** in `(3,3)`!
```bash
python3 -m host.python.dungeon --host <C64_IP> --ntsc             # P1 on C64 + P2 in Web CRT
python3 -m host.python.dungeon --host <C64_IP> --ntsc --web-host 0.0.0.0  # P2 from laptop/phone
python3 -m host.python.dungeon --host <C64_IP> --ntsc --solo      # single-player C64
```

#### `host/python/game.py` — GRAVITY SIEGE (Interactive 60 fps Arcade Game)
Requires the latest `c64/engine.prg` (`INPUT_SUB` `0x0E` / `INPUT_STATE` `0xB6`). Controls: **Joystick 2** (or 1) or **WASD + SPACE** (`RETURN` to restart); starts in AI attract mode until you press Fire/SPACE.
```bash
python3 -m host.python.game --host <C64_IP> --ntsc                  # interactive play
python3 -m host.python.game --host <C64_IP> --ntsc --autopilot      # watch the AI play
```

#### `host/python/movie.py` — REU Full-Screen Movie Encoder & Remote Player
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
host/rust/target/release/c64-streamer --host <C64_IP> --ntsc --stream-input

host/rust/target/release/c64-demo --host <C64_IP> --ntsc
host/rust/target/release/c64-bitmap --host <C64_IP> --ntsc --demo palette
host/rust/target/release/c64-bitmap --host <C64_IP> --ntsc --demo plasma --duration 15
host/rust/target/release/c64-bitmap --host <C64_IP> --ntsc --file picture.kla
host/rust/target/release/c64-canvas --host <C64_IP> --ntsc --mode hires
host/rust/target/release/c64-av --host <C64_IP> --ntsc --color 13
host/rust/target/release/c64-movie --output media/movie.reu --fps 30 --duration 6 --ntsc
host/rust/target/release/c64-movie --loop --host <C64_IP>
host/rust/target/release/c64-lcars --host <C64_IP> --ntsc --hold
host/rust/target/release/c64-horror --host <C64_IP> --ntsc
host/rust/target/release/c64-haunted-basic --host <C64_IP> --ntsc
host/rust/target/release/c64-cyberpunk --host <C64_IP> --ntsc
host/rust/target/release/c64-science --host <C64_IP> --ntsc --mode all
host/rust/target/release/c64-dashboard --host <C64_IP> --ntsc --border status
host/rust/target/release/c64-news --host <C64_IP> --ntsc
host/rust/target/release/c64-game --host <C64_IP> --ntsc
host/rust/target/release/c64-dungeon --host <C64_IP> --ntsc
host/rust/target/release/c64-fire --host <C64_IP> --ntsc
```

---

## Project Documentation
- [Host Programs & CLI Reference](docs/PROGRAMS.md)
- [Project Scope & Milestones](docs/PROJECT_SCOPE.md)
- [Incremental Implementation Plan](docs/IMPLEMENTATION_PLAN.md)
- [Binary UDP Wire Protocol](docs/PROTOCOL.md)
- [C64 Memory Map](docs/MEMORY_MAP.md)
- [Ultimate II+ UCI Network Target Hardware Reference](docs/UCI_HARDWARE.md)
