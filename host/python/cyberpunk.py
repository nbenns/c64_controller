#!/usr/bin/env python3
"""NEO-TOKYO 2084 — Cyberpunk neon skyline, flying spinners & dark-synthwave SID demo.

Renders a cell-aligned 320x200 hires megacity skyline with a sliced yellow/orange/pink
cyber-sun, brutalist skyscrapers (`NET`, `TYR`, `CYB`, `NEO`, `84`), rain streaks,
skybridge monorail, and reflective cyan/purple/magenta highway grid, then animates:
  - 6 cruising flying spinner/hovercar hardware sprites (shape at $7F80, ptr=$FE)
  - Sweeping neon border copper wave (`RASTER_LIST`)
  - 3-voice dark-synthwave SID track (octave bass, minor-9th PWM arp, noise drums, LPF)

Usage:
    python3 -m host.python.cyberpunk --host 10.0.0.34 --ntsc
    python3 -m host.python.cyberpunk --host 10.0.0.34 --ntsc --duration 0 --hold
    python3 -m host.python.cyberpunk --test
"""

import argparse
import math
import os
import random
import sys
import time

# Allow direct script execution (`python3 host/python/cyberpunk.py`).
if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from PIL import Image, ImageDraw

from host.python.bitmap import build_bitmap_packets
from host.python.client import C64Session
from host.python.palette import C64BitmapFrame
from host.python.protocol import (
    MAX_UCI_PACKET_BYTES,
    SID_CLOCK_NTSC,
    SID_CLOCK_PAL,
    chunk_mem_write,
    chunk_raster_list,
    chunk_sid_frame,
    chunk_sprite_list,
)

# Unused tail of VIC Bank 1 after bitmap ($6000-$7F3F).
CAR_SPR_ADDR = 0x7F80
CAR_SPR_PTR = (CAR_SPR_ADDR - 0x4000) // 64

FONT_3X5: dict[str, list[str]] = {
    "A": ["010", "101", "111", "101", "101"], "B": ["110", "101", "110", "101", "110"],
    "C": ["011", "100", "100", "100", "011"], "D": ["110", "101", "110", "101", "110"],
    "E": ["111", "100", "110", "100", "111"], "F": ["111", "100", "110", "100", "100"],
    "G": ["011", "100", "101", "101", "011"], "H": ["101", "101", "111", "101", "101"],
    "I": ["111", "010", "010", "010", "111"], "K": ["101", "101", "110", "101", "101"],
    "L": ["100", "100", "100", "100", "111"], "M": ["101", "111", "111", "101", "101"],
    "N": ["101", "111", "111", "111", "101"], "O": ["010", "101", "101", "101", "010"],
    "P": ["110", "101", "110", "100", "100"], "R": ["110", "101", "110", "101", "101"],
    "S": ["011", "100", "010", "001", "110"], "T": ["111", "010", "010", "010", "010"],
    "U": ["101", "101", "101", "101", "111"], "V": ["101", "101", "101", "101", "010"],
    "W": ["101", "101", "111", "111", "101"], "X": ["101", "101", "010", "101", "101"],
    "Y": ["101", "101", "010", "010", "010"], "Z": ["111", "001", "010", "100", "111"],
    "0": ["111", "101", "101", "101", "111"], "1": ["010", "110", "010", "010", "111"],
    "2": ["111", "001", "111", "100", "111"], "3": ["111", "001", "111", "001", "111"],
    "4": ["101", "101", "111", "001", "001"], "5": ["111", "100", "111", "001", "111"],
    "6": ["111", "100", "111", "101", "111"], "7": ["111", "001", "010", "010", "010"],
    "8": ["111", "101", "111", "101", "111"], "9": ["111", "101", "111", "001", "111"],
    "-": ["000", "000", "111", "000", "000"], ".": ["000", "000", "000", "000", "010"],
    ":": ["000", "010", "000", "010", "000"], " ": ["000", "000", "000", "000", "000"],
}

SPINNER_LANES: list[tuple[int, float, int, int]] = [
    (74, 1.4, 2, 10),
    (90, -1.9, 3, 140),
    (112, 2.5, 7, 210),
    (132, -2.8, 10, 65),
    (150, 3.2, 1, 290),
    (168, -3.6, 14, 180),
]


