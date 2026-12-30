"""C64 Ultimate II+ binary UDP protocol bindings (required libc64streamer.so)."""

import ctypes
import os
import struct

SID_CLOCK_PAL = 985248.0
SID_CLOCK_NTSC = 1022727.0

class _C64PacketWriter(ctypes.Structure):
    _fields_ = [
        ("buf", ctypes.c_void_p),
        ("max_len", ctypes.c_size_t),
        ("len", ctypes.c_size_t),
    ]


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
    lib.c64_rle_encode.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t]
    lib.c64_rle_encode.restype = ctypes.c_int
    lib.c64_pack_u8_to_digi4.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_float, ctypes.c_void_p, ctypes.c_size_t]
    lib.c64_pack_u8_to_digi4.restype = ctypes.c_int
    wp = ctypes.POINTER(_C64PacketWriter)
    lib.c64_writer_init.argtypes = [wp, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint8]
    lib.c64_writer_init.restype = ctypes.c_int
    lib.c64_writer_add_ping.argtypes = [wp, ctypes.c_uint8]
    lib.c64_writer_add_ping.restype = ctypes.c_int
    lib.c64_writer_add_sid_frame.argtypes = [wp, ctypes.c_void_p]
    lib.c64_writer_add_sid_frame.restype = ctypes.c_int
    lib.c64_writer_add_mem_write.argtypes = [wp, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_void_p]
    lib.c64_writer_add_mem_write.restype = ctypes.c_int
    lib.c64_writer_add_flip.argtypes = [wp, ctypes.c_uint8, ctypes.c_uint8, ctypes.c_uint8, ctypes.c_uint8]
    lib.c64_writer_add_flip.restype = ctypes.c_int
    lib.c64_writer_add_raster_list.argtypes = [wp, ctypes.c_uint8, ctypes.POINTER(_C64RasterEntry)]
    lib.c64_writer_add_raster_list.restype = ctypes.c_int
    lib.c64_writer_add_sprite_list.argtypes = [wp, ctypes.c_uint8, ctypes.POINTER(_C64SpriteEntry)]
    lib.c64_writer_add_sprite_list.restype = ctypes.c_int
    lib.c64_writer_add_mem_rle.argtypes = [wp, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_void_p]
    lib.c64_writer_add_mem_rle.restype = ctypes.c_int
    lib.c64_writer_add_digi_pcm.argtypes = [wp, ctypes.c_uint8, ctypes.c_void_p]
    lib.c64_writer_add_digi_pcm.restype = ctypes.c_int
    lib.c64_writer_add_mem_sparse.argtypes = [wp, ctypes.c_uint8, ctypes.POINTER(_C64SparseEntry)]
    lib.c64_writer_add_mem_sparse.restype = ctypes.c_int
    lib.c64_writer_add_mem_nibble.argtypes = [wp, ctypes.c_uint16, ctypes.c_uint8, ctypes.c_void_p]
    lib.c64_writer_add_mem_nibble.restype = ctypes.c_int
    lib.c64_writer_add_mem_xor_rle.argtypes = [wp, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_void_p]
    lib.c64_writer_add_mem_xor_rle.restype = ctypes.c_int
    lib.c64_writer_add_ack_req.argtypes = [wp, ctypes.c_uint8]
    lib.c64_writer_add_ack_req.restype = ctypes.c_int
    lib.c64_writer_add_reu_play.argtypes = [wp, ctypes.c_uint8]
    lib.c64_writer_add_reu_play.restype = ctypes.c_int
    lib.c64_writer_add_input_sub.argtypes = [wp, ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint8]
    lib.c64_writer_add_input_sub.restype = ctypes.c_int
    lib.c64_writer_add_exit.argtypes = [wp, ctypes.c_uint8]
    lib.c64_writer_add_exit.restype = ctypes.c_int


LIB_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "c", "libc64streamer.so")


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
INPUT_MAGIC = 0xB6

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
CHUNK_INPUT_SUB = 0x0E
CHUNK_EXIT = 0x0F

