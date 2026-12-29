#!/usr/bin/env python3
"""Host streamer CLI & python bindings for the C64 Ultimate II+ Remote Demo Engine."""

# ruff: noqa: E402

import argparse
import ctypes
import os
import socket
import struct
import sys
import time

class _C64RasterEntry(ctypes.Structure):
    _fields_ = [("line", ctypes.c_uint8), ("reg_lo", ctypes.c_uint8), ("val", ctypes.c_uint8)]


class _C64SpriteEntry(ctypes.Structure):
    _fields_ = [
        ("x_lo", ctypes.c_uint8),
        ("y", ctypes.c_uint8),
        ("ptr", ctypes.c_uint8),
        ("color", ctypes.c_uint8),
        ("flags", ctypes.c_uint8),
    ]


class _C64SparseEntry(ctypes.Structure):
    _fields_ = [("addr", ctypes.c_uint16), ("val", ctypes.c_uint8)]


def _configure_c64_lib(lib: ctypes.CDLL) -> None:
    lib.c64_packet_init.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint8]
    lib.c64_packet_init.restype = ctypes.c_int
    lib.c64_packet_add_ping.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint8]
    lib.c64_packet_add_ping.restype = ctypes.c_int
    lib.c64_packet_add_sid_frame.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
    lib.c64_packet_add_sid_frame.restype = ctypes.c_int
    lib.c64_packet_add_mem_write.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_void_p
    ]
    lib.c64_packet_add_mem_write.restype = ctypes.c_int
    lib.c64_packet_add_flip.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t,
        ctypes.c_uint8, ctypes.c_uint8, ctypes.c_uint8, ctypes.c_uint8,
    ]
    lib.c64_packet_add_flip.restype = ctypes.c_int
    lib.c64_packet_add_raster_list.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint8, ctypes.POINTER(_C64RasterEntry)
    ]
    lib.c64_packet_add_raster_list.restype = ctypes.c_int
    lib.c64_packet_add_sprite_list.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint8, ctypes.POINTER(_C64SpriteEntry)
    ]
    lib.c64_packet_add_sprite_list.restype = ctypes.c_int
    lib.c64_packet_add_mem_rle.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_void_p
    ]
    lib.c64_packet_add_mem_rle.restype = ctypes.c_int
    lib.c64_packet_add_digi_pcm.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint8, ctypes.c_void_p
    ]
    lib.c64_packet_add_digi_pcm.restype = ctypes.c_int
    lib.c64_packet_add_mem_sparse.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint8, ctypes.POINTER(_C64SparseEntry)
    ]
    lib.c64_packet_add_mem_sparse.restype = ctypes.c_int
    lib.c64_packet_add_mem_nibble.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint16, ctypes.c_uint8, ctypes.c_void_p
    ]
    lib.c64_packet_add_mem_nibble.restype = ctypes.c_int
    lib.c64_packet_add_mem_xor_rle.argtypes = [
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_void_p
    ]
    lib.c64_packet_add_mem_xor_rle.restype = ctypes.c_int
    lib.c64_packet_add_ack_req.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint8]
    lib.c64_packet_add_ack_req.restype = ctypes.c_int
    lib.c64_packet_add_reu_play.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint8]
    lib.c64_packet_add_reu_play.restype = ctypes.c_int


LIB_PATH = os.path.join(os.path.dirname(__file__), "c", "libc64streamer.so")


def _load_c64_lib() -> ctypes.CDLL:
    if not os.path.exists(LIB_PATH):
        raise RuntimeError(
            f"Required library {LIB_PATH} not found. Build it with `make host-lib` "
            "(requires gcc: sudo dnf install gcc)."
        )
    lib = ctypes.CDLL(LIB_PATH)
    _configure_c64_lib(lib)
    return lib


c64_lib = _load_c64_lib()

MAGIC = 0xC6
VERSION = 0x01
HELLO_MAGIC = b"C64U-HELLO"
ACK_MAGIC = 0xA6

CHUNK_MEM_WRITE = 0x01
CHUNK_SID_FRAME = 0x02
CHUNK_RASTER_LIST = 0x03
CHUNK_FLIP = 0x04
CHUNK_PING = 0x05
CHUNK_SPRITE_LIST = 0x06
CHUNK_MEM_RLE = 0x07
CHUNK_DIGI_PCM = 0x08
CHUNK_MEM_SPARSE = 0x09
CHUNK_MEM_NIBBLE = 0x0A
CHUNK_MEM_XOR_RLE = 0x0B
CHUNK_ACK_REQ = 0x0C
CHUNK_REU_PLAY = 0x0D

DIGI_RATE_NTSC = 1022727 // 286   # 3576 Hz (CIA2 Timer A reload $011E)
DIGI_RATE_PAL = 985248 // 286     # 3445 Hz (CIA2 Timer A reload $011E)

MAX_UCI_PACKET_BYTES = 1400

SPR_FLAG_X_MSB = 0x01
SPR_FLAG_MC = 0x02
SPR_FLAG_DBL_X = 0x04
SPR_FLAG_DBL_Y = 0x08
SPR_FLAG_PRIO = 0x10

SPRITE_SHAPE_ADDR = 0x3800
SPRITE_ORB_PTR = SPRITE_SHAPE_ADDR // 64  # Bank 0 ptr $E0
SPRITE_MAX_COUNT = 48
SPRITE_TEST_COLORS = [1, 3, 14, 7, 10, 13, 4, 15]


