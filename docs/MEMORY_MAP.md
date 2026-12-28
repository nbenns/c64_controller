# C64 Memory Map Plan (Draft)

| Address Range | Size | Purpose |
|---|---|---|
| `$0002`–`$00FF` | ~254 B | Zero page (keep `$FB`–`$FE` free for IRQ temp pointers) |
| `$0400`–`$07E7` | 1 KB | Default Screen RAM (debug / startup banner) |
| `$0801`–`$3FFF` | ~14 KB | Program code (`.prg` load address `$0801`), UCI driver, IRQ dispatcher |
| `$4000`–`$7FFF` | 16 KB | **VIC Bank 1 (Buffer A):** Screen A, Charset/Bitmap A, Sprites A |
| `$8000`–`$BFFF` | 16 KB | **VIC Bank 2 (Buffer B):** Screen B, Charset/Bitmap B, Sprites B |
| `$C000`–`$C0FF` | 256 B | **SID Audio Ring Buffer** (page-aligned for fast `INC` indexing) |
| `$C100`–`$C1FF` | 256 B | **Raster Split Table (Back Buffer)** |
| `$C200`–`$C2FF` | 256 B | **Raster Split Table (Front Buffer)** |
| `$C300`–`$C4FF` | 512 B | **UDP Packet Receive Buffer** (matches MTU cap) |
| `$D000`–`$DFFF` | 4 KB | I/O Space (VIC-II `$D000`, SID `$D400`, Color RAM `$D800`, CIA `$DC00/$DD00`, UCI `$DF1C–$DF1F`) |

> Note: When using VIC Bank 1/2, disable BASIC ROM (`$01 = $35` or `$36`) as needed.
