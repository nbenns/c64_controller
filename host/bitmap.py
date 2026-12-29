#!/usr/bin/env python3
"""Full-screen bitmap streamer & converter for the C64 Ultimate II+ Remote Demo Engine.

Supports both VIC-II bitmap modes across double-buffered Bank 1 and Bank 2:
  - Hires (320x200, 2 colors/cell, 9000 B/frame): 100% tear-free Bank 1 <-> Bank 2 flip
  - Koala multicolor (160x200, 4 colors/cell, 10001 B/frame): bitmap + screen + Color RAM + bg

Uses 508-byte UDP datagrams with PackBits-style MEM_RLE (0x07) / MEM_WRITE (0x01)
auto-selection and burst-drain polling on the C64.

Examples:
  python3 host/bitmap.py --host 10.0.0.34 --ntsc --demo palette
  python3 host/bitmap.py --host 10.0.0.34 --ntsc --demo checker
  python3 host/bitmap.py --host 10.0.0.34 --ntsc --demo plasma --duration 15
  python3 host/bitmap.py --host 10.0.0.34 --ntsc --file picture.kla
  python3 host/bitmap.py --host 10.0.0.34 --ntsc --file photo.png --mode koala
  python3 host/bitmap.py --host 10.0.0.34 --ntsc --file logo.png --mode hires
  python3 host/bitmap.py --test
"""

# ruff: noqa: E402

import argparse
import math
import os
import socket
import sys
import time
from dataclasses import dataclass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from host.streamer import (
    MAX_UCI_PACKET_BYTES,
    build_packet,
    chunk_flip,
    chunk_mem_rle,
    chunk_mem_write,
    chunk_ping,
    chunk_raster_list,
    chunk_sprite_list,
    poll_hello,
    rle_decode,
    rle_encode,
)

# VIC-II double-buffered bitmap layout (matches docs/MEMORY_MAP.md)
#   Bank 1 ($4000-$7FFF): screen $4000, bitmap $6000-$7F3F
#   Bank 2 ($8000-$BFFF): screen $8000, bitmap $A000-$BF3F
BITMAP_BANKS = [
    (1, 0x4000, 0x6000),
    (2, 0x8000, 0xA000),
]
COLOR_RAM_ADDR = 0xD800
BG0_REG_ADDR = 0xD021
BITMAP_D018 = 0x08          # screen +$0000, bitmap +$2000
HIRES_D016 = 0x08           # 40-col, hires
KOALA_D016 = 0x18           # 40-col, multicolor
BITMAP_D011 = 0x3B          # BMM=1, DEN=1, RSEL=1, RST8=0
IDLE_D018, IDLE_D016, IDLE_D011 = 0x14, 0x08, 0x1B

# Authentic Pepto C64 16-color RGB palette
C64_PALETTE = [
    (0x00, 0x00, 0x00),  # 0  black
    (0xFF, 0xFF, 0xFF),  # 1  white
    (0x81, 0x33, 0x38),  # 2  red
    (0x75, 0xCE, 0xC8),  # 3  cyan
    (0x8E, 0x3C, 0x97),  # 4  purple
    (0x56, 0xAC, 0x4D),  # 5  green
    (0x2E, 0x2C, 0x9B),  # 6  blue
    (0xED, 0xF1, 0x71),  # 7  yellow
    (0x8E, 0x50, 0x29),  # 8  orange
    (0x55, 0x38, 0x00),  # 9  brown
    (0xC4, 0x6C, 0x71),  # 10 light red
    (0x4A, 0x4A, 0x4A),  # 11 dark grey
    (0x7B, 0x7B, 0x7B),  # 12 grey
    (0xA9, 0xFF, 0x9F),  # 13 light green
    (0x70, 0x6D, 0xEB),  # 14 light blue
    (0xB2, 0xB2, 0xB2),  # 15 light grey
]


@dataclass
class C64BitmapFrame:
    mode: str               # "hires" or "koala"
    bitmap: bytes           # 8000 bytes
    screen: bytes           # 1000 bytes
    color_ram: bytes | None # 1000 bytes for koala, None for hires
    bg_color: int = 0       # $D021 for koala