def build_packet(seq: int, chunks: list[bytes]) -> bytes:
    """Build packed datagram via libc64streamer.so (magic=0xC6, version=0x01, seq, chunk_count)."""
    total = 4 + sum(len(c) for c in chunks)
    buf = ctypes.create_string_buffer(max(total, 4))
    n = c64_lib.c64_packet_init(buf, len(buf), seq & 0xFF)
    if n < 0:
        raise RuntimeError("c64_packet_init failed")
    for chunk in chunks:
        if not chunk:
            raise ValueError("Empty chunk")
        cid = chunk[0]
        if cid == CHUNK_PING and len(chunk) == 2:
            n = c64_lib.c64_packet_add_ping(buf, len(buf), chunk[1])
        elif cid == CHUNK_SID_FRAME and len(chunk) == 26:
            n = c64_lib.c64_packet_add_sid_frame(buf, len(buf), chunk[1:])
        elif cid == CHUNK_MEM_WRITE and len(chunk) >= 5:
            addr, data_len = struct.unpack("<HH", chunk[1:5])
            if len(chunk) != 5 + data_len:
                raise ValueError(f"MEM_WRITE length mismatch: expected {5 + data_len}, got {len(chunk)}")
            n = c64_lib.c64_packet_add_mem_write(buf, len(buf), addr, data_len, chunk[5:] if data_len else None)
        elif cid == CHUNK_FLIP and len(chunk) == 5:
            n = c64_lib.c64_packet_add_flip(buf, len(buf), chunk[1], chunk[2], chunk[3], chunk[4])
        elif cid == CHUNK_RASTER_LIST and len(chunk) >= 2:
            count = chunk[1]
            if len(chunk) != 2 + count * 3:
                raise ValueError(f"RASTER_LIST length mismatch: expected {2 + count * 3}, got {len(chunk)}")
            if count > 0:
                arr = (_C64RasterEntry * count)()
                for i in range(count):
                    arr[i] = _C64RasterEntry(chunk[2 + i * 3], chunk[3 + i * 3], chunk[4 + i * 3])
                n = c64_lib.c64_packet_add_raster_list(buf, len(buf), count, arr)
            else:
                n = c64_lib.c64_packet_add_raster_list(buf, len(buf), 0, None)
        elif cid == CHUNK_SPRITE_LIST and len(chunk) >= 2:
            count = chunk[1]
            if len(chunk) != 2 + count * 5:
                raise ValueError(f"SPRITE_LIST length mismatch: expected {2 + count * 5}, got {len(chunk)}")
            if count > 0:
                arr = (_C64SpriteEntry * count)()
                for i in range(count):
                    b = 2 + i * 5
                    arr[i] = _C64SpriteEntry(chunk[b], chunk[b + 1], chunk[b + 2], chunk[b + 3], chunk[b + 4])
                n = c64_lib.c64_packet_add_sprite_list(buf, len(buf), count, arr)
            else:
                n = c64_lib.c64_packet_add_sprite_list(buf, len(buf), 0, None)
        elif cid == CHUNK_MEM_RLE and len(chunk) >= 5:
            addr, enc_len = struct.unpack("<HH", chunk[1:5])
            if len(chunk) != 5 + enc_len:
                raise ValueError(f"MEM_RLE length mismatch: expected {5 + enc_len}, got {len(chunk)}")
            n = c64_lib.c64_packet_add_mem_rle(buf, len(buf), addr, enc_len, chunk[5:] if enc_len else None)
        elif cid == CHUNK_DIGI_PCM and len(chunk) >= 2:
            count = chunk[1]
            if len(chunk) != 2 + count:
                raise ValueError(f"DIGI_PCM length mismatch: expected {2 + count}, got {len(chunk)}")
            n = c64_lib.c64_packet_add_digi_pcm(buf, len(buf), count, chunk[2:] if count else None)
        elif cid == CHUNK_MEM_SPARSE and len(chunk) >= 2:
            count = chunk[1]
            if len(chunk) != 2 + count * 3:
                raise ValueError(f"MEM_SPARSE length mismatch: expected {2 + count * 3}, got {len(chunk)}")
            if count > 0:
                arr = (_C64SparseEntry * count)()
                for i in range(count):
                    b = 2 + i * 3
                    arr[i] = _C64SparseEntry(chunk[b] | (chunk[b + 1] << 8), chunk[b + 2])
                n = c64_lib.c64_packet_add_mem_sparse(buf, len(buf), count, arr)
            else:
                n = c64_lib.c64_packet_add_mem_sparse(buf, len(buf), 0, None)
        elif cid == CHUNK_MEM_NIBBLE and len(chunk) >= 4:
            addr, pair_count = struct.unpack("<HB", chunk[1:4])
            if len(chunk) != 4 + pair_count:
                raise ValueError(f"MEM_NIBBLE length mismatch: expected {4 + pair_count}, got {len(chunk)}")
            n = c64_lib.c64_packet_add_mem_nibble(buf, len(buf), addr, pair_count, chunk[4:] if pair_count else None)
        elif cid == CHUNK_MEM_XOR_RLE and len(chunk) >= 5:
            addr, enc_len = struct.unpack("<HH", chunk[1:5])
            if len(chunk) != 5 + enc_len:
                raise ValueError(f"MEM_XOR_RLE length mismatch: expected {5 + enc_len}, got {len(chunk)}")
            n = c64_lib.c64_packet_add_mem_xor_rle(buf, len(buf), addr, enc_len, chunk[5:] if enc_len else None)
        elif cid == CHUNK_ACK_REQ and len(chunk) == 2:
            n = c64_lib.c64_packet_add_ack_req(buf, len(buf), chunk[1])
        elif cid == CHUNK_REU_PLAY and len(chunk) == 2:
            n = c64_lib.c64_packet_add_reu_play(buf, len(buf), chunk[1])
        else:
            raise ValueError(f"Unsupported chunk id=0x{cid:02X} len={len(chunk)}")
        if n < 0:
            raise RuntimeError(f"libc64streamer failed adding chunk id=0x{cid:02X}")
    return buf.raw[:n]


def chunk_ping(token: int = 0) -> bytes:
    """Build CHUNK_PING payload (chunk_id=0x05, token)."""
    return struct.pack("<BB", CHUNK_PING, token & 0xFF)


def chunk_sid_frame(regs: bytes) -> bytes:
    """Build CHUNK_SID_FRAME payload (chunk_id=0x02, regs[25])."""
    if len(regs) != 25:
        raise ValueError("SID frame must be exactly 25 bytes ($D400-$D418)")
    return struct.pack("<B", CHUNK_SID_FRAME) + regs


def chunk_mem_write(addr: int, data: bytes) -> bytes:
    """Build CHUNK_MEM_WRITE payload (chunk_id=0x01, addr:u16, len:u16, data)."""
    return struct.pack("<BHH", CHUNK_MEM_WRITE, addr & 0xFFFF, len(data) & 0xFFFF) + data


def rle_encode(data: bytes) -> bytes:
    """PackBits-style RLE matching C64 MEM_RLE (0x07):
    - 0x80 | (count - 2): repeat next byte count times (2..129)
    - 0x00 | (count - 1): literal copy of next count bytes (1..128)
    """
    out = bytearray()
    n = len(data)
    i = 0
    while i < n:
        run = 1
        while i + run < n and data[i + run] == data[i] and run < 129:
            run += 1
        if run >= 3 or (run == 2 and i + 2 == n):
            out.append(0x80 | (run - 2))
            out.append(data[i])
            i += run
            continue
        lit_start = i
        i += 1
        while i < n and (i - lit_start) < 128:
            if i + 2 < n and data[i] == data[i + 1] == data[i + 2]:
                break
            i += 1
        lit_len = i - lit_start
        out.append(lit_len - 1)
        out.extend(data[lit_start:i])
    return bytes(out)


