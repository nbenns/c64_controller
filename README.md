# C64 Ultimate II+ Remote Demo Engine

A raster-synchronized remote demo engine where a modern host (**Python** or **Rust**, both backed by **`host/c/libc64streamer.so`**) streams graphics, raster split tables, multiplexed sprites, drawing primitives, SID register frames, live camera video + 4-bit digi voice audio, text-to-speech, and REU movies over Ethernet UDP to a real **Commodore 64** equipped with an **Ultimate II+** cartridge.

---

## Highlights (Wire Protocol `0x01`–`0x0F`)
- **Pure `ca65`/`ld65` C64 receiver (`c64/engine.prg`, `6,957 B`, `$0801–$232C`):** Zero-copy `$DF1E` `READ_SOCKET` streaming up to 1,400 B (multi-block `Data More` safe), burst-drain polling, direct hardware vectors (`$01 = $35`), and automatic `OPEN_UDP_LOCAL` (fw 3.16+) / `OPEN_UDP` + `C64U-HELLO` fallback.
- **On-Screen Controls:** **`RUN/STOP`** forces return to the main status screen while keeping UDP sockets open; **`C=` + `RUN/STOP`** (or remote `--exit` / `EXIT` `0x0F`) stops IRQs/NMI/SID/sprites, closes both UDP sockets (`$03 $09`), restores `$01 = $37` ROMs, and warm-resets to `READY.` (`$FCE2`).
- **Bidirectional Input (`INPUT_SUB` `0x0E` / `INPUT_STATE` `0xB6`):** Dedicated `OPEN_UDP` TX socket (`ZP_TX_SOCK`) carrying joystick (`$DC00`/`$DC01`), full 8×8 keyboard matrix scans, and `ACK_REQ` (`0x0C`) flow-control replies on both fw `3.16+` and `3.11`.
- **Audio & Video:** Lock-free 256 B SID ring buffer (`SID_FRAME`), 4-bit `DIGI_PCM` CIA2 Timer A NMI (1 KB ring buffer, 1,500–6,000 Hz, 8580/6581 digi-boost), atomic vblank `FLIP`, double-buffered `RASTER_LIST` & 48-sprite `SPRITE_LIST`, `MEM_RLE` / `MEM_SPARSE` / `MEM_NIBBLE` / `MEM_XOR_RLE`, and `REU_PLAY` double-buffered movies.
- **Shared C ABI (`host/c/libc64streamer.so`):** Zero-heap C99 library loaded directly by both `host/python/` and `host/rust/`.
- **AI Agent Integration (MCP):** Zero-dependency JSON-RPC 2.0 stdio MCP server (`host/python/mcp_server.py`) with 21 tools including canvas drawing, sprites, copper bars, SID notes, `c64_speak` TTS, `c64_read_input`, and `c64_exit_engine`.

See **[docs/PROGRAMS.md](docs/PROGRAMS.md)** for full CLI flags, controls, and examples for all 16 programs and all 21 MCP tools.

---

## Project Layout
- **`c64/src/`** — Modular `ca65` receiver (`engine.s`, `zp.inc`, `chunks.inc`, `input.inc`, `reu.inc`, `uci.inc`, `irq.inc`, `diag.inc`, `ui.inc`).
- **`host/c/`** — Zero-heap C99 ABI library (`libc64streamer.so`) + C test binary.
- **`host/python/`** — Core SDK (`protocol.py`, `transport.py`, `decoder.py`, `palette.py`, `video_codec.py`, `client.py`, `canvas.py`, `mcp_server.py`) and 18 runnable CLI programs (incl. `ai_chat.py` OpenCode AI Terminal and `youtube.py` live streamer).
- **`host/rust/`** — Zero-external-dependency Rust crate linking `libc64streamer.so` with 16 matching binaries (`host/rust/target/release/c64-*`).
- **`scripts/`** — `verify_vice.py` (full test runner), `run_vice.py` (launch Flatpak VICE), `deploy_c64.py` (FTP upload).
- **`tools/`** — `discover_c64.py` (LAN scanner), `check_consistency.py` (cross-language checks), `test_uci_prg.py` (6502 CPU + UCI/VIC/CIA/REU simulator).
- **`media/`** — Gitignored local `.reu` movies and source clips.

---

## Quick Start

### 1. Install Prerequisites & Build
```bash
# Fedora
sudo dnf install -y gcc make cc65 python3 python3-pillow
sudo dnf install -y rust cargo ffmpeg espeak-ng flite   # optional: Rust, A/V, movies, TTS

# Ubuntu / Debian
sudo apt-get install -y gcc make cc65 python3 python3-pil
sudo apt-get install -y rustc cargo ffmpeg espeak-ng flite  # optional
```

Build from the repository root:
```bash
make all        # Assemble c64/engine.prg + build libc64streamer.so + run C & Python unit tests
make rust       # Build all 16 Rust release binaries (optional)
```
*(Python modules run directly via `python3 -m host.python.<module>`. Optional editable install: `pip install -e ".[images]"`.)*

### 2. Configure & Boot on Real Hardware (C64 + Ultimate II+)
1. Press **`F2`** on the C64 and set:
   - **`C64 and Cartridge Settings` → `Command Interface` = `Enabled`** *(required for `$DF1C`–`$DF1F`)*
   - **`Network Settings` → `FTP Server` = `Enabled`** *(for `scripts/deploy_c64.py`)*
   - *(Optional, REU movies only)* `RAM Expansion Unit = Enabled`, `REU Size = 16 MB`, `REU Preload = Disabled`
   - Save, exit, and reboot/reset the C64.