def _color_dist2(a: tuple[int, int, int], b: tuple[int, int, int]) -> int:
    dr = a[0] - b[0]
    dg = a[1] - b[1]
    db = a[2] - b[2]
    # Perceptual luminance weighting
    return 3 * dr * dr + 4 * dg * dg + 2 * db * db


def _nearest_c64(rgb: tuple[int, int, int], allowed: list[int]) -> int:
    best_idx = allowed[0]
    best_d = _color_dist2(rgb, C64_PALETTE[best_idx])
    for idx in allowed[1:]:
        d = _color_dist2(rgb, C64_PALETTE[idx])
        if d < best_d:
            best_d = d
            best_idx = idx
    return best_idx


def load_koala(path: str) -> C64BitmapFrame:
    """Load a native Koala Painter (.kla / .koa) file (10003 B with load addr or 10001 B raw)."""
    with open(path, "rb") as f:
        raw = f.read()
    if len(raw) == 10003:
        raw = raw[2:]
    if len(raw) != 10001:
        raise ValueError(f"Expected 10003 or 10001 byte Koala file, got {len(raw)} bytes: {path}")
    return C64BitmapFrame(
        mode="koala",
        bitmap=raw[0:8000],
        screen=raw[8000:9000],
        color_ram=raw[9000:10000],
        bg_color=raw[10000] & 0x0F,
    )


def convert_image_to_c64(path_or_img, mode: str = "koala", dither: bool = True) -> C64BitmapFrame:
    """Convert a PNG/JPG/BMP/GIF (or PIL Image) to a C64 hires or Koala multicolor frame."""
    try:
        from PIL import Image
    except ImportError as exc:
        raise RuntimeError(
            "Pillow is required to convert PNG/JPG/BMP images (install with: pip install pillow)."
        ) from exc

    if isinstance(path_or_img, str):
        img = Image.open(path_or_img).convert("RGB")
    else:
        img = path_or_img.convert("RGB")

    all_colors = list(range(16))

    if mode == "hires":
        resized = img.resize((320, 200), Image.Resampling.LANCZOS)
        if dither:
            # Build 16-color palette image for clean global dithering
            pal_img = Image.new("P", (1, 1))
            flat = [c for rgb in C64_PALETTE for c in rgb] + [0] * (768 - 48)
            pal_img.putpalette(flat)
            quant = resized.quantize(palette=pal_img, dither=Image.Dither.FLOYDSTEINBERG)
            idx_px = quant.load()
            pixels = [[idx_px[x, y] for x in range(320)] for y in range(200)]
        else:
            rgb_px = resized.load()
            pixels = [[_nearest_c64(rgb_px[x, y], all_colors) for x in range(320)] for y in range(200)]

        bitmap = bytearray(8000)
        screen = bytearray(1000)
        for cy in range(25):
            for cx in range(40):
                counts: dict[int, int] = {}
                for py in range(8):
                    row = pixels[cy * 8 + py]
                    for px in range(8):
                        c = row[cx * 8 + px]
                        counts[c] = counts.get(c, 0) + 1
                ranked = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
                bg = ranked[0][0]
                fg = ranked[1][0] if len(ranked) > 1 else bg
                cell_idx = cy * 40 + cx
                screen[cell_idx] = ((fg & 0x0F) << 4) | (bg & 0x0F)
                for py in range(8):
                    byte = 0
                    row = pixels[cy * 8 + py]
                    for px in range(8):
                        c = row[cx * 8 + px]
                        if c == fg or (c != bg and _color_dist2(C64_PALETTE[c], C64_PALETTE[fg]) < _color_dist2(C64_PALETTE[c], C64_PALETTE[bg])):
                            byte |= 0x80 >> px
                    bitmap[cell_idx * 8 + py] = byte
        return C64BitmapFrame(mode="hires", bitmap=bytes(bitmap), screen=bytes(screen), color_ram=None)

    # Koala multicolor (160x200 double-wide pixels)
    resized = img.resize((160, 200), Image.Resampling.LANCZOS)
    if dither:
        pal_img = Image.new("P", (1, 1))
        flat = [c for rgb in C64_PALETTE for c in rgb] + [0] * (768 - 48)
        pal_img.putpalette(flat)
        quant = resized.quantize(palette=pal_img, dither=Image.Dither.FLOYDSTEINBERG)
        idx_px = quant.load()
        pixels = [[idx_px[x, y] for x in range(160)] for y in range(200)]
    else:
        rgb_px = resized.load()
        pixels = [[_nearest_c64(rgb_px[x, y], all_colors) for x in range(160)] for y in range(200)]

    # Pick most frequent global color as shared background ($D021)
    global_counts = [0] * 16
    for row in pixels:
        for c in row:
            global_counts[c] += 1
    bg = max(range(16), key=lambda c: global_counts[c])

    bitmap = bytearray(8000)
    screen = bytearray(1000)
    color_ram = bytearray(1000)
    for cy in range(25):
        for cx in range(40):
            counts: dict[int, int] = {}
            for py in range(8):
                row = pixels[cy * 8 + py]
                for px in range(4):
                    c = row[cx * 4 + px]
                    if c != bg:
                        counts[c] = counts.get(c, 0) + 1
            ranked = [c for c, _ in sorted(counts.items(), key=lambda kv: kv[1], reverse=True)]
            c1 = ranked[0] if len(ranked) > 0 else bg
            c2 = ranked[1] if len(ranked) > 1 else c1
            c3 = ranked[2] if len(ranked) > 2 else c2
            cell_colors = [bg, c1, c2, c3]
            cell_idx = cy * 40 + cx
            screen[cell_idx] = ((c1 & 0x0F) << 4) | (c2 & 0x0F)
            color_ram[cell_idx] = c3 & 0x0F
            for py in range(8):
                byte = 0
                row = pixels[cy * 8 + py]
                for px in range(4):
                    c = row[cx * 4 + px]
                    if c in cell_colors:
                        slot = cell_colors.index(c)
                    else:
                        rgb = C64_PALETTE[c]
                        slot = min(range(4), key=lambda s: _color_dist2(rgb, C64_PALETTE[cell_colors[s]]))
                    byte |= slot << (6 - px * 2)
                bitmap[cell_idx * 8 + py] = byte

    return C64BitmapFrame(
        mode="koala",
        bitmap=bytes(bitmap),
        screen=bytes(screen),
        color_ram=bytes(color_ram),
        bg_color=bg,
    )