# Active-high joystick bits (inverted from CIA1 $DC00/$DC01)
JOY_UP = 0x01
JOY_DOWN = 0x02
JOY_LEFT = 0x04
JOY_RIGHT = 0x08
JOY_FIRE = 0x10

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
    """Build packed datagram via O(1) libc64streamer.so c64_packet_writer_t."""
    total = 4 + sum(len(c) for c in chunks)
    buf = ctypes.create_string_buffer(max(total, 4))
    w = _C64PacketWriter()
    wr = ctypes.byref(w)
    n = c64_lib.c64_writer_init(wr, buf, len(buf), seq & 0xFF)
    if n < 0:
        raise RuntimeError("c64_writer_init failed")
    for chunk in chunks:
        if not chunk:
            raise ValueError("Empty chunk")
        cid = chunk[0]
        if cid == CHUNK_PING and len(chunk) == 2:
            n = c64_lib.c64_writer_add_ping(wr, chunk[1])
        elif cid == CHUNK_SID_FRAME and len(chunk) == 26:
            n = c64_lib.c64_writer_add_sid_frame(wr, chunk[1:])
        elif cid == CHUNK_MEM_WRITE and len(chunk) >= 5:
            addr, data_len = struct.unpack("<HH", chunk[1:5])
            if len(chunk) != 5 + data_len:
                raise ValueError(f"MEM_WRITE length mismatch: expected {5 + data_len}, got {len(chunk)}")
            n = c64_lib.c64_writer_add_mem_write(wr, addr, data_len, chunk[5:] if data_len else None)
        elif cid == CHUNK_FLIP and len(chunk) == 5:
            n = c64_lib.c64_writer_add_flip(wr, chunk[1], chunk[2], chunk[3], chunk[4])
        elif cid == CHUNK_RASTER_LIST and len(chunk) >= 2:
            count = chunk[1]
            if len(chunk) != 2 + count * 3:
                raise ValueError(f"RASTER_LIST length mismatch: expected {2 + count * 3}, got {len(chunk)}")
            if count > 0:
                arr = (_C64RasterEntry * count)()
                for i in range(count):
                    arr[i] = _C64RasterEntry(chunk[2 + i * 3], chunk[3 + i * 3], chunk[4 + i * 3])
                n = c64_lib.c64_writer_add_raster_list(wr, count, arr)
            else:
                n = c64_lib.c64_writer_add_raster_list(wr, 0, None)
        elif cid == CHUNK_SPRITE_LIST and len(chunk) >= 2:
            count = chunk[1]
            if len(chunk) != 2 + count * 5:
                raise ValueError(f"SPRITE_LIST length mismatch: expected {2 + count * 5}, got {len(chunk)}")
            if count > 0:
                arr = (_C64SpriteEntry * count)()
                for i in range(count):
                    b = 2 + i * 5
                    arr[i] = _C64SpriteEntry(chunk[b], chunk[b + 1], chunk[b + 2], chunk[b + 3], chunk[b + 4])
                n = c64_lib.c64_writer_add_sprite_list(wr, count, arr)
            else:
                n = c64_lib.c64_writer_add_sprite_list(wr, 0, None)
        elif cid == CHUNK_MEM_RLE and len(chunk) >= 5:
            addr, enc_len = struct.unpack("<HH", chunk[1:5])
            if len(chunk) != 5 + enc_len:
                raise ValueError(f"MEM_RLE length mismatch: expected {5 + enc_len}, got {len(chunk)}")
            n = c64_lib.c64_writer_add_mem_rle(wr, addr, enc_len, chunk[5:] if enc_len else None)
        elif cid == CHUNK_DIGI_PCM and len(chunk) >= 2:
            count = chunk[1]
            if len(chunk) != 2 + count:
                raise ValueError(f"DIGI_PCM length mismatch: expected {2 + count}, got {len(chunk)}")
            n = c64_lib.c64_writer_add_digi_pcm(wr, count, chunk[2:] if count else None)
        elif cid == CHUNK_MEM_SPARSE and len(chunk) >= 2:
            count = chunk[1]
            if len(chunk) != 2 + count * 3:
                raise ValueError(f"MEM_SPARSE length mismatch: expected {2 + count * 3}, got {len(chunk)}")
            if count > 0:
                arr = (_C64SparseEntry * count)()
                for i in range(count):
                    b = 2 + i * 3
                    arr[i] = _C64SparseEntry(chunk[b] | (chunk[b + 1] << 8), chunk[b + 2])
                n = c64_lib.c64_writer_add_mem_sparse(wr, count, arr)
            else:
                n = c64_lib.c64_writer_add_mem_sparse(wr, 0, None)
        elif cid == CHUNK_MEM_NIBBLE and len(chunk) >= 4:
            addr, pair_count = struct.unpack("<HB", chunk[1:4])
            if len(chunk) != 4 + pair_count:
                raise ValueError(f"MEM_NIBBLE length mismatch: expected {4 + pair_count}, got {len(chunk)}")
            n = c64_lib.c64_writer_add_mem_nibble(wr, addr, pair_count, chunk[4:] if pair_count else None)
        elif cid == CHUNK_MEM_XOR_RLE and len(chunk) >= 5:
            addr, enc_len = struct.unpack("<HH", chunk[1:5])
            if len(chunk) != 5 + enc_len:
                raise ValueError(f"MEM_XOR_RLE length mismatch: expected {5 + enc_len}, got {len(chunk)}")
            n = c64_lib.c64_writer_add_mem_xor_rle(wr, addr, enc_len, chunk[5:] if enc_len else None)
        elif cid == CHUNK_ACK_REQ and len(chunk) == 2:
            n = c64_lib.c64_writer_add_ack_req(wr, chunk[1])
        elif cid == CHUNK_REU_PLAY and len(chunk) == 2:
            n = c64_lib.c64_writer_add_reu_play(wr, chunk[1])
        elif cid == CHUNK_INPUT_SUB and len(chunk) == 8:
            port = chunk[5] | (chunk[6] << 8)
            n = c64_lib.c64_writer_add_input_sub(wr, chunk[1:5], port, chunk[7])
        elif cid == CHUNK_EXIT and len(chunk) == 2:
            n = c64_lib.c64_writer_add_exit(wr, chunk[1])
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
    """PackBits-style RLE via libc64streamer.so matching C64 MEM_RLE (0x07) / MEM_XOR_RLE (0x0B)."""
    if not data:
        return b""
    max_out = len(data) + (len(data) // 128) + 4
    dst = ctypes.create_string_buffer(max_out)
    n = c64_lib.c64_rle_encode(data, len(data), dst, max_out)
    if n < 0:
        raise RuntimeError("c64_rle_encode failed")
    return dst.raw[:n]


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



def pack_u8_to_digi4(pcm_u8: bytes, gain: float = 2.0) -> bytes:
    """Convert unsigned 8-bit PCM samples into packed 4-bit nibble pairs via libc64streamer.so."""
    pairs = len(pcm_u8) // 2
    if pairs == 0:
        return b""
    dst = ctypes.create_string_buffer(pairs)
    n = c64_lib.c64_pack_u8_to_digi4(pcm_u8, len(pcm_u8), ctypes.c_float(gain), dst, pairs)
    if n < 0:
        raise RuntimeError("c64_pack_u8_to_digi4 failed")
    return dst.raw[:n]


def chunk_input_sub(host_ip: str = "0.0.0.0", port: int = 6400, interval: int = 1) -> bytes:
    """Build CHUNK_INPUT_SUB payload (chunk_id=0x0E, ip[4], port:u16 LE, interval:u8).

    `interval = 0` disables upstream INPUT_STATE (0xB6) streaming and closes the C64 TX socket.
    """
    parts = [int(p) for p in host_ip.split(".")]
    if len(parts) != 4 or any(not (0 <= p <= 255) for p in parts):
        raise ValueError(f"Invalid IPv4 address: {host_ip!r}")
    return struct.pack("<BBBBBH B", CHUNK_INPUT_SUB, *parts, port & 0xFFFF, interval & 0xFF)


def chunk_exit(mode: int = 0) -> bytes:
    """Build CHUNK_EXIT payload (chunk_id=0x0F, mode:u8; 0 = close sockets & warm-reset to READY.)."""
    return struct.pack("<BB", CHUNK_EXIT, mode & 0xFF)


def chunk_flip(vic_bank: int, d018: int, d016: int = 0x08, d011: int = 0x1B) -> bytes:
    """Build CHUNK_FLIP payload (chunk_id=0x04, bank, d018, d016, d011)."""
    return struct.pack("<BBBBB", CHUNK_FLIP, vic_bank & 0x03, d018 & 0xFF, d016 & 0xFF, d011 & 0xFF)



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