2. Discover the C64 IP (optional) and upload `c64/engine.prg`:
   ```bash
   python3 tools/discover_c64.py
   python3 scripts/deploy_c64.py --host <C64_IP>
   ```
3. On the C64, open the Ultimate II+ menu, select **`/Temp/engine.prg`**, and press **`RETURN`**.
   - **Green border:** socket open & ready (`LOCAL` / `PORT=1900` = `6400` on fw 3.16+, handle on row 2).
   - **Red border:** UCI not detected — enable `Command Interface` in `F2` menu and reset.
   - **Purple border:** UCI command failed / timeout — see diagnostics on rows 2, 4, 5, and 6.
4. Run a smoke test (add **`--ntsc`** for 60 Hz NTSC machines; omit for 50 Hz PAL):
   ```bash
   python3 -m host.python.streamer --host <C64_IP> --ntsc --ping --token 3
   ```

**Networking note (Port `6400`):** Ultimate II+ UDP sockets filter incoming packets by **source port `6400`**, so only one host process (streamer or active MCP call) can bind port `6400` at a time. On Linux, allow inbound UDP `6400` if replies (`C64U-HELLO`/`ACK_REQ`) are blocked (e.g., `sudo firewall-cmd --add-port=6400/udp`). Firmware `3.16+` uses `OPEN_UDP_LOCAL` (`$03 $0A`); older firmware falls back automatically to `OPEN_UDP` (`$03 $08`) + `C64U-HELLO`. See [docs/UCI_HARDWARE.md](docs/UCI_HARDWARE.md).

*(Optional webcam fix for `av_stream.py`: if a USB webcam stutters due to autosuspend, disable it with a udev rule setting `ATTR{power/autosuspend}="-1"` for its `idVendor`/`idProduct`.)*

### 3. Run Programs
Add **`--ntsc`** for NTSC (60 Hz) or omit for PAL (50 Hz). Full flag tables, C64 controls, and Rust equivalents for all 16 programs are in **[docs/PROGRAMS.md](docs/PROGRAMS.md)**.

```bash
# Python
python3 -m host.python.demo --host <C64_IP> --ntsc
python3 -m host.python.fire --host <C64_IP> --ntsc --res high
python3 -m host.python.game --host <C64_IP> --ntsc
python3 -m host.python.dashboard --host <C64_IP> --ntsc
python3 -m host.python.streamer --host <C64_IP> --exit

# Rust (after `make rust`)
host/rust/target/release/c64-demo --host <C64_IP> --ntsc
host/rust/target/release/c64-fire --host <C64_IP> --ntsc --res high
host/rust/target/release/c64-streamer --host <C64_IP> --exit
```

---

## Automated Tests & VICE Emulator
```bash
make verify     # C ABI + all Python tests + consistency + UDP loopback + 6502 UCI/REU model + VICE autostart
make host-test  # C ABI + all Python unit tests
make rust-test  # Rust unit tests (requires rustc + cargo)
make run-vice   # Launch Flatpak net.sf.VICE interactively (scripts/run_vice.py --stream)
```

> **VICE 3.10 note:** Released VICE does **not** emulate Ultimate II+ UCI (`$DF1C`–`$DF1F`; `-cartuc2` is the unrelated Universal Cartridge 2), so `engine.prg` boots to a **red border** in VICE — this is expected. `tools/test_uci_prg.py` and `host.python.tests.test_integration` (both run by `make verify`) provide full UCI/VIC/CIA/REU verification without hardware. Install Flatpak VICE with: `flatpak install -y flathub net.sf.VICE`.

---

## MCP Server Setup (OpenCode & AI Agents)
`host/python/mcp_server.py` is a zero-dependency JSON-RPC 2.0 stdio MCP server exposing 21 tools (see [docs/PROGRAMS.md#mcp-server-hostpythonmcp_serverpy](docs/PROGRAMS.md#mcp-server-hostpythonmcp_serverpy)). Requires `make host-lib` and Python 3.10+; optionally `Pillow` (image conversion) and `ffmpeg` + `espeak-ng`/`flite` (`c64_speak`).

Configured in **`opencode.jsonc`** (update `C64_HOST` and `C64_NTSC`):
```jsonc
{
  "$schema": "https://opencode.ai/config.json",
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
- **Environment overrides:** `C64_HOST`, `C64_PORT` (`6400`), `C64_SOURCE_PORT` (`6400`), `C64_NTSC` (`1`/`0`), `C64_DRY_RUN` (`0`/`1`), `C64_MCP_DEBUG` (`1` for tracebacks).
- **Lazy UDP port `6400`:** Bound only on the first send tool call; call `c64_disconnect` to restore the status screen and release port `6400`.
- **Check / reload / test:** `opencode mcp list`, run `/reload` after editing `mcp_server.py`, or run `python3 -m host.python.mcp_server --test`.

---

## Project Documentation
- [Host Programs & CLI Reference](docs/PROGRAMS.md) — all 16 Python/Rust programs, flags, controls, MCP tools & helpers
- [Binary UDP Wire Protocol](docs/PROTOCOL.md) — packet header, chunks `0x01`–`0x0F` & upstream `0xA6`/`0xB6`
- [C64 Memory Map](docs/MEMORY_MAP.md) — zero page, PRG, screen/bitmap & ring buffers
- [Ultimate II+ UCI Hardware Reference](docs/UCI_HARDWARE.md) — registers & Network Target `$03` commands
- [Project Scope & Milestones](docs/PROJECT_SCOPE.md)
- [Incremental Implementation Plan](docs/IMPLEMENTATION_PLAN.md)