def rle_decode(data: bytes) -> bytes:
    """Decode PackBits-style RLE payload (inverse of rle_encode)."""
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        ctrl = data[i]
        i += 1
        if ctrl & 0x80:
            count = (ctrl & 0x7F) + 2
            if i >= n:
                raise ValueError("Truncated RLE run")
            out.extend(bytes([data[i]]) * count)
            i += 1
        else:
            count = ctrl + 1
            if i + count > n:
                raise ValueError("Truncated RLE literal")
            out.extend(data[i : i + count])
            i += count
    return bytes(out)


def chunk_mem_rle(addr: int, raw_or_encoded: bytes, pre_encoded: bool = False) -> bytes:
    """Build CHUNK_MEM_RLE payload (chunk_id=0x07, addr:u16, enc_len:u16, data)."""
    enc = raw_or_encoded if pre_encoded else rle_encode(raw_or_encoded)
    return struct.pack("<BHH", CHUNK_MEM_RLE, addr & 0xFFFF, len(enc) & 0xFFFF) + enc


def chunk_mem_auto(addr: int, data: bytes) -> bytes:
    """Return MEM_RLE if strictly smaller than raw MEM_WRITE, otherwise MEM_WRITE."""
    enc = rle_encode(data)
    if len(enc) < len(data):
        return chunk_mem_rle(addr, enc, pre_encoded=True)
    return chunk_mem_write(addr, data)


def chunk_digi_pcm(samples_packed: bytes) -> bytes:
    """Build CHUNK_DIGI_PCM payload (chunk_id=0x08, count:u8, packed 4-bit nibble pairs).

    High nibble plays first, low nibble second. Empty bytes stops CIA2 NMI digi playback.
    """
    if len(samples_packed) > 250:
        raise ValueError(f"DIGI_PCM chunk too large (max 250 bytes, got {len(samples_packed)})")
    return struct.pack("<BB", CHUNK_DIGI_PCM, len(samples_packed)) + samples_packed


def chunk_mem_sparse(entries: list[tuple[int, int]]) -> bytes:
    """Build CHUNK_MEM_SPARSE payload (chunk_id=0x09, count:u8, [addr:u16, val:u8]*count)."""
    if len(entries) > 250:
        raise ValueError(f"MEM_SPARSE chunk too large (max 250 entries, got {len(entries)})")
    out = bytearray(struct.pack("<BB", CHUNK_MEM_SPARSE, len(entries)))
    for addr, val in entries:
        out.extend(struct.pack("<HB", addr & 0xFFFF, val & 0xFF))
    return bytes(out)


def chunk_mem_nibble(addr: int, values: bytes) -> bytes:
    """Build CHUNK_MEM_NIBBLE payload (chunk_id=0x0A, addr:u16, pair_count:u8, packed 4-bit pairs).

    Encodes an even number of 4-bit values (0..15) at half the wire size — ideal for
    80x50 quarter-block screen RAM and 40x25 Color RAM!
    """
    if len(values) & 1:
        raise ValueError("MEM_NIBBLE requires an even number of values")
    pair_count = len(values) // 2
    if pair_count > 250:
        raise ValueError(f"MEM_NIBBLE chunk too large (max 250 pairs, got {pair_count})")
    pairs = bytes(((values[i] & 0x0F) << 4) | (values[i + 1] & 0x0F) for i in range(0, len(values), 2))
    return struct.pack("<BHB", CHUNK_MEM_NIBBLE, addr & 0xFFFF, pair_count) + pairs


def chunk_mem_xor_rle(addr: int, delta_or_encoded: bytes, pre_encoded: bool = False) -> bytes:
    """Build CHUNK_MEM_XOR_RLE payload (chunk_id=0x0B, addr:u16, enc_len:u16, data)."""
    enc = delta_or_encoded if pre_encoded else rle_encode(delta_or_encoded)
    return struct.pack("<BHH", CHUNK_MEM_XOR_RLE, addr & 0xFFFF, len(enc) & 0xFFFF) + enc


def chunk_ack_req(token: int) -> bytes:
    """Build CHUNK_ACK_REQ payload (chunk_id=0x0C, token:u8)."""
    return struct.pack("<BB", CHUNK_ACK_REQ, token & 0xFF)


def chunk_reu_play(cmd: int) -> bytes:
    """Build CHUNK_REU_PLAY payload (chunk_id=0x0D, cmd:u8 — 0=stop, 1=play, 2=loop)."""
    return struct.pack("<BB", CHUNK_REU_PLAY, cmd & 0xFF)


def poll_replies(sock: socket.socket, expected_host: str | None = None) -> tuple[tuple[str, int] | None, int | None]:
    """Drain queued UDP replies, returning (hello_peer, latest_ack_token) without dropping either."""
    hello_peer = None
    last_tok = None
    while True:
        try:
            data, addr = sock.recvfrom(512)
        except (BlockingIOError, OSError):
            break
        if expected_host is not None and addr[0] != expected_host:
            continue
        if data.startswith(HELLO_MAGIC):
            hello_peer = addr
        elif len(data) == 2 and data[0] == ACK_MAGIC:
            last_tok = data[1]
    return hello_peer, last_tok


def poll_ack(sock: socket.socket, expected_host: str | None = None) -> int | None:
    """Drain queued UDP packets and return the latest ACK token (0..255), or None."""
    _, tok = poll_replies(sock, expected_host)
    return tok


