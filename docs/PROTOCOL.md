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
