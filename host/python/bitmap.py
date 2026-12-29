#!/usr/bin/env python3
"""Full-screen bitmap streamer & converter for the C64 Ultimate II+ Remote Demo Engine.

Supports both VIC-II bitmap modes across double-buffered Bank 1 and Bank 2:
  - Hires (320x200, 2 colors/cell, 9000 B/frame): 100% tear-free Bank 1 <-> Bank 2 flip
  - Koala multicolor (160x200, 4 colors/cell, 10001 B/frame): bitmap + screen + Color RAM + bg

Uses 1400-byte UDP datagrams with PackBits-style MEM_RLE (0x07) / MEM_WRITE (0x01)
auto-selection and burst-drain polling on the C64.
"""

# ruff: noqa: E402

import argparse
import math
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from host.python.decoder import apply_packets_to_ram
from host.python.palette import (
    C64BitmapFrame,
    C64_PALETTE,
    convert_image_to_c64,
    load_koala,
)
from host.python.streamer import (
    MAX_UCI_PACKET_BYTES,
    build_packet,
    chunk_flip,
    chunk_mem_rle,
    chunk_mem_write,
    chunk_ping,
    chunk_raster_list,
    chunk_sprite_list,
    rle_encode,
)
from host.python.transport import UdpClient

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
    """Build complete <= MAX_UCI_PACKET_BYTES UDP packet burst for one hires or Koala bitmap frame."""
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
    for pkt in pkts:
        assert len(pkt) <= MAX_UCI_PACKET_BYTES, f"packet exceeded {MAX_UCI_PACKET_BYTES}B: {len(pkt)}"
    return apply_packets_to_ram(pkts)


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

    client = UdpClient(args.host, args.port, args.source_port)
    sock = client.sock
    target = client.target
    seq = 0

    def send_burst(pkts: list[bytes], repeat_last: int = 1) -> None:
        for idx, pkt in enumerate(pkts):
            client.poll_replies()
            if not args.dry_run:
                times = repeat_last if idx == len(pkts) - 1 else 1
                delay = args.pkt_delay if args.pkt_delay >= 0 else max(0.010, len(pkt) * 0.00008)
                for r in range(times):
                    client.send(pkt)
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
                client.send(cleanup)
                if i < 2:
                    time.sleep(0.08)
        client.close()
        print("[bitmap] Restored status screen.")


if __name__ == "__main__":
    main()