def pack_u8_to_digi4(pcm_u8: bytes, gain: float = 2.0) -> bytes:
    """Convert unsigned 8-bit PCM samples (centered at 128) into packed 4-bit nibble pairs."""
    n = len(pcm_u8) & ~1
    out = bytearray(n // 2)
    scale = (15.0 / 255.0) * gain
    for i in range(0, n, 2):
        s0 = int(round(7.5 + (pcm_u8[i] - 127.5) * scale))
        s1 = int(round(7.5 + (pcm_u8[i + 1] - 127.5) * scale))
        s0 = 0 if s0 < 0 else (15 if s0 > 15 else s0)
        s1 = 0 if s1 < 0 else (15 if s1 > 15 else s1)
        out[i >> 1] = (s0 << 4) | s1
    return bytes(out)


def chunk_flip(vic_bank: int, d018: int, d016: int = 0x08, d011: int = 0x1B) -> bytes:
    """Build CHUNK_FLIP payload (chunk_id=0x04, bank, d018, d016, d011)."""
    return struct.pack("<BBBBB", CHUNK_FLIP, vic_bank & 0x03, d018 & 0xFF, d016 & 0xFF, d011 & 0xFF)


COPPER_BAR_PALETTES = [
    (6, 14, 3, 1, 3, 14, 6),     # blue -> cyan -> white
    (2, 10, 7, 1, 7, 10, 2),     # red -> light red -> yellow -> white
    (11, 5, 13, 1, 13, 5, 11),   # dark grey -> green -> light green -> white
    (9, 8, 7, 1, 7, 8, 9),       # brown -> orange -> yellow -> white
    (4, 10, 15, 1, 15, 10, 4),   # purple -> light red -> light grey -> white
    (6, 12, 3, 1, 3, 12, 6),     # blue -> grey -> cyan -> white
    (2, 4, 10, 1, 10, 4, 2),     # red -> purple -> pink -> white
    (11, 12, 15, 1, 15, 12, 11), # chrome grey -> white
]
COPPER_MAX_BARS = 8


def build_copper_bars(
    bar_count: int,
    frame: int,
    border_only: bool = False,
    stripes: str = "auto",
) -> list[tuple[int, int, int]]:
    """Build sorted, coalesced RASTER_LIST entries for `bar_count` (1..8) waving copper bars.

    Each bar uses its own distinct C64 color gradient. When bars overlap, later bars
    weave cleanly in front while emitting only color-transition lines (always <= 80 entries).
    With border_only=True, only $D020 is updated (keeping background solid black and halving splits).
    `stripes` controls gradient bands per bar: "auto", "3", "5", or "7" (auto picks 3-stripe
    for 7-8 non-border-only bars so all bars stay at 15 px height without hitting the 80-entry cap).
    """
    import math

    if not 1 <= bar_count <= COPPER_MAX_BARS:
        raise ValueError(f"copper bar count must be between 1 and {COPPER_MAX_BARS}, got {bar_count}")

    # Single classic symmetric bar sweeping the full visible height (lines 54..246)
    if bar_count == 1:
        bar_colors = [6, 14, 3, 1, 3, 14, 6, 0]
        base_line = int(134 + 80 * math.sin(frame * 0.08))
        entries: list[tuple[int, int, int]] = []
        for i, col in enumerate(bar_colors):
            line = base_line + i * 4
            entries.append((line, 0x20, col))
            if not border_only:
                entries.append((line, 0x21, col))
        restore_line = base_line + len(bar_colors) * 4
        entries.append((restore_line, 0x20, 0x00))
        if not border_only:
            entries.append((restore_line, 0x21, 0x00))
        return entries

    # Multiple distinct colored bars weaving full-screen across lines 52..246
    if stripes == "auto":
        if border_only or bar_count <= 4:
            n_stripes = 7
        elif bar_count <= 6:
            n_stripes = 5
        else:
            n_stripes = 3
    else:
        n_stripes = int(stripes)
    step = 4 if n_stripes == 7 else (3 if n_stripes == 5 else 5)  # 3-stripe stays 15 px tall!
    line_color: dict[int, int] = {}
    for b in range(bar_count):
        full_pal = COPPER_BAR_PALETTES[b % len(COPPER_BAR_PALETTES)]
        if n_stripes == 7:
            pal = full_pal
        elif n_stripes == 5:
            pal = (full_pal[0], full_pal[2], full_pal[3], full_pal[2], full_pal[0])
        else:
            pal = (full_pal[0], full_pal[2], full_pal[0])
        phase = frame * (0.065 + b * 0.008) + b * (2.0 * math.pi / bar_count)
        center = int(148 + 84 * math.sin(phase))
        top = center - (len(pal) * step) // 2
        for i, col in enumerate(pal):
            for dy in range(step):
                ln = top + i * step + dy
                if 52 <= ln < 246:
                    line_color[ln] = col

    entries = []
    prev_col = -1
    prev_ln = -1
    for ln in sorted(line_color):
        if prev_ln >= 0 and ln > prev_ln + 1:
            # Close gap between separated bars cleanly back to black
            entries.append((prev_ln + 1, 0x20, 0x00))
            if not border_only:
                entries.append((prev_ln + 1, 0x21, 0x00))
            prev_col = -1
        col = line_color[ln]
        if col != prev_col:
            entries.append((ln, 0x20, col))
            if not border_only:
                entries.append((ln, 0x21, col))
            prev_col = col
        prev_ln = ln
    # Restore black border/bg right below lowest active bar
    restore_line = min(248, prev_ln + 1)
    entries.append((restore_line, 0x20, 0x00))
    if not border_only:
        entries.append((restore_line, 0x21, 0x00))

    # Safety clamp to protocol max (80 entries)
    if len(entries) > 80:
        if border_only:
            entries = entries[:79] + [(min(248, entries[78][0] + 1), 0x20, 0x00)]
        else:
            entries = entries[:78] + [(min(248, entries[77][0] + 1), 0x20, 0x00), (min(248, entries[77][0] + 1), 0x21, 0x00)]
    return entries


def chunk_raster_list(entries: list[tuple[int, int, int]]) -> bytes:
    """Build CHUNK_RASTER_LIST payload (chunk_id=0x03, count:u8, [line, reg, val]*count)."""
    if len(entries) > 80:
        raise ValueError("Too many raster splits")
    out = bytearray(struct.pack("<BB", CHUNK_RASTER_LIST, len(entries) & 0xFF))
    for line, reg, val in entries:
        out.extend(struct.pack("<BBB", line & 0xFF, reg & 0xFF, val & 0xFF))
    return bytes(out)


def chunk_sprite_list(entries: list[tuple[int, int, int, int, int]]) -> bytes:
    """Build CHUNK_SPRITE_LIST payload (chunk_id=0x06, count:u8, [x_lo, y, ptr, color, flags]*count).

    Entries should be sorted by ascending y with at most 8 overlapping per scanline.
    Use x_lo = x & 0xFF and flags |= SPR_FLAG_X_MSB when x >= 256.
    """
    if len(entries) > SPRITE_MAX_COUNT:
        raise ValueError(f"Too many multiplexed sprites (max {SPRITE_MAX_COUNT})")
    out = bytearray(struct.pack("<BB", CHUNK_SPRITE_LIST, len(entries) & 0xFF))
    for x_lo, y, ptr, color, flags in entries:
        out.extend(struct.pack("<BBBBB", x_lo & 0xFF, y & 0xFF, ptr & 0xFF, color & 0xFF, flags & 0xFF))
    return bytes(out)


def build_orb_sprite() -> bytes:
    """Build a crisp 24x21 glowing orb sprite (64 bytes, padded for VIC-II)."""
    rows = [
        "........########........",
        "......############......",
        "....################....",
        "...#####..###########...",
        "..#####....###########..",
        "..####.....###########..",
        ".######...#############.",
        ".######################.",
        "########################",
        "########################",
        "########################",
        "########################",
        "########################",
        ".######################.",
        ".######################.",
        "..####################..",
        "..####################..",
        "...##################...",
        "....################....",
        "......############......",
        "........########........",
    ]
    data = bytearray()
    for row in rows:
        bits = row.replace(".", "0").replace("#", "1")
        data.append(int(bits[0:8], 2))
        data.append(int(bits[8:16], 2))
        data.append(int(bits[16:24], 2))
    data.append(0)  # 64th padding byte
    return bytes(data)


def build_test_sprites(count: int, frame: int) -> list[tuple[int, int, int, int, int]]:
    """Build `count` (1..48) Y-sorted animated sprites below the status UI (y=94..229)."""
    import math

    if not 1 <= count <= SPRITE_MAX_COUNT:
        raise ValueError(f"sprite count must be between 1 and {SPRITE_MAX_COUNT}, got {count}")

    sprites: list[tuple[int, int, int, int, int]] = []
    if count <= 8:
        # Fits in hardware slots 0..7 without multiplexing
        for i in range(count):
            x = int(56 + i * 32 + 12 * math.sin(frame * 0.06 + i * 0.6))
            y = int(152 + 24 * math.sin(frame * 0.08 + i * 0.7))
            color = SPRITE_TEST_COLORS[(i + (frame // 8)) % len(SPRITE_TEST_COLORS)]
            flags = SPR_FLAG_X_MSB if x >= 256 else 0
            sprites.append((x & 0xFF, y, SPRITE_ORB_PTR, color, flags))
        sprites.sort(key=lambda s: s[1])
        return sprites

    # Band 0 (0..7): loaded free in vblank at y=94..98 (clears row 4 status UI)
    band0_base = 94
    band0 = []
    for i in range(8):
        x = int(52 + i * 32 + 12 * math.sin(frame * 0.06 + i * 0.5))
        y = band0_base + int(2 + 2 * math.cos(frame * 0.10 + i * 0.8))
        color = SPRITE_TEST_COLORS[(i + (frame // 8)) % len(SPRITE_TEST_COLORS)]
        flags = SPR_FLAG_X_MSB if x >= 256 else 0
        band0.append((x & 0xFF, y, SPRITE_ORB_PTR, color, flags))
    band0.sort(key=lambda s: s[1])
    sprites.extend(band0)

    # Muxed sprites (8..count-1): spread evenly across y=122..229
    # Wait: gap >= 5 scanlines holds for up to 30 total sprites (22 muxed).
    mux_count = count - 8
    mux_start_y = 122
    mux_max_y = 229  # 229 + 21 = 250 (vblank)
    if mux_count == 1:
        step_y = 0.0
    else:
        step_y = min(14.0, (mux_max_y - mux_start_y) / (mux_count - 1))
    for k in range(mux_count):
        idx = 8 + k
        x = int(172 + 118 * math.sin(frame * 0.055 + idx * 0.55))
        y = min(mux_max_y, mux_start_y + int(round(k * step_y)))
        color = SPRITE_TEST_COLORS[(idx + (frame // 6)) % len(SPRITE_TEST_COLORS)]
        flags = SPR_FLAG_X_MSB if x >= 256 else 0
        sprites.append((x & 0xFF, y, SPRITE_ORB_PTR, color, flags))

    return sprites


def to_c64_screen_codes(text: str) -> bytes:
    """Convert ASCII text string to native C64 screen codes."""
    res = bytearray()
    for ch in text:
        if "A" <= ch <= "Z":
            res.append(ord(ch) - ord("A") + 1)
        elif "a" <= ch <= "z":
            res.append(ord(ch) - ord("a") + 1)
        elif "0" <= ch <= "9":
            res.append(ord(ch) - ord("0") + 48)
        elif ch == " ":
            res.append(32)
        elif ch == ":":
            res.append(58)
        elif ch == "(":
            res.append(40)
        elif ch == ")":
            res.append(41)
        elif ch == "$":
            res.append(36)
        else:
            res.append(ord(ch) & 0x3F)
    return bytes(res)


SID_CLOCK_PAL = 985248.0
SID_CLOCK_NTSC = 1022727.0


def build_sid_registers(freq_hz: float, gate: bool = True, pulse_width: int = 0x0800, ntsc: bool = False) -> bytes:
    """Generate 25 SID register bytes for Voice 1 pulse wave note."""
    regs = bytearray(25)
    clock_hz = SID_CLOCK_NTSC if ntsc else SID_CLOCK_PAL
    sid_freq = int((freq_hz * 16777216.0) / clock_hz) & 0xFFFF
    
    # Voice 1 Freq
    regs[0] = sid_freq & 0xFF
    regs[1] = (sid_freq >> 8) & 0xFF
    
    # Voice 1 Pulse Width
    regs[2] = pulse_width & 0xFF
    regs[3] = (pulse_width >> 8) & 0xFF
    
    # Voice 1 Control (Pulse Wave 0x40 + Gate 0x01)
    regs[4] = 0x41 if gate else 0x40
    
    # Voice 1 Attack/Decay (A=0, D=9) & Sustain/Release (S=14, R=5)
    regs[5] = 0x09
    regs[6] = 0xE5
    
    # Master Volume max (0x0F)
    regs[24] = 0x0F
    
    return bytes(regs)


def run_unit_tests() -> None:
    """Run automated byte-exact unit tests."""
    print("[test] Running serialization unit tests...")
    
    # Test PING
    pkt_ping = build_packet(1, [chunk_ping(0x42)])
    expected_ping = bytes.fromhex("c60101010542")
    assert pkt_ping == expected_ping, f"Expected {expected_ping.hex()}, got {pkt_ping.hex()}"
    
    # Test SID FRAME (PAL default and NTSC clock)
    sid_regs = build_sid_registers(440.0, gate=True)
    pkt_sid = build_packet(2, [chunk_sid_frame(sid_regs)])
    assert len(pkt_sid) == 4 + 1 + 25
    assert pkt_sid[0] == 0xC6 and pkt_sid[1] == 0x01 and pkt_sid[3] == 0x01
    assert pkt_sid[4] == CHUNK_SID_FRAME
    sid_freq_pal = struct.unpack("<H", sid_regs[0:2])[0]
    sid_regs_ntsc = build_sid_registers(440.0, gate=True, ntsc=True)
    sid_freq_ntsc = struct.unpack("<H", sid_regs_ntsc[0:2])[0]
    assert sid_freq_pal == int((440.0 * 16777216.0) / SID_CLOCK_PAL)
    assert sid_freq_ntsc == int((440.0 * 16777216.0) / SID_CLOCK_NTSC)
    assert sid_freq_ntsc < sid_freq_pal, "NTSC SID frequency value must be lower than PAL for same pitch"

    # Test MEM_WRITE
    mem_payload = to_c64_screen_codes("C64 ENGINE DOUBLE BUFFER TEST")
    pkt_mem = build_packet(3, [chunk_mem_write(0x0400, mem_payload)])
    assert pkt_mem[4] == CHUNK_MEM_WRITE
    addr_unpacked = struct.unpack("<H", pkt_mem[5:7])[0]
    len_unpacked = struct.unpack("<H", pkt_mem[7:9])[0]
    assert addr_unpacked == 0x0400
    assert len_unpacked == len(mem_payload)

    # Test FLIP
    pkt_flip = build_packet(4, [chunk_flip(vic_bank=0, d018=0x14)])
    assert pkt_flip[4] == CHUNK_FLIP
    assert pkt_flip[5] == 0 and pkt_flip[6] == 0x14
    
    # Test RASTER_LIST
    pkt_raster = build_packet(5, [chunk_raster_list([(150, 0x20, 0x02), (200, 0x20, 0x00)])])
    assert pkt_raster[4] == CHUNK_RASTER_LIST
    assert pkt_raster[5] == 2
    assert pkt_raster[6] == 150
    assert pkt_raster[7] == 0x20
    assert pkt_raster[8] == 0x02
    assert pkt_raster[9] == 200

    # Test SPRITE_LIST
    pkt_spr = build_packet(6, [chunk_sprite_list([
        (100, 80, 0xE0, 0x07, SPR_FLAG_X_MSB),
        (200, 140, 0xE1, 0x03, SPR_FLAG_DBL_X | SPR_FLAG_DBL_Y),
    ])])
    assert pkt_spr == bytes.fromhex("c601060106026450e00701c88ce1030c"), pkt_spr.hex()
    assert build_packet(7, [chunk_sprite_list([])]) == bytes.fromhex("c60107010600")
    assert len(build_orb_sprite()) == 64
    for count in (1, 8, 16, 24, 30, 48):
        spr_list = build_test_sprites(count, frame=10)
        assert len(spr_list) == count
        assert len(build_packet(8, [chunk_sprite_list(spr_list)])) <= 250
        for i in range(1, len(spr_list)):
            assert spr_list[i][1] >= spr_list[i - 1][1], f"count={count} unsorted at {i}"
        assert spr_list[-1][1] <= 229, f"count={count} extends past vblank"
        if 8 < count <= 30:
            for i in range(8, count):
                assert spr_list[i][1] >= spr_list[i - 8][1] + 24
                if i >= 9:
                    assert spr_list[i][1] - spr_list[i - 1][1] >= 5
    
    # Test MEM_RLE encode/decode round-trip and packet serialization
    samples = [
        b"",
        b"\xAA",
        b"\xAA" * 2,
        b"\xAA" * 129,
        b"\xAA" * 200,
        bytes(range(256)),
        b"\x00" * 50 + b"\x01\x02\x03\x04" + b"\xFF" * 140 + b"\x55\x66",
    ]
    for s in samples:
        assert rle_decode(rle_encode(s)) == s
    pkt_rle = build_packet(9, [chunk_mem_rle(0x6000, b"\xAA" * 5 + b"\x11\x22")])
    assert pkt_rle == bytes.fromhex("c6010901070060050083aa011122"), pkt_rle.hex()
    assert build_packet(10, [chunk_mem_auto(0x6000, b"\x00" * 40)])[4] == CHUNK_MEM_RLE
    assert build_packet(11, [chunk_mem_auto(0x6000, bytes(range(40)))])[4] == CHUNK_MEM_WRITE

    # Test DIGI_PCM packing and serialization
    packed = pack_u8_to_digi4(bytes([0, 255, 128, 128]), gain=1.0)
    assert packed == bytes([0x0F, 0x88]), packed.hex()
    assert build_packet(12, [chunk_digi_pcm(bytes([0x8F, 0x07]))]) == bytes.fromhex("c6010c0108028f07")
    assert build_packet(13, [chunk_digi_pcm(b"")]) == bytes.fromhex("c6010d010800")

    # Test MEM_SPARSE serialization
    pkt_sp = build_packet(14, [chunk_mem_sparse([(0x3005, 0x0A), (0xD810, 0x0D)])])
    assert pkt_sp == bytes.fromhex("c6010e01090205300a10d80d"), pkt_sp.hex()

    # Test MEM_NIBBLE serialization
    pkt_nb = build_packet(15, [chunk_mem_nibble(0x3000, bytes([1, 10, 3, 12, 0, 15]))])
    assert pkt_nb == bytes.fromhex("c6010f010a0030031a3c0f"), pkt_nb.hex()

    # Test MEM_XOR_RLE serialization
    pkt_xr = build_packet(16, [chunk_mem_xor_rle(0x6000, b"\x00" * 5 + b"\xFF")])
    assert pkt_xr == bytes.fromhex("c60110010b00600400830000ff"), pkt_xr.hex()

    # Test ACK_REQ serialization
    assert build_packet(17, [chunk_ack_req(0x42)]) == bytes.fromhex("c60111010c42")

    # Test REU_PLAY serialization
    assert build_packet(18, [chunk_reu_play(2)]) == bytes.fromhex("c60112010d02")

    # Test multi-bar copper bar generator (normal & --border-only)
    for border_only in (False, True):
        for n_bars in (1, 3, 5, 8):
            for fr in (0, 15, 42):
                c_entries = build_copper_bars(n_bars, fr, border_only=border_only)
                assert 2 <= len(c_entries) <= 80, f"bars={n_bars} frame={fr} len={len(c_entries)}"
                prev = 0
                allowed = (0x20,) if border_only else (0x20, 0x21)
                for ln, reg, val in c_entries:
                    assert 50 < ln < 250 and ln >= prev and reg in allowed and 0 <= val <= 15
                    prev = ln

    # Test C64U-HELLO discovery (older firmware with ephemeral local UDP port)
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        rx.bind(("127.0.0.1", 0))
        rx.setblocking(False)
        tx.sendto(HELLO_MAGIC, rx.getsockname())
        peer = poll_hello(rx)
        assert peer is not None and peer[0] == "127.0.0.1", "C64U-HELLO discovery failed"
        assert poll_hello(rx) is None, "HELLO queue was not drained"
    finally:
        rx.close()
        tx.close()

    print("[test] PING, SID FRAME, MEM_WRITE & FLIP packet serialization verified!")
    print("[test] C64U-HELLO discovery verified!")
    print("[test] All unit tests passed successfully!")


def poll_hello(sock: socket.socket, expected_host: str | None = None):
    """Return (ip, port) of a C64 that announced itself with C64U-HELLO, else None.

    On firmware before 3.16, OPEN_UDP ($03 $08) binds an ephemeral local port that
    the C64 cannot report. The PRG sends C64U-HELLO to the host so the host can
    learn and switch to that port while still sending from source port 6400.
    """
    peer = None
    while True:
        try:
            data, addr = sock.recvfrom(512)
        except (BlockingIOError, OSError):
            break
        if data.startswith(HELLO_MAGIC):
            if expected_host is None or addr[0] == expected_host:
                peer = addr
    return peer


def main() -> None:
    parser = argparse.ArgumentParser(description="C64 Ultimate II+ UDP Demo Streamer")
    parser.add_argument("--host", default="192.168.1.64", help="C64 Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port on C64")
    parser.add_argument("--source-port", type=int, default=6400,
                        help="Local UDP source port (Ultimate II+ UCI filters by source port)")
    parser.add_argument("--ping", action="store_true", help="Send PING datagrams")
    parser.add_argument("--stream-audio", action="store_true", help="Stream real-time SID audio frames")
    parser.add_argument("--stream-text", action="store_true", help="Stream double-buffered text frames")
    parser.add_argument("--stream-copper", action="store_true", help="Stream animated RASTER_LIST copper bars")
    parser.add_argument("--copper-bars", type=int, default=1,
                        help="Number of distinct colored copper bars for --stream-copper (1..8, default 1)")
    parser.add_argument("--border-only", action="store_true",
                        help="Update only $D020 border for --stream-copper (keeps background black, halves splits)")
    parser.add_argument("--copper-stripes", choices=["auto", "3", "5", "7"], default="auto",
                        help="Gradient stripes per copper bar (default: auto)")
    parser.add_argument("--stream-sprites", action="store_true", help="Stream standalone multiplexed SPRITE_LIST test")
    parser.add_argument("--sprite-count", type=int, default=16,
                        help="Number of sprites for --stream-sprites (1..48, default 16)")
    parser.add_argument("--token", type=int, default=0x05, help="PING token value for border color")
    parser.add_argument("--ntsc", action="store_true",
                        help="Use NTSC timing (60 fps, 1,022,727 Hz SID clock); default is PAL (50 fps)")
    parser.add_argument("--wait-hello", action="store_true",
                        help="Wait up to 10s for C64U-HELLO (firmware < 3.16 ephemeral local port)")
    parser.add_argument("--dry-run", action="store_true", help="Print packet hex instead of sending")
    parser.add_argument("--test", action="store_true", help="Run automated serialization tests")
    args = parser.parse_args()

    if args.test:
        run_unit_tests()
        return

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("0.0.0.0", args.source_port))
    except OSError as exc:
        print(f"[streamer] WARNING: could not bind local source port {args.source_port}: {exc}", file=sys.stderr)
        print("[streamer] Ultimate II+ UCI socket filters datagrams by source port; packets may be dropped.",
              file=sys.stderr)

    expected_host = args.host if all(c.isdigit() or c == "." for c in args.host) else None
    target = (args.host, args.port)
    port_changed = False
    sock.setblocking(False)

    print(f"[streamer] sending from {sock.getsockname()[0]}:{sock.getsockname()[1]} "
          f"to {target[0]}:{target[1]}", file=sys.stderr)

    hello_seen = False

    def learn_hello() -> bool:
        nonlocal target, port_changed, hello_seen
        peer = poll_hello(sock, expected_host)
        if peer is not None:
            hello_seen = True
            if peer[1] != target[1]:
                print(f"[streamer] C64U-HELLO from {peer[0]}:{peer[1]}: switching destination "
                      f"{target[0]}:{target[1]} -> {target[0]}:{peer[1]}", file=sys.stderr)
                target = (target[0], peer[1])
                port_changed = True
        return peer is not None

    def sleep_polling(seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            learn_hello()
            time.sleep(min(0.02, remaining))

    frame_hz = 60 if args.ntsc else 50
    frame_dt = 1.0 / frame_hz
    region = "NTSC" if args.ntsc else "PAL"

    if args.stream_sprites:
        if not 1 <= args.sprite_count <= SPRITE_MAX_COUNT:
            print(f"[streamer] ERROR: --sprite-count must be between 1 and {SPRITE_MAX_COUNT} (got {args.sprite_count})",
                  file=sys.stderr)
            sys.exit(2)
        if args.ntsc and args.sprite_count > 24:
            print(f"[streamer] NOTE: {args.sprite_count} sprites may exceed NTSC vblank budget (recommended <= 24).",
                  file=sys.stderr)
        if args.sprite_count > 30:
            print(f"[streamer] NOTE: {args.sprite_count} sprites packs muxed rows < 5 lines apart; "
                  "lower sprites may clip on real hardware.", file=sys.stderr)

        print(f"[streamer] Streaming {args.sprite_count} sprites to {target[0]}:{target[1]} ({frame_hz} fps {region})...")
        seq = 0
        # Upload 64-byte orb shape to Bank 0 sprite RAM ($3800, ptr $E0)
        shape_pkt = build_packet(seq, [chunk_mem_write(SPRITE_SHAPE_ADDR, build_orb_sprite())])
        if args.dry_run:
            print(f"[dry-run] upload sprite shape addr=${SPRITE_SHAPE_ADDR:04X} ptr=${SPRITE_ORB_PTR:02X} len={len(shape_pkt)}")
        else:
            sock.sendto(shape_pkt, target)
            sleep_polling(0.03)
        seq = (seq + 1) & 0xFF

        try:
            for frame in range(frame_hz * 10):  # ~10 seconds
                learn_hello()
                sprites = build_test_sprites(args.sprite_count, frame)
                pkt = build_packet(seq, [chunk_sprite_list(sprites)])
                if args.dry_run:
                    if frame < 5:
                        ys = [s[1] for s in sprites]
                        print(f"[dry-run] frame={frame} count={len(sprites)} len={len(pkt)} y_range={ys[0]}..{ys[-1]}")
                else:
                    sock.sendto(pkt, target)
                seq = (seq + 1) & 0xFF
                sleep_polling(frame_dt)
        except KeyboardInterrupt:
            print("[streamer] Sprite streaming stopped.")
        finally:
            if not args.dry_run:
                cleanup = build_packet(seq, [chunk_sprite_list([]), chunk_ping(0x05)])
                sock.sendto(cleanup, target)
                time.sleep(0.03)
                sock.sendto(cleanup, target)
        return

    if args.stream_copper:
        if not 1 <= args.copper_bars <= COPPER_MAX_BARS:
            print(f"[streamer] ERROR: --copper-bars must be between 1 and {COPPER_MAX_BARS} (got {args.copper_bars})",
                  file=sys.stderr)
            sys.exit(2)
        print(f"[streamer] Streaming {args.copper_bars} RASTER_LIST copper bar(s) to "
              f"{target[0]}:{target[1]} ({frame_hz} fps {region})...")
        seq = 0
        try:
            for frame in range(frame_hz * 10):  # ~10 seconds
                learn_hello()
                entries = build_copper_bars(
                    args.copper_bars, frame,
                    border_only=args.border_only,
                    stripes=args.copper_stripes,
                )
                pkt = build_packet(seq, [chunk_raster_list(entries)])
                if args.dry_run:
                    if frame < 5:
                        print(f"[dry-run] frame={frame} bars={args.copper_bars} splits={len(entries)} len={len(pkt)}")
                else:
                    sock.sendto(pkt, target)
                seq = (seq + 1) & 0xFF
                sleep_polling(frame_dt)
        except KeyboardInterrupt:
            print("[streamer] Copper bar streaming stopped.")
        finally:
            if not args.dry_run:
                sock.sendto(build_packet(seq, [chunk_raster_list([]), chunk_ping(0x05)]), target)
        return

    if args.stream_text:
        print(f"[streamer] Streaming double-buffered text frames to {target[0]}:{target[1]}...")
        seq = 0

        # Color RAM payload: 40 bytes of WHITE (1)
        color_payload = bytes([1] * 40)
        color_chunk = chunk_mem_write(0xD800, color_payload)

        messages = [
            (0x0400, 0, 0x14, "FRAME A: ETHERNET UDP STREAM ACTIVE"),
            (0x0400, 0, 0x14, "FRAME B: C64 REMOTE DEMO ENGINE ONLINE"),
        ]

        for idx in range(40):
            learn_hello()
            addr, bank, d018, msg_text = messages[idx % 2]
            screen_codes = to_c64_screen_codes(f"{msg_text} #{idx:02d}")
            screen_chunk = chunk_mem_write(addr, screen_codes)
            flip_chunk = chunk_flip(bank, d018)

            pkt = build_packet(seq, [color_chunk, screen_chunk, flip_chunk, chunk_ping((idx % 15) + 1)])
            if args.dry_run:
                print(f"[dry-run] frame={idx} msg='{msg_text}' len={len(pkt)} hex={pkt[:16].hex()}...")
            else:
                sock.sendto(pkt, target)
                print(f"Sent Frame {idx:02d}: '{msg_text}' to {target[0]}:{target[1]}")

            seq = (seq + 1) & 0xFF
            sleep_polling(0.3)
        return

    if args.stream_audio:
        print(f"[streamer] Streaming SID audio frames to {target[0]}:{target[1]} ({frame_hz} fps {region} sync)...")
        notes = [261.63, 329.63, 392.00, 523.25]  # C-4, E-4, G-4, C-5 arpeggio
        seq = 0
        note_idx = 0
        try:
            for frame in range(frame_hz * 12):  # ~12 seconds, covers older firmware's HELLO delay
                learn_hello()
                if frame % 12 == 0:
                    note_idx = (note_idx + 1) % len(notes)

                freq = notes[note_idx]
                gate = (frame % 12) < 9
                sid_bytes = build_sid_registers(freq, gate=gate, ntsc=args.ntsc)

                pkt = build_packet(seq, [chunk_sid_frame(sid_bytes), chunk_ping(frame & 0x0F)])
                if args.dry_run:
                    print(f"[dry-run] frame={frame} freq={freq:.2f}Hz len={len(pkt)} hex={pkt[:10].hex()}...")
                else:
                    sock.sendto(pkt, target)

                seq = (seq + 1) & 0xFF
                sleep_polling(frame_dt)
        except KeyboardInterrupt:
            print("[streamer] Audio streaming stopped.")
        return

    def send_ping_burst(count: int, start_seq: int) -> int:
        seq = start_seq
        for _ in range(count):
            learn_hello()
            token = (args.token + seq) & 0x0F
            pkt = build_packet(seq, [chunk_ping(token)])
            if args.dry_run:
                print(f"[dry-run] seq={seq} len={len(pkt)} hex={pkt.hex()}")
            else:
                sock.sendto(pkt, target)
                print(f"Sent PING seq={seq} token={token} to {target[0]}:{target[1]}")
            seq = (seq + 1) & 0xFF
            sleep_polling(0.1)
        return seq

    seq = send_ping_burst(5, 0)
    if not port_changed and args.wait_hello and not args.dry_run:
        # Firmware < 3.16 uses an ephemeral local port; wait for C64U-HELLO.
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not port_changed:
            sock.sendto(build_packet(seq, [chunk_ping(args.token & 0x0F)]), target)
            seq = (seq + 1) & 0xFF
            sleep_polling(0.25)
    if port_changed and not args.dry_run:
        send_ping_burst(5, seq)
    elif not hello_seen and not args.dry_run and args.wait_hello:
        print("[streamer] No C64U-HELLO seen; if ping failed on firmware < 3.16 check Ultimate II+ settings.", file=sys.stderr)


if __name__ == "__main__":
    main()
