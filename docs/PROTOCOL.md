# Binary UDP Wire Protocol (v1)

All multi-byte integers are **little-endian** (6510 native order).
Keep each UDP datagram **<= 512 bytes** so the C64 main loop can drain packets quickly without missing raster IRQs.

## Datagram Header (4 bytes)
| Offset | Size | Field | Description |
|---|---|---|---|
| `0` | `u8` | `magic` | Always `0xC6` |
| `1` | `u8` | `version` | Protocol version (`0x01`) |
| `2` | `u8` | `seq` | Rolling sequence number (`0–255`) for drop detection |
| `3` | `u8` | `chunk_count` | Number of chunks packed into this datagram |

## Chunk Format
Each chunk begins with a 1-byte `chunk_id` followed by its payload:

| Chunk ID | Name | Payload Layout | C64 Action |
|---|---|---|---|
| `0x01` | `MEM_WRITE` | `addr: u16`, `len: u16`, `data: u8[len]` | Copy `len` bytes into back-buffer RAM at `addr` |
| `0x02` | `SID_FRAME` | `regs: u8[25]` | Push 25 SID register bytes (`$D400`–`$D418`) to audio ring buffer |
| `0x03` | `RASTER_LIST` | `count: u8`, entries: `[line: u8, reg_lo: u8, val: u8] * count` | Queue mid-screen VIC-II (`$D000 + reg_lo`) writes |
| `0x04` | `FLIP` | `vic_bank: u8`, `d018: u8`, `d016: u8`, `d011: u8` | Set `FRAME_READY = 1`; swap atomically on next vblank IRQ |
| `0x05` | `PING` | `token: u8` | Optional echo / heartbeat (border flash in debug builds) |
| `0x06` | `SPRITE_LIST` | `count: u8`, entries: `[x_lo: u8, y: u8, ptr: u8, color: u8, flags: u8] * count` | Queue Y-sorted multiplexed sprites (max 48; swapped on vblank) |
| `0x07` | `MEM_RLE` | `addr: u16`, `enc_len: u16`, `data: u8[enc_len]` | PackBits-style RLE decompress into RAM at `addr` |
| `0x08` | `DIGI_PCM` | `count: u8`, `samples: u8[count]` | Push 4-bit packed PCM pairs (hi nibble first) to `$C900`–`$CCFF` digi ring buffer; `count = 0` stops CIA2 NMI |
| `0x09` | `MEM_SPARSE` | `count: u8`, entries: `[addr_lo: u8, addr_hi: u8, val: u8] * count` | Write scattered single-byte updates directly to RAM / Color RAM (ideal for live video deltas) |
| `0x0A` | `MEM_NIBBLE` | `addr: u16`, `pair_count: u8`, `data: u8[pair_count]` | Unpack 4-bit nibble pairs (`hi` then `lo`) to `pair_count * 2` bytes at `addr` (cuts `quarter`/`color` frames in half!) |
| `0x0B` | `MEM_XOR_RLE` | `addr: u16`, `enc_len: u16`, `data: u8[enc_len]` | PackBits-style RLE XORed in place into RAM at `addr` (skips zero runs in O(1); massive `hires` delta speedup) |
| `0x0C` | `ACK_REQ` | `token: u8` | After `READ_SOCKET` completes, echo 2-byte UDP reply `[0xA6, token]` via `WRITE_SOCKET` for zero-drop flow control |
| `0x0D` | `REU_PLAY` | `cmd: u8` | Control REU movie playback from `"C64M"` image at REU `$000000`: `0=stop`, `1=play once`, `2=loop` |
| `0x0E` | `INPUT_SUB` | `ip: u8[4]`, `port: u16`, `interval: u8` | Subscribe to upstream `INPUT_STATE` (`0xB6`) joystick + keyboard packets via dedicated `OPEN_UDP` TX socket (`ZP_TX_SOCK`); `interval = 0` disables and closes TX socket. Also routes `ACK_REQ` (`0x0C`) replies through `ZP_TX_SOCK` when open (fixing fw 3.16+ replies). |
| `0x0F` | `EXIT` | `mode: u8` | Gracefully stop IRQs/NMI/SID/sprites, close `ZP_TX_SOCK` & `ZP_SOCK` (`$03 $09`), restore `$01 = $37` ROMs, and warm-reset to `READY.` (`$FCE2`). Also triggered locally via **`C=` + `RUN/STOP`**. |

## Upstream UDP Datagrams (C64 → Host)

