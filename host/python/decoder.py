"""Shared wire-protocol chunk decoder for tests and simulators (chunks 0x01–0x0D)."""

import struct

from host.python.streamer import (
    CHUNK_ACK_REQ,
    CHUNK_DIGI_PCM,
    CHUNK_EXIT,
    CHUNK_FLIP,
    CHUNK_INPUT_SUB,
    CHUNK_MEM_NIBBLE,
    CHUNK_MEM_RLE,
    CHUNK_MEM_SPARSE,
    CHUNK_MEM_WRITE,
    CHUNK_MEM_XOR_RLE,
    CHUNK_PING,
    CHUNK_RASTER_LIST,
    CHUNK_REU_PLAY,
    CHUNK_SID_FRAME,
    CHUNK_SPRITE_LIST,
    MAGIC,
    VERSION,
    rle_decode,
)


def apply_chunk_to_ram(chunk: bytes, ram: bytearray) -> None:
    """Apply a single memory-writing chunk (0x01/0x07/0x09/0x0A/0x0B) to `ram`."""
    cid = chunk[0]
    if cid == CHUNK_MEM_WRITE:
        addr, length = struct.unpack("<HH", chunk[1:5])
        ram[addr : addr + length] = chunk[5 : 5 + length]
    elif cid == CHUNK_MEM_RLE:
        addr, enc_len = struct.unpack("<HH", chunk[1:5])
        dec = rle_decode(chunk[5 : 5 + enc_len])
        ram[addr : addr + len(dec)] = dec
    elif cid == CHUNK_MEM_SPARSE:
        count = chunk[1]
        for i in range(count):
            b = 2 + i * 3
            ram[chunk[b] | (chunk[b + 1] << 8)] = chunk[b + 2]
    elif cid == CHUNK_MEM_NIBBLE:
        addr, pair_count = struct.unpack("<HB", chunk[1:4])
        for i in range(pair_count):
            val = chunk[4 + i]
            ram[addr + i * 2] = (val >> 4) & 0x0F
            ram[addr + i * 2 + 1] = val & 0x0F
    elif cid == CHUNK_MEM_XOR_RLE:
        addr, enc_len = struct.unpack("<HH", chunk[1:5])
        dec = rle_decode(chunk[5 : 5 + enc_len])
        for i, b in enumerate(dec):
            ram[addr + i] ^= b


def decode_packet_chunks(pkt: bytes) -> tuple[int, list[bytes]]:
    """Parse a wire datagram into (seq, [chunk_bytes, ...]). Raises ValueError on bad framing."""
    if len(pkt) < 4 or pkt[0] != MAGIC or pkt[1] != VERSION:
        raise ValueError("Invalid packet header")
    seq, count = pkt[2], pkt[3]
    pos = 4
    chunks: list[bytes] = []
    for _ in range(count):
        if pos >= len(pkt):
            raise ValueError("Truncated chunk stream")
        cid = pkt[pos]
        if cid in (CHUNK_MEM_WRITE, CHUNK_MEM_RLE, CHUNK_MEM_XOR_RLE):
            if pos + 5 > len(pkt):
                raise ValueError(f"Truncated chunk 0x{cid:02X}")
            _, length = struct.unpack("<HH", pkt[pos + 1 : pos + 5])
            size = 5 + length
        elif cid == CHUNK_SID_FRAME:
            size = 26
        elif cid == CHUNK_RASTER_LIST:
            size = 2 + pkt[pos + 1] * 3
        elif cid == CHUNK_FLIP:
            size = 5
        elif cid in (CHUNK_PING, CHUNK_ACK_REQ, CHUNK_REU_PLAY, CHUNK_EXIT):
            size = 2
        elif cid == CHUNK_SPRITE_LIST:
            size = 2 + pkt[pos + 1] * 5
        elif cid == CHUNK_DIGI_PCM:
            size = 2 + pkt[pos + 1]
        elif cid == CHUNK_MEM_SPARSE:
            size = 2 + pkt[pos + 1] * 3
        elif cid == CHUNK_MEM_NIBBLE:
            size = 4 + pkt[pos + 3]
        elif cid == CHUNK_INPUT_SUB:
            size = 8
        else:
            raise ValueError(f"Unknown chunk 0x{cid:02X}")
        if pos + size > len(pkt):
            raise ValueError(f"Truncated payload for chunk 0x{cid:02X}")
        chunks.append(pkt[pos : pos + size])
        pos += size
    return seq, chunks


def apply_packets_to_ram(pkts: list[bytes], ram: bytearray | None = None) -> bytearray:
    """Apply all memory-writing chunks across `pkts` into a 64 KB bytearray."""
    buf = ram if ram is not None else bytearray(0x10000)
    for pkt in pkts:
        _, chunks = decode_packet_chunks(pkt)
        for chunk in chunks:
            apply_chunk_to_ram(chunk, buf)
    return buf
