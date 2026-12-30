# C64 Memory Map

| Address Range | Size | Purpose |
|---|---|---|
| `$0002`–`$0066` | 101 B | Engine zero page (UCI, packet cursor, RLE, burst, SID, FLIP, raster, sprite mux, digi NMI, ACK, REU movie, `INPUT_SUB`/`INPUT_STATE`, `EXIT`, `STOP_HELD`) |
| `$00F0`–`$00F9` | 7 B | Temp pointers for `MEM_WRITE`, ASCII copy (`$F0`–`$F4`), sprite ptr table (`$F8`–`$F9`); `$FB`–`$FE` free |
| `$0400`–`$07E7` | 1 KB | Default Screen RAM (status UI) |
| `$0801`–`$232C` | ~6.8 KB | Unified `c64/engine.prg` (must stay `< $3000`; enforced by `scripts/verify_vice.py`) |
| `$1000`–`$1FFF` | 4 KB | VIC-II Bank 0 Character ROM shadow (always visible to VIC-II in Bank 0) |
| `$3000`–`$33E7` | 1 KB | **Demo Screen Buffer A** (`$D018 = $C4`, used by `host/python/demo.py` / `c64-demo` with ROM charset) |
| `$3400`–`$37E7` | 1 KB | **Demo Screen Buffer B** (`$D018 = $D4`, used by `host/python/demo.py` / `c64-demo` with ROM charset) |
| `$3800`–`$3FFF` | 2 KB | **Sprite Shape RAM / Custom Charset (Bank 0):** up to 32 sprites × 64 B (`ptr = $E0..$FF`), `av_stream.py` charset (`$D018 = $CE`), or `dungeon.py` 128-tile charset (`$3800–$3BFF`) + sprites (`$3C00–$3FFF`, `ptr = $F0..$FF`) |
| `$4000`–`$7FFF` | 16 KB | **VIC Bank 1** (Full-screen Bitmap A: screen `$4000`, bitmap `$6000`–`$7F3F`) |
| `$8000`–`$BFFF` | 16 KB | **VIC Bank 2** (Full-screen Bitmap B: screen `$8000`, bitmap `$A000`–`$BF3F`) |
| `$C000`–`$C0FF` | 256 B | **SID Audio Ring Buffer** (page-aligned, 10×25 B lock-free SPSC slots) |
| `$C100`–`$C1FF` | 256 B | **Raster Split Table (Back Buffer)** (`count:u8` + up to 80 `[line, reg_lo, val]`) |
| `$C200`–`$C2FF` | 256 B | **Raster Split Table (Front Buffer)** (swapped from `$C100` on vblank) |
| `$C300`–`$C4FF` | 512 B | **UCI Control Response Buffer** (startup `IDENTIFY`/`OPEN_UDP*`, REU header/audio scratch; `READ_SOCKET` is zero-copy) |
| `$C500`–`$C51F` | 32 B | **UCI Status String Buffer** (NUL-terminated ASCII, e.g. `00,OK`, `02,NO DATA`) |
| `$C520`–`$C547` | 40 B | **Saved UI Header Snapshot** (`NET IDENT` + `UDP MODE`/`PORT` for `RUN/STOP` main-screen restore) |
| `$C600`–`$C61F` | 32 B | **UCI Command Construction Buffer** |
| `$C700`–`$C7FF` | 256 B | **Sprite Multiplex Table (Back Buffer)** (`count:u8` + up to 48 `[x_lo, y, ptr, color, flags]`) |
| `$C800`–`$C8FF` | 256 B | **Sprite Multiplex Table (Front Buffer)** (swapped from `$C700` on vblank) |
| `$C900`–`$CCFF` | 1 KB | **Digi PCM Audio Ring Buffer** (2,048 packed 4-bit samples, CIA2 NMI ~3.5 kHz) |
| `$D000`–`$DFFF` | 4 KB | I/O Space (VIC-II `$D000`, SID `$D400`, Color RAM `$D800`, CIA `$DC00/$DD00`, UCI `$DF1C–$DF1F`) |
| `$FFFA`–`$FFFF` | 6 B | Direct NMI (`irq_rti` / `nmi_digi`) and IRQ (`irq_vblank` / `irq_raster`) vectors (`$01 = $35`) |

> Note: After opening the UDP socket, the engine disables CIA1/CIA2 IRQs (`$DC0D`/`$DD0D = $7F`) and writes `$01 = $35` to bank out BASIC and KERNAL ROMs while keeping I/O (`$D000`–`$DFFF`) mapped in.