| Magic | Size | Layout | Description |
|---|---|---|---|
| `0xA6` | 2 B | `[0xA6, token: u8]` | `ACK_REQ` (`0x0C`) flow-control echo (sent via `ZP_TX_SOCK` when open) |
| `0xB6` | 13 B | `[0xB6, seq: u8, joy2: u8, joy1: u8, keys: u8[8], flags: u8]` | `INPUT_STATE`: active-high Joystick 2 (`$DC00`), Joystick 1 (`$DC01`), full 8×8 C64 keyboard matrix (rows `0..7`), reserved `flags`. Sent on change or ~1 s heartbeat (max 1 per `interval` vblanks). |

Joystick bits (`joy2`/`joy1`, active-high): `bit 0 = Up`, `bit 1 = Down`, `bit 2 = Left`, `bit 3 = Right`, `bit 4 = Fire`.

`SPRITE_LIST` `flags` bits: `bit 0 = X MSB ($D010)`, `bit 1 = multicolor ($D01C)`,
`bit 2 = double-X ($D01D)`, `bit 3 = double-Y ($D017)`, `bit 4 = behind bg ($D01B)`.
`count = 0` disables all hardware sprites (`$D015 = 0`) on the next vblank.

`MEM_RLE` control bytes:
- `ctrl & 0x80` (`128..255`): repeat next byte `(ctrl & 0x7F) + 2` times (`2..129`).
- `0..127`: copy next `ctrl + 1` literal bytes (`1..128`).

## Implementation Notes (`c64/engine.prg`)
- **Packet size cap:** `READ_SOCKET` requests up to **1400 bytes** (`$0578`, safely below Ethernet MTU 1500) streamed **zero-copy directly from `$DF1E`** into target RAM/Color RAM/buffers — bypassing `$C300–$C4FF` completely and handling multi-block `Data More` (896 B UCI block size on firmware 3.16+) seamlessly. (`$C300–$C4FF` is used only for startup control responses.)
- **Burst-drain polling:** When `READ_SOCKET` returns `00,OK`, the main loop skips the idle throttle delay and redundant status-row redraw to drain back-to-back bitmap packets at maximum UCI speed.
- **`MEM_WRITE` (`0x01`) & `MEM_RLE` (`0x07`):** Full 16-bit destination pointer and length counters (handles payloads > 255 bytes crossing page boundaries cleanly).
- **`SID_FRAME` (`0x02`):** Queued in a lock-free 256-byte ring buffer at `$C000` (up to 10 frames; overflow frames are dropped cleanly while preserving chunk parsing). Popped 25 bytes/frame via an unrolled loop in the line-250 vblank IRQ.
- **`RASTER_LIST` (`0x03`):** Max **80** entries (`1 + 80×3 = 241` bytes), double-buffered at `$C100`/`$C200` and swapped on vblank (works standalone or paired with `FLIP`). Consecutive entries sharing the same `line` are coalesced in a single IRQ; `reg_lo` is clamped to VIC-II (`< $2F`); `count = 0` clears the active split table on the next vblank.
- **`FLIP` (`0x04`):** Staged in zero page and applied atomically in the line-250 vblank IRQ. Preserves the upper 6 IEC bus bits of `$DD00` and masks bit 7 (`RST8`) of `$D011` so the vblank IRQ stays armed.
- **`SPRITE_LIST` (`0x06`):** Max **48** entries (`1 + 48×5 = 241` bytes), double-buffered at `$C700`/`$C800` and swapped on vblank. The host MUST sort entries by ascending `y` with at most 8 overlapping sprites per scanline; the C64 loads slots 0–7 on vblank and multiplexes entries 8+ round-robin via the unified `irq_raster` dispatcher (waking at `y - 3` for badline headroom, coalesced with `RASTER_LIST`). Each muxed sprite update takes ~245 cycles (~3.8–4 scanlines), so space consecutive sprites `>= 5` scanlines apart and keep `sprites[i].y >= sprites[i-8].y + 24`. Sprite pointers (`screen_base + $03F8`) are derived dynamically from vblank `$DD00` + `$D018`. On NTSC (shorter vblank), `<= 24` sprites per frame is recommended when paired with SID + `RASTER_LIST` updates.
- **`DIGI_PCM` (`0x08`):** 1 KB lock-free ring buffer at `$C900`–`$CCFF` (2,048 4-bit samples ≈ 0.57 s at ~3.5 kHz). Played via CIA2 Timer A NMI (`$FFFA`/`$FFFB`, reload `$011E` = 286 cycles → 3,576 Hz NTSC / 3,445 Hz PAL) writing `$D418` with 8580/6581 digi-boost (Voice 3 DC bias). High nibble plays first, low nibble second. `count = 0` stops Timer A NMI and silences `$D418`. Never touches UCI (`$DF1C`–`$DF1F`).