def build_palette_demo() -> C64BitmapFrame:
    """Crisp Koala 16-color test card (compresses extremely well with MEM_RLE)."""
    bitmap = bytearray(8000)
    screen = bytearray(1000)
    color_ram = bytearray(1000)
    for cy in range(25):
        for cx in range(40):
            cell_idx = cy * 40 + cx
            col_a = (cx // 5) & 0x0F
            col_b = (col_a + 8) & 0x0F
            band = cy // 5
            col_c = (col_a + band) & 0x0F
            screen[cell_idx] = (col_a << 4) | col_b
            color_ram[cell_idx] = col_c
            for py in range(8):
                if band == 0:
                    pat = 0x55  # solid c1
                elif band == 1:
                    pat = 0xAA  # solid c2
                elif band == 2:
                    pat = 0xFF  # solid c3
                elif band == 3:
                    pat = 0x5A if (py & 1) else 0xA5  # dithered c1/c2
                else:
                    pat = 0xFE if (py & 2) else 0xBF  # stripes with bg
                bitmap[cell_idx * 8 + py] = pat
    return C64BitmapFrame(mode="koala", bitmap=bytes(bitmap), screen=bytes(screen), color_ram=bytes(color_ram), bg_color=0)


def build_checker_demo(frame: int) -> C64BitmapFrame:
    """Animated hires (320x200) double-buffered geometric wave (Bank 1 <-> Bank 2)."""
    bitmap = bytearray(8000)
    screen = bytearray(1000)
    palette_fg = [1, 3, 14, 13, 7, 10, 15, 3]
    shift_x = (frame * 2) & 0xFF
    phase_y = frame * 0.14
    for cy in range(25):
        fg = palette_fg[(cy // 3 + frame // 6) % len(palette_fg)]
        bg = 6 if (cy // 3) % 2 == 0 else 0
        attr = (fg << 4) | bg
        for cx in range(40):
            cell_idx = cy * 40 + cx
            screen[cell_idx] = attr
            wx = int(12 * math.sin(phase_y + cx * 0.28))
            for py in range(8):
                y = cy * 8 + py
                stripe = ((y + wx) // 16) & 1
                row_pat = 0xF0 if (((cx * 8 + shift_x) // 8 + stripe) & 1) else 0x0F
                bitmap[cell_idx * 8 + py] = row_pat
    return C64BitmapFrame(mode="hires", bitmap=bytes(bitmap), screen=bytes(screen), color_ram=None)


def build_plasma_demo(frame: int) -> C64BitmapFrame:
    """Animated Koala multicolor plasma stream (compact RLE-friendly color bands)."""
    bitmap = bytearray(8000)
    screen = bytearray(1000)
    color_ram = bytearray(1000)
    ramp = [0, 6, 14, 3, 13, 1, 7, 10, 2, 4, 6]
    t = frame * 0.12
    for cy in range(25):
        sy = math.sin(cy * 0.22 + t)
        for cx in range(40):
            v = sy + math.sin(cx * 0.17 - t * 1.1) + math.sin((cx + cy) * 0.11 + t * 0.7)
            idx = int((v + 3.0) * (len(ramp) - 1) / 6.0)
            c1 = ramp[max(0, min(len(ramp) - 1, idx))]
            c2 = ramp[max(0, min(len(ramp) - 1, idx + 1))]
            c3 = ramp[max(0, min(len(ramp) - 1, idx - 1))]
            cell_idx = cy * 40 + cx
            screen[cell_idx] = (c1 << 4) | c2
            color_ram[cell_idx] = c3
            base = cell_idx * 8
            bitmap[base + 0] = 0x55
            bitmap[base + 1] = 0x5A
            bitmap[base + 2] = 0xAA
            bitmap[base + 3] = 0xAF
            bitmap[base + 4] = 0xFF
            bitmap[base + 5] = 0xAF
            bitmap[base + 6] = 0xAA
            bitmap[base + 7] = 0x5A
    return C64BitmapFrame(mode="koala", bitmap=bytes(bitmap), screen=bytes(screen), color_ram=bytes(color_ram), bg_color=0)


def _chunk_region_packets(addr: int, data: bytes, seq: int, max_pkt: int = MAX_UCI_PACKET_BYTES) -> tuple[list[bytes], int]:
    """Pack a memory region into <= max_pkt UDP datagrams, picking MEM_RLE when smaller."""
    # Budget inside one packet: 4 (header) + 5 (MEM_WRITE/MEM_RLE header) = 9 bytes overhead
    max_payload = max_pkt - 9
    pkts: list[bytes] = []
    pos = 0
    n = len(data)
    while pos < n:
        # Try growing a slice while its RLE-encoded size still fits, capped at max_payload raw
        slice_end = min(n, pos + max_payload)
        raw = data[pos:slice_end]
        enc = rle_encode(raw)
        if len(enc) < len(raw):
            # Greedy extend when RLE compresses well (up to 4 KB per packet!)
            probe_end = slice_end
            while probe_end < n and (probe_end - pos) < 4096:
                next_end = min(n, probe_end + 128)
                next_enc = rle_encode(data[pos:next_end])
                if len(next_enc) <= max_payload:
                    probe_end = next_end
                    enc = next_enc
                else:
                    break
            chunk = chunk_mem_rle(addr + pos, enc, pre_encoded=True)
            pos = probe_end
        else:
            chunk = chunk_mem_write(addr + pos, raw)
            pos = slice_end
        pkts.append(build_packet(seq, [chunk]))
        seq = (seq + 1) & 0xFF
    return pkts, seq


def build_bitmap_packets(
    bmp: C64BitmapFrame,
    bank_idx: int,
    start_seq: int = 0,
    clear_overlays: bool = False,
) -> tuple[list[bytes], int]:
    """Build complete <= 508 B UDP packet burst for one hires or Koala bitmap frame."""
    vic_bank, scr_addr, bmp_addr = BITMAP_BANKS[bank_idx & 1]
    pkts: list[bytes] = []
    seq = start_seq

    bmp_pkts, seq = _chunk_region_packets(bmp_addr, bmp.bitmap, seq)
    pkts.extend(bmp_pkts)
    scr_pkts, seq = _chunk_region_packets(scr_addr, bmp.screen, seq)
    pkts.extend(scr_pkts)
    if bmp.mode == "koala" and bmp.color_ram is not None:
        col_pkts, seq = _chunk_region_packets(COLOR_RAM_ADDR, bmp.color_ram, seq)
        pkts.extend(col_pkts)

    d016 = KOALA_D016 if bmp.mode == "koala" else HIRES_D016
    final_chunks = []
    if clear_overlays:
        final_chunks.append(chunk_raster_list([]))
        final_chunks.append(chunk_sprite_list([]))
    if bmp.mode == "koala":
        final_chunks.append(chunk_mem_write(BG0_REG_ADDR, bytes([bmp.bg_color & 0x0F])))
    final_chunks.append(chunk_flip(vic_bank, BITMAP_D018, d016=d016, d011=BITMAP_D011))
    pkts.append(build_packet(seq, final_chunks))
    seq = (seq + 1) & 0xFF
    return pkts, seq


def build_cleanup_packet(seq: int) -> bytes:
    """Restore default idle status screen ($0400, white Color RAM, $D018=$14, $D016=$08, $D011=$1B, green border)."""
    return build_packet(seq, [
        chunk_raster_list([]),
        chunk_sprite_list([]),
        chunk_mem_rle(COLOR_RAM_ADDR, b"\x01" * 1000),
        chunk_mem_write(BG0_REG_ADDR, bytes([0x00])),
        chunk_flip(0, IDLE_D018, d016=IDLE_D016, d011=IDLE_D011),
        chunk_ping(0x05),
    ])


def _decode_packets_to_ram(pkts: list[bytes]) -> bytearray:
    """Helper for self-tests: verify every MEM_WRITE / MEM_RLE chunk decodes cleanly."""
    import struct
    ram = bytearray(0x10000)
    for pkt in pkts:
        assert len(pkt) <= MAX_UCI_PACKET_BYTES, f"packet exceeded {MAX_UCI_PACKET_BYTES}B: {len(pkt)}"
        assert pkt[0] == 0xC6 and pkt[1] == 0x01
        pos = 4
        for _ in range(pkt[3]):
            cid = pkt[pos]
            pos += 1
            if cid == 0x01:
                addr, length = struct.unpack("<HH", pkt[pos : pos + 4])
                pos += 4
                ram[addr : addr + length] = pkt[pos : pos + length]
                pos += length
            elif cid == 0x07:
                addr, enc_len = struct.unpack("<HH", pkt[pos : pos + 4])
                pos += 4
                dec = rle_decode(pkt[pos : pos + enc_len])
                ram[addr : addr + len(dec)] = dec
                pos += enc_len
            elif cid == 0x04:
                pos += 4
            elif cid == 0x03:
                count = pkt[pos]
                pos += 1 + count * 3
            elif cid == 0x06:
                count = pkt[pos]
                pos += 1 + count * 5
            elif cid == 0x05:
                pos += 1
            else:
                raise AssertionError(f"unexpected chunk 0x{cid:02X}")
    return ram


def run_self_tests() -> None:
    print("[bitmap-test] Verifying full-screen Koala & Hires RLE packetization...")
    pal = build_palette_demo()
    pkts, _ = build_bitmap_packets(pal, bank_idx=0, clear_overlays=True)
    ram = _decode_packets_to_ram(pkts)
    assert bytes(ram[0x6000 : 0x6000 + 8000]) == pal.bitmap
    assert bytes(ram[0x4000 : 0x4000 + 1000]) == pal.screen
    assert bytes(ram[0xD800 : 0xD800 + 1000]) == pal.color_ram
    assert ram[0xD021] == pal.bg_color
    total_pal_bytes = sum(len(p) for p in pkts)
    assert total_pal_bytes < 5000, f"palette RLE should compress >=2x, got {total_pal_bytes} B"

    chk = build_checker_demo(0)
    pkts_chk, _ = build_bitmap_packets(chk, bank_idx=1)
    ram_chk = _decode_packets_to_ram(pkts_chk)
    assert bytes(ram_chk[0xA000 : 0xA000 + 8000]) == chk.bitmap
    assert bytes(ram_chk[0x8000 : 0x8000 + 1000]) == chk.screen

    pls = build_plasma_demo(5)
    pkts_pls, _ = build_bitmap_packets(pls, bank_idx=0)
    ram_pls = _decode_packets_to_ram(pkts_pls)
    assert bytes(ram_pls[0x6000 : 0x6000 + 8000]) == pls.bitmap
    assert bytes(ram_pls[0x4000 : 0x4000 + 1000]) == pls.screen
    assert bytes(ram_pls[0xD800 : 0xD800 + 1000]) == pls.color_ram

    # Round-trip .kla loader
    import tempfile
    raw_kla = b"\x00\x60" + pal.bitmap + pal.screen + pal.color_ram + bytes([pal.bg_color])
    with tempfile.NamedTemporaryFile(suffix=".kla") as tmp:
        tmp.write(raw_kla)
        tmp.flush()
        loaded = load_koala(tmp.name)
        assert loaded == pal

    # Optional Pillow conversion smoke test
    try:
        from PIL import Image
        img = Image.new("RGB", (64, 48), (0, 128, 255))
        for x in range(32, 64):
            for y in range(48):
                img.putpixel((x, y), (255, 220, 0))
        koala_img = convert_image_to_c64(img, mode="koala", dither=False)
        hires_img = convert_image_to_c64(img, mode="hires", dither=False)
        assert len(koala_img.bitmap) == 8000 and len(koala_img.screen) == 1000 and len(koala_img.color_ram) == 1000
        assert len(hires_img.bitmap) == 8000 and len(hires_img.screen) == 1000 and hires_img.color_ram is None
        print("[bitmap-test] Pillow Koala & Hires conversion: PASSED")
    except ImportError:
        print("[bitmap-test] Pillow not installed; skipping image conversion test")

    # Verify cleanup packet restores white Color RAM and fits cleanly under UCI limit
    cleanup = build_cleanup_packet(0)
    assert len(cleanup) <= MAX_UCI_PACKET_BYTES
    ram_clean = _decode_packets_to_ram([cleanup])
    assert bytes(ram_clean[0xD800 : 0xD800 + 1000]) == b"\x01" * 1000

    print(
        f"[bitmap-test] Packet counts: palette={len(pkts)} ({total_pal_bytes}B), "
        f"checker={len(pkts_chk)} ({sum(len(p) for p in pkts_chk)}B), "
        f"plasma={len(pkts_pls)} ({sum(len(p) for p in pkts_pls)}B), "
        f"cleanup={len(cleanup)}B"
    )
    print("[bitmap-test] All full-screen bitmap self-tests PASSED!")


def main() -> None:
    parser = argparse.ArgumentParser(description="C64 Ultimate II+ Full-Screen Bitmap Streamer")
    parser.add_argument("--host", default="192.168.1.64", help="C64 Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port on C64")
    parser.add_argument("--source-port", type=int, default=6400,
                        help="Local UDP source port (Ultimate II+ UCI filters by source port)")
    parser.add_argument("--ntsc", action="store_true", help="NTSC timing note (60 Hz)")
    parser.add_argument("--demo", choices=["palette", "checker", "plasma"],
                        help="Stream built-in procedural full-screen graphics")
    parser.add_argument("--file", help="Path to a Koala (.kla/.koa) or PNG/JPG/BMP image")
    parser.add_argument("--mode", choices=["koala", "hires"], default="koala",
                        help="Output mode when converting PNG/JPG/BMP images (default: koala)")
    parser.add_argument("--no-dither", action="store_true", help="Disable Floyd-Steinberg dithering")
    parser.add_argument("--duration", type=float, default=12.0,
                        help="Display/animation duration in seconds (0 = until Ctrl+C)")
    parser.add_argument("--pkt-delay", type=float, default=-1.0,
                        help="Inter-packet delay in seconds (default: auto-paced to 6502/UCI drain rate)")
    parser.add_argument("--dry-run", action="store_true", help="Print packet stats instead of sending")
    parser.add_argument("--test", action="store_true", help="Run automated bitmap self-tests")
    args = parser.parse_args()

    if args.test:
        run_self_tests()
        return

    if not args.demo and not args.file:
        args.demo = "palette"

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("0.0.0.0", args.source_port))
    except OSError as exc:
        print(f"[bitmap] WARNING: could not bind source port {args.source_port}: {exc}", file=sys.stderr)
    sock.setblocking(False)
    expected_host = args.host if all(c.isdigit() or c == "." for c in args.host) else None
    target = (args.host, args.port)
    seq = 0

    def send_burst(pkts: list[bytes], repeat_last: int = 1) -> None:
        nonlocal target
        for idx, pkt in enumerate(pkts):
            peer = poll_hello(sock, expected_host)
            if peer is not None and peer[1] != target[1]:
                target = (target[0], peer[1])
            if not args.dry_run:
                times = repeat_last if idx == len(pkts) - 1 else 1
                delay = args.pkt_delay if args.pkt_delay >= 0 else max(0.010, len(pkt) * 0.00008)
                for r in range(times):
                    sock.sendto(pkt, target)
                    if r + 1 < times:
                        time.sleep(0.040)
                if delay > 0:
                    time.sleep(delay)

    try:
        if args.file:
            ext = os.path.splitext(args.file)[1].lower()
            if ext in (".kla", ".koa"):
                bmp = load_koala(args.file)
            else:
                bmp = convert_image_to_c64(args.file, mode=args.mode, dither=not args.no_dither)
            pkts, seq = build_bitmap_packets(bmp, bank_idx=0, start_seq=seq, clear_overlays=True)
            total_b = sum(len(p) for p in pkts)
            print(f"[bitmap] Sending {args.file} ({bmp.mode}) -> {target[0]}:{target[1]} "
                  f"({len(pkts)} pkts, {total_b} B)...")
            send_burst(pkts, repeat_last=2)
            print(f"[bitmap] Sent! Displaying for {args.duration:.0f}s..." if args.duration > 0
                  else "[bitmap] Sent! Press Ctrl+C to return to status screen.")
            if args.duration > 0 and not args.dry_run:
                time.sleep(args.duration)
            elif args.duration == 0 and not args.dry_run:
                while True:
                    time.sleep(0.25)
        elif args.demo == "palette":
            bmp = build_palette_demo()
            pkts, seq = build_bitmap_packets(bmp, bank_idx=0, start_seq=seq, clear_overlays=True)
            total_b = sum(len(p) for p in pkts)
            print(f"[bitmap] Sending Koala palette test card -> {target[0]}:{target[1]} "
                  f"({len(pkts)} pkts, {total_b} B)...")
            send_burst(pkts, repeat_last=2)
            print(f"[bitmap] Sent! Displaying for {args.duration:.0f}s..." if args.duration > 0
                  else "[bitmap] Sent! Press Ctrl+C to return to status screen.")
            if args.duration > 0 and not args.dry_run:
                time.sleep(args.duration)
            elif args.duration == 0 and not args.dry_run:
                while True:
                    time.sleep(0.25)
        else:
            kind = args.demo
            print(f"[bitmap] Streaming animated {kind} -> {target[0]}:{target[1]} "
                  f"({'forever' if args.duration <= 0 else f'{args.duration:.0f}s'})...")
            start = time.monotonic()
            frame = 0
            while args.duration <= 0 or (time.monotonic() - start) < args.duration:
                bmp = build_checker_demo(frame) if kind == "checker" else build_plasma_demo(frame)
                pkts, seq = build_bitmap_packets(
                    bmp,
                    bank_idx=frame & 1,
                    start_seq=seq,
                    clear_overlays=(frame == 0),
                )
                if args.dry_run:
                    print(f"[dry-run] frame={frame} mode={bmp.mode} bank={BITMAP_BANKS[frame & 1][0]} "
                          f"pkts={len(pkts)} bytes={sum(len(p) for p in pkts)}")
                    if frame >= 4:
                        break
                else:
                    send_burst(pkts)
                frame += 1
    except KeyboardInterrupt:
        print("\n[bitmap] Stopped by user.")
    finally:
        if not args.dry_run:
            # Let any queued frame/FLIP packets finish draining before restoring text mode
            time.sleep(0.10)
            for i in range(3):
                cleanup = build_cleanup_packet((seq + i) & 0xFF)
                sock.sendto(cleanup, target)
                if i < 2:
                    time.sleep(0.08)
        sock.close()
        print("[bitmap] Restored status screen.")


if __name__ == "__main__":
    main()