def build_spinner_sprite() -> bytes:
    """Build a sleek 16x5 futuristic spinner/hovercar sprite shape (64 bytes)."""
    art = (
        "...########.....",
        ".############...",
        "################",
        "..##.######.##..",
        "......####......",
    )
    out = bytearray(64)
    for r, row in enumerate(art):
        for c, ch in enumerate(row):
            if ch == "#":
                out[r * 3 + (c // 8)] |= 0x80 >> (c % 8)
    return bytes(out)


def build_city_frame(seed: int = 2084) -> C64BitmapFrame:
    """Render the NEO-TOKYO 2084 320x200 hires bitmap and cell-aligned color table."""
    rng = random.Random(seed)
    w, h = 320, 200
    img = Image.new("1", (w, h), 0)
    draw = ImageDraw.Draw(img)
    attrs = [[0x40 for _ in range(40)] for _ in range(25)]

    def set_cells(x0: int, y0: int, x1: int, y1: int, fg: int) -> None:
        for r in range(max(0, y0 // 8), min(25, y1 // 8 + 1)):
            for c in range(max(0, x0 // 8), min(40, x1 // 8 + 1)):
                attrs[r][c] = (fg & 0x0F) << 4

    def set_row_cells(r: int, c0: int, c1: int, fg: int) -> None:
        for c in range(max(0, c0), min(40, c1 + 1)):
            attrs[r][c] = (fg & 0x0F) << 4

    def draw_text(s: str, x0: int, y0: int, val: int = 1) -> None:
        cx = x0
        for ch in s.upper():
            for ry, row in enumerate(FONT_3X5.get(ch, FONT_3X5[" "])):
                for rx, bit in enumerate(row):
                    if bit == "1":
                        draw.point((cx + rx, y0 + ry), fill=val)
            cx += 4

    # Rain streaks & sliced synthwave cyber-sun
    for _ in range(95):
        rx = rng.randint(0, w - 1)
        ry = rng.randint(8, 120)
        draw.line((rx, ry, rx - 1, ry + rng.randint(2, 5)), fill=1)
    set_cells(0, 0, 319, 120, 0x06)

    scx, scy, sr = 160, 86, 44
    draw.ellipse((scx - sr, scy - sr, scx + sr, scy + sr), fill=1)
    for sy, sh in ((64, 1), (72, 2), (80, 2), (88, 3), (96, 4), (104, 4), (112, 5), (120, 5)):
        draw.rectangle((scx - sr - 2, sy, scx + sr + 2, sy + sh), fill=0)
    set_cells(scx - sr, 42, scx + sr, 71, 0x07)
    set_cells(scx - sr, 72, scx + sr, 103, 0x08)
    set_cells(scx - sr, 104, scx + sr, 132, 0x0A)

    draw_text("NEO-TOKYO 2084", 8, 4, 1)
    set_row_cells(0, 0, 12, 0x03)
    draw_text("NETLINK ACTIVE", 254, 4, 1)
    set_row_cells(0, 31, 39, 0x0A)

    horizon_y = 144
    towers = (
        (0, 31, 68, 0x04, False, "NET"),
        (32, 55, 96, 0x0E, True, None),
        (56, 87, 46, 0x0A, True, "TYR"),
        (88, 111, 106, 0x03, False, None),
        (112, 135, 82, 0x04, True, None),
        (136, 151, 118, 0x0E, False, None),
        (168, 183, 112, 0x0A, False, None),
        (184, 215, 58, 0x03, True, "CYB"),
        (216, 239, 90, 0x04, False, None),
        (240, 271, 38, 0x0E, True, "NEO"),
        (272, 295, 76, 0x0A, True, None),
        (296, 319, 98, 0x03, False, "84"),
    )
    for x0, x1, ty, col, spire, sign in towers:
        draw.rectangle((x0, ty, x1, horizon_y), fill=0, outline=1)
        draw.line((x0 + 1, ty, x0 + 1, horizon_y), fill=1)
        set_cells(x0, ty, x1, horizon_y - 1, col)
        mx = (x0 + x1) // 2
        if spire:
            draw.rectangle((mx - 4, ty - 8, mx + 4, ty), fill=0, outline=1)
            draw.line((mx, ty - 22, mx, ty - 8), fill=1)
            draw.ellipse((mx - 2, ty - 24, mx + 2, ty - 20), fill=1)
            set_cells(mx - 4, ty - 24, mx + 4, ty, col)
        for wy in range(ty + 10, horizon_y - 6, 5):
            for wx in range(x0 + 4, x1 - 4, 4):
                if rng.random() < 0.52:
                    draw.rectangle((wx, wy, wx + 2, wy + 2), fill=1)
        if sign:
            sw = len(sign) * 4 + 2
            sx0 = mx - sw // 2
            draw.rectangle((sx0, ty + 3, sx0 + sw, ty + 11), fill=0, outline=1)
            draw_text(sign, sx0 + 2, ty + 5, 1)
            set_cells(sx0, ty, sx0 + sw, ty + 15, 0x07 if col != 0x07 else 0x03)

    # Skybridge monorail
    draw.line((55, 114, 184, 114), fill=1, width=2)
    for bx in range(60, 180, 12):
        draw.point((bx, 112), fill=1)

    # Reflective wet-street perspective highway
    draw.rectangle((0, horizon_y, w - 1, h - 1), fill=0)
    for gy in (144, 149, 156, 165, 176, 189, 199):
        draw.line((0, gy, w - 1, gy), fill=1)
    for bx in (-220, -120, -40, 20, 72, 118, 160, 202, 248, 300, 360, 440, 540):
        draw.line((160, horizon_y, bx, h - 1), fill=1)
    for ry in range(148, 198, 4):
        span = int(6 + (ry - 144) * 0.4)
        for _ in range(3):
            rx = 160 + rng.randint(-span, span)
            draw.line((rx, ry, rx + rng.randint(3, 10), ry), fill=1)

    set_row_cells(18, 0, 39, 0x03)
    set_row_cells(19, 0, 39, 0x0E)
    set_row_cells(20, 0, 39, 0x04)
    set_row_cells(21, 0, 39, 0x04)
    set_row_cells(22, 0, 39, 0x0A)
    set_row_cells(23, 0, 39, 0x0A)
    set_row_cells(24, 0, 39, 0x02)

    pix = img.load()
    bitmap = bytearray(8000)
    screen = bytearray(1000)
    for r in range(25):
        for c in range(40):
            cell = r * 40 + c
            screen[cell] = attrs[r][c]
            for py in range(8):
                b = 0
                for px in range(8):
                    if pix[c * 8 + px, r * 8 + py]:
                        b |= 0x80 >> px
                bitmap[cell * 8 + py] = b
    return C64BitmapFrame(mode="hires", bitmap=bytes(bitmap), screen=bytes(screen), color_ram=None, bg_color=0)


def build_cyber_sid(step: int, sub: int, frame: int, ntsc: bool = True) -> bytes:
    """Build a 25-byte dark-synthwave SID frame (bass + minor-9th PWM arp + drums + LPF)."""
    r = bytearray(25)
    clk = SID_CLOCK_NTSC if ntsc else SID_CLOCK_PAL

    def hz_to_sid(hz: float) -> int:
        return int(hz * 16_777_216.0 / clk) & 0xFFFF

    bass_roots = (65.41, 65.41, 65.41, 65.41, 51.91, 51.91, 58.27, 49.00)
    root = bass_roots[(step // 4) % len(bass_roots)]
    bs = hz_to_sid(root * (2.0 if step % 2 == 1 else 1.0))
    r[0], r[1] = bs & 0xFF, bs >> 8
    r[4], r[5], r[6] = (0x21 if sub < 5 else 0x20), 0x05, 0xA4

    arp = (261.63, 311.13, 392.00, 466.16, 587.33, 466.16, 392.00, 311.13)
    af = arp[step % len(arp)] * (1.0 if (step // 16) % 2 == 0 else 1.189)
    a_s = hz_to_sid(af)
    pw = int(2048 + 1100 * math.sin(frame * 0.06)) & 0xFFF
    r[7], r[8] = a_s & 0xFF, a_s >> 8
    r[9], r[10] = pw & 0xFF, pw >> 8
    r[11], r[12], r[13] = (0x41 if sub < 4 else 0x40), 0x07, 0x86

    beat = step % 8
    if beat in (0, 4) and sub < 2:
        ns = hz_to_sid(110.0)
        r[14], r[15], r[18], r[19], r[20] = ns & 0xFF, ns >> 8, 0x81, 0x01, 0x62
    elif beat in (2, 6) and sub < 3:
        ns = hz_to_sid(2400.0)
        r[14], r[15], r[18], r[19], r[20] = ns & 0xFF, ns >> 8, 0x81, 0x02, 0x54
    elif sub == 0:
        ns = hz_to_sid(6200.0)
        r[14], r[15], r[18], r[19], r[20] = ns & 0xFF, ns >> 8, 0x81, 0x00, 0x31

    co = int(420 + 750 * (0.5 + 0.5 * math.sin(frame * 0.035))) & 0x7FF
    r[21], r[22], r[23], r[24] = co & 7, co >> 3, 0x53, 0x1F
    return bytes(r)


def run_self_tests() -> None:
    print("[cyberpunk-test] Verifying skyline bitmap, spinner sprite & synthwave SID...")
    bmp = build_city_frame()
    assert bmp.mode == "hires" and len(bmp.bitmap) == 8000 and len(bmp.screen) == 1000
    assert len(build_spinner_sprite()) == 64
    assert len(build_cyber_sid(0, 0, 0, ntsc=True)) == 25
    pkts, _ = build_bitmap_packets(bmp, bank_idx=0, start_seq=0, clear_overlays=True)
    assert pkts and all(len(p) <= MAX_UCI_PACKET_BYTES for p in pkts)
    print(f"[cyberpunk-test] Built {len(pkts)} packets ({sum(len(p) for p in pkts)} B), spinner ptr=0x{CAR_SPR_PTR:02X}: PASSED!")


def main() -> None:
    parser = argparse.ArgumentParser(description="NEO-TOKYO 2084 Cyberpunk Demo for C64 + Ultimate II+")
    parser.add_argument("--host", default="10.0.0.34", help="Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port")
    parser.add_argument("--ntsc", action="store_true", help="Use NTSC 60 Hz timing (default: PAL 50 Hz)")
    parser.add_argument("--duration", type=float, default=18.0, help="Duration in seconds (0 = until Ctrl+C)")
    parser.add_argument("--no-sound", action="store_true", help="Run silently without dark-synthwave SID audio")
    parser.add_argument("--hold", action="store_true", help="Leave cyber-city displayed on exit")
    parser.add_argument("--dry-run", action="store_true", help="Build packets without transmitting UDP")
    parser.add_argument("--test", action="store_true", help="Run automated self-tests")
    args = parser.parse_args()

    if args.test:
        run_self_tests()
        return

    bmp = build_city_frame()
    pkts, seq = build_bitmap_packets(bmp, bank_idx=0, start_seq=0, clear_overlays=True)
    hz = 60 if args.ntsc else 50
    dt = 1.0 / hz

    with C64Session(args.host, port=args.port, ntsc=args.ntsc, dry_run=args.dry_run, auto_restore=not args.hold) as c64:
        c64.send_chunks([chunk_mem_write(0xD020, b"\x00")])
        for idx, pkt in enumerate(pkts):
            is_last = idx == len(pkts) - 1
            repeats = 3 if (is_last and not args.dry_run) else 1
            for r in range(repeats):
                c64._emit(pkt)
                if r + 1 < repeats:
                    time.sleep(0.035)
            if not is_last and not args.dry_run:
                time.sleep(max(0.015, len(pkt) * 0.00010))
        c64.seq = seq
        c64.send_chunks([chunk_mem_write(CAR_SPR_ADDR, build_spinner_sprite())])
        if not args.dry_run:
            time.sleep(0.03)

        print(f"[cyberpunk] Streaming NEO-TOKYO 2084 ({hz} Hz) -> {args.host}:{args.port}...")
        t0 = time.monotonic()
        frame = 0
        try:
            while args.duration <= 0 or (time.monotonic() - t0) < args.duration:
                by = int(140 + 48 * math.sin(frame * 0.04))
                splits = [
                    (by, 0x20, 6), (by + 6, 0x20, 4), (by + 12, 0x20, 10), (by + 18, 0x20, 3),
                    (by + 24, 0x20, 10), (by + 30, 0x20, 4), (by + 36, 0x20, 6), (by + 42, 0x20, 0),
                ]
                sprites = []
                for yb, spd, col, ph in SPINNER_LANES:
                    x = int((ph + frame * spd) % 360) - 20
                    y = yb + int(1.5 * math.sin(frame * 0.1 + ph))
                    sx = max(0, min(511, x + 24))
                    sprites.append((sx & 0xFF, y & 0xFF, CAR_SPR_PTR, col, 1 if sx >= 256 else 0))
                sprites.sort(key=lambda e: e[1])

                chunks = [chunk_raster_list(splits), chunk_sprite_list(sprites)]
                if not args.no_sound:
                    chunks.insert(0, chunk_sid_frame(build_cyber_sid(frame // 7, frame % 7, frame, ntsc=args.ntsc)))
                c64.send_chunks(chunks)
                frame += 1
                if args.dry_run:
                    if frame >= 5:
                        break
                else:
                    rem = (t0 + frame * dt) - time.monotonic()
                    if rem > 0:
                        time.sleep(rem)
        except KeyboardInterrupt:
            print("\n[cyberpunk] Stopped.")

        c64.mute_sid()
        c64.clear_raster()
        c64.send_chunks([chunk_mem_write(0xD020, b"\x00")])
        print(f"[cyberpunk] Finished ({frame} frames).")


if __name__ == "__main__":
    main()
