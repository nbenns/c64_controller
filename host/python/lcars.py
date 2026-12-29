#!/usr/bin/env python3
"""Star Trek: TNG LCARS Okudagram Master Systems Display for C64 + Ultimate II+.

Renders a cell-aligned 320x200 hires LCARS console with:
  - Triple-tier sweeping LCARS elbows & color-coded pill buttons (01-OPS .. 08-SYS)
  - Top-down Galaxy-class Enterprise-D MSD schematic (double shield arc, bussard caps, coils)
  - 6 segmented telemetry meters (WARP, SHLD, PHAS, TORP, SENS, LIFE)
  - Mini green astrometrics radar scope + sector/heading/temp readouts
  - Color-coded numeric data matrix + dual-channel subspace harmonic oscilloscope
  - Classic 4-note TNG triangle-wave computer chime + 3 pulsing hardware LED pip sprites

Usage:
    python3 -m host.python.lcars --host 10.0.0.34 --ntsc
    python3 -m host.python.lcars --host 10.0.0.34 --ntsc --duration 0 --hold
    python3 -m host.python.lcars --test
"""

import argparse
import math
import os
import sys
import time

# Allow direct script execution (`python3 host/python/lcars.py`).
if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from PIL import Image, ImageDraw

from host.python.bitmap import build_bitmap_packets
from host.python.client import C64Session
from host.python.palette import C64BitmapFrame
from host.python.protocol import MAX_UCI_PACKET_BYTES, chunk_mem_write, chunk_sid_frame
from host.python.streamer import build_sid_registers

# Bank 1 unused tail after bitmap ($6000-$7F3F): safe spot for the 64-byte pip sprite shape.
LCARS_SPR_ADDR = 0x7F80
LCARS_SPR_PTR = (LCARS_SPR_ADDR - 0x4000) // 64

FONT_3X5: dict[str, list[str]] = {
    "A": ["010", "101", "111", "101", "101"], "B": ["110", "101", "110", "101", "110"],
    "C": ["011", "100", "100", "100", "011"], "D": ["110", "101", "101", "101", "110"],
    "E": ["111", "100", "110", "100", "111"], "F": ["111", "100", "110", "100", "100"],
    "G": ["011", "100", "101", "101", "011"], "H": ["101", "101", "111", "101", "101"],
    "I": ["111", "010", "010", "010", "111"], "J": ["001", "001", "001", "101", "010"],
    "K": ["101", "101", "110", "101", "101"], "L": ["100", "100", "100", "100", "111"],
    "M": ["101", "111", "111", "101", "101"], "N": ["101", "111", "111", "111", "101"],
    "O": ["010", "101", "101", "101", "010"], "P": ["110", "101", "110", "100", "100"],
    "Q": ["010", "101", "101", "110", "011"], "R": ["110", "101", "110", "101", "101"],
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
    ":": ["000", "010", "000", "010", "000"], "%": ["101", "001", "010", "100", "101"],
    "/": ["001", "001", "010", "100", "100"], " ": ["000", "000", "000", "000", "000"],
}


def build_pip_sprite() -> bytes:
    """Build a crisp 6x5 LED pip sprite shape (64 bytes, 1 hardware sprite slot)."""
    pip = bytearray(64)
    for row in range(5):
        pip[row * 3] = 0xFC
    return bytes(pip)


def build_lcars_frame() -> tuple[C64BitmapFrame, list[tuple[int, int, list[int]]]]:
    """Render the detailed Okudagram LCARS screen and return (bitmap_frame, sprite_pips)."""
    w, h = 320, 200
    img = Image.new("1", (w, h), 0)
    draw = ImageDraw.Draw(img)
    attrs = [[0x80 for _ in range(40)] for _ in range(25)]

    def set_cells(x0: int, y0: int, x1: int, y1: int, fg: int) -> None:
        c0, c1 = max(0, x0 // 8), min(39, x1 // 8)
        r0, r1 = max(0, y0 // 8), min(24, y1 // 8)
        for r in range(r0, r1 + 1):
            for c in range(c0, c1 + 1):
                attrs[r][c] = (fg & 0x0F) << 4

    def set_row_cells(r: int, c0: int, c1: int, fg: int) -> None:
        for c in range(max(0, c0), min(40, c1 + 1)):
            attrs[r][c] = (fg & 0x0F) << 4

    def text(s: str, x0: int, y0: int, val: int = 1) -> None:
        cx = x0
        for ch in s.upper():
            glyph = FONT_3X5.get(ch, FONT_3X5[" "])
            for ry, row in enumerate(glyph):
                for rx, bit in enumerate(row):
                    if bit == "1":
                        draw.point((cx + rx, y0 + ry), fill=val)
            cx += 4

    # 1. Top sweeping LCARS elbow + header pills
    draw.rectangle((0, 0, 47, 30), fill=1)
    draw.rectangle((24, 0, 127, 13), fill=1)
    draw.rectangle((48, 14, 63, 29), fill=1)
    draw.ellipse((48, 14, 79, 45), fill=0)
    draw.rectangle((0, 0, 13, 13), fill=0)
    draw.pieslice((0, 0, 27, 27), 180, 270, fill=1)
    set_row_cells(0, 0, 15, 0x8)
    set_row_cells(1, 0, 15, 0x8)
    set_row_cells(2, 0, 7, 0x8)
    set_row_cells(3, 0, 7, 0x8)
    text("04-1701", 10, 22, 0)

    draw.rectangle((130, 0, 174, 13), fill=1)
    set_row_cells(0, 16, 21, 0xA); set_row_cells(1, 16, 21, 0xA); text("MAIN", 145, 4, 0)
    draw.rectangle((178, 0, 214, 13), fill=1)
    set_row_cells(0, 22, 26, 0x4); set_row_cells(1, 22, 26, 0x4); text("DIAG", 189, 4, 0)
    text("LCARS 47092.4", 224, 4, 1)
    set_row_cells(0, 28, 34, 0x7); set_row_cells(1, 28, 34, 0x7)
    draw.rounded_rectangle((282, 0, 319, 13), radius=6, fill=1)
    set_row_cells(0, 35, 39, 0x8); set_row_cells(1, 35, 39, 0x8); text("47-D", 292, 4, 0)

    text("USS ENTERPRISE NCC-1701-D  MASTER SYSTEMS", 66, 17, 1)
    set_row_cells(2, 8, 30, 0x8)
    text("SD 47634.4", 268, 17, 1)
    set_row_cells(2, 33, 39, 0xE)

    left_top = [
        (32, 46, 4, 5, 0x4, "01-OPS"),
        (48, 62, 6, 7, 0xA, "02-NAV"),
        (64, 78, 8, 9, 0xE, "03-SCI"),
        (80, 94, 10, 11, 0x7, "04-ENG"),
        (96, 110, 12, 13, 0x8, "05-TAC"),
    ]
    for y0, y1, r0, r1, fg, lbl in left_top:
        draw.rectangle((0, y0, 45, y1), fill=1)
        set_row_cells(r0, 0, 5, fg)
        set_row_cells(r1, 0, 5, fg)
        text(lbl, 16, y0 + 5, 0)

    # 2. Mid-screen double LCARS divider
    draw.rectangle((0, 112, 45, 127), fill=1)
    draw.rectangle((24, 118, 118, 127), fill=1)
    draw.rectangle((46, 112, 57, 119), fill=1)
    draw.ellipse((46, 106, 67, 121), fill=0)
    set_row_cells(14, 0, 14, 0x4); set_row_cells(15, 0, 14, 0x4)
    draw.rectangle((122, 118, 182, 127), fill=1); set_row_cells(15, 15, 22, 0xE)
    draw.rectangle((186, 118, 238, 127), fill=1); set_row_cells(15, 23, 29, 0xA)
    draw.rectangle((242, 118, 294, 127), fill=1); set_row_cells(15, 30, 36, 0x8)
    draw.rounded_rectangle((298, 118, 319, 127), radius=4, fill=1)
    set_row_cells(15, 37, 39, 0x7); text("99.4", 301, 120, 0)

    # Lower sweeping elbow + footer pills
    draw.rectangle((0, 130, 45, 199), fill=1)
    draw.rectangle((24, 186, 142, 199), fill=1)
    draw.rectangle((46, 174, 57, 185), fill=1)
    draw.ellipse((46, 166, 71, 187), fill=0)
    draw.rectangle((0, 186, 13, 199), fill=0)
    draw.pieslice((0, 172, 27, 199), 90, 180, fill=1)
    for r in range(16, 23):
        set_row_cells(r, 0, 5, 0xE)
    draw.rectangle((0, 144, 45, 145), fill=0); text("06-COM", 16, 135, 0)
    draw.rectangle((0, 160, 45, 161), fill=0); text("07-AUX", 16, 151, 0)
    text("08-SYS", 16, 167, 0)
    set_row_cells(23, 0, 17, 0xE); set_row_cells(24, 0, 17, 0xE)
    draw.rectangle((146, 186, 206, 199), fill=1)
    set_row_cells(23, 18, 25, 0x4); set_row_cells(24, 18, 25, 0x4); text("SHLD OK", 162, 190, 0)
    draw.rectangle((210, 186, 262, 199), fill=1)
    set_row_cells(23, 26, 32, 0x8); set_row_cells(24, 26, 32, 0x8); text("WARP 9.2", 218, 190, 0)
    draw.rounded_rectangle((266, 186, 319, 199), radius=6, fill=1)
    set_row_cells(23, 33, 39, 0xA); set_row_cells(24, 33, 39, 0xA); text("ALERT GRN", 274, 190, 0)

    # 3. Upper-left: detailed Galaxy-class Enterprise-D MSD schematic
    draw.line((56, 28, 72, 28), fill=1); draw.line((56, 28, 56, 36), fill=1)
    draw.line((175, 28, 190, 28), fill=1); draw.line((190, 28, 190, 36), fill=1)
    draw.line((56, 110, 72, 110), fill=1); draw.line((56, 102, 56, 110), fill=1)
    draw.line((175, 110, 190, 110), fill=1); draw.line((190, 102, 190, 110), fill=1)

    cx, cy = 124, 70
    for x in range(62, 186, 6):
        draw.point((x, cy), fill=1)
    for y in range(32, 108, 6):
        draw.point((cx, y), fill=1)
    draw.ellipse((cx - 56, cy - 39, cx + 56, cy + 39), outline=1)
    draw.ellipse((cx - 51, cy - 35, cx + 51, cy + 35), outline=1)

    draw.ellipse((cx - 34, cy - 29, cx + 34, cy + 1), outline=1)
    draw.ellipse((cx - 26, cy - 24, cx + 26, cy - 3), outline=1)
    draw.ellipse((cx - 11, cy - 18, cx + 11, cy - 9), outline=1)
    draw.ellipse((cx - 4, cy - 15, cx + 4, cy - 12), fill=1)
    draw.arc((cx - 31, cy - 27, cx + 31, cy - 1), 205, 335, fill=1)
    draw.rectangle((cx - 10, cy - 2, cx + 10, cy + 1), outline=1)
    draw.polygon([(cx - 8, cy + 1), (cx + 8, cy + 1), (cx + 11, cy + 16), (cx - 11, cy + 16)], outline=1)
    draw.polygon([(cx - 13, cy + 16), (cx + 13, cy + 16), (cx + 6, cy + 33), (cx - 6, cy + 33)], outline=1)
    draw.line((cx - 5, cy + 22, cx + 5, cy + 22), fill=1)
    draw.line((cx - 4, cy + 27, cx + 4, cy + 27), fill=1)
    draw.line((cx - 12, cy + 16, cx - 30, cy + 12), fill=1)
    draw.line((cx - 12, cy + 20, cx - 30, cy + 16), fill=1)
    draw.line((cx + 12, cy + 16, cx + 30, cy + 12), fill=1)
    draw.line((cx + 12, cy + 20, cx + 30, cy + 16), fill=1)
    for sgn in (-1, 1):
        nx0 = cx + sgn * 30 - 4
        nx1 = cx + sgn * 30 + 4
        draw.rounded_rectangle((nx0, cy + 2, nx1, cy + 34), radius=3, outline=1)
        draw.rectangle((nx0 + 1, cy + 3, nx1 - 1, cy + 7), fill=1)
        for gy in range(cy + 11, cy + 31, 4):
            draw.line((nx0 + 1, gy, nx1 - 1, gy), fill=1)

    set_cells(56, 24, 191, 111, 0x3)
    text("DEF:100%", 58, 30, 1)
    text("HUL:100%", 156, 30, 1)
    set_row_cells(3, 7, 11, 0xE)
    set_row_cells(3, 19, 23, 0xE)

    # 4. Upper-right: segmented telemetry meters + astrometrics radar scope
    meters = [
        ("WARP", 3, 0.94, 0x7, "94%"),
        ("SHLD", 4, 0.88, 0x3, "88%"),
        ("PHAS", 5, 0.72, 0xA, "72%"),
        ("TORP", 6, 0.80, 0x8, "80%"),
        ("SENS", 7, 0.96, 0xE, "96%"),
        ("LIFE", 8, 1.00, 0x5, "100"),
    ]
    for lbl, row_idx, frac, fg, pct in meters:
        by = row_idx * 8 + 2
        text(lbl, 198, by, 1)
        bx0 = 216
        segs = 13
        lit = int(round(segs * frac))
        for i in range(segs):
            sx0 = bx0 + i * 6
            if i < lit:
                draw.rectangle((sx0, by, sx0 + 4, by + 5), fill=1)
            else:
                draw.rectangle((sx0, by, sx0 + 4, by + 5), outline=1)
        text(pct, 298, by, 1)
        set_row_cells(row_idx, 24, 26, 0x1)
        set_row_cells(row_idx, 27, 36, fg)
        set_row_cells(row_idx, 37, 39, fg)

    rcx, rcy = 224, 96
    draw.ellipse((rcx - 16, rcy - 14, rcx + 16, rcy + 14), outline=1)
    draw.ellipse((rcx - 8, rcy - 7, rcx + 8, rcy + 7), outline=1)
    draw.line((rcx - 16, rcy, rcx + 16, rcy), fill=1)
    draw.line((rcx, rcy - 14, rcx, rcy + 14), fill=1)
    for dx, dy in ((6, -5), (-8, 4), (3, 9)):
        draw.rectangle((rcx + dx - 1, rcy + dy - 1, rcx + dx + 1, rcy + dy + 1), fill=1)
    set_cells(200, 80, 247, 111, 0x5)

    text("SEC 001", 256, 82, 1); set_row_cells(10, 32, 39, 0xE)
    text("HDG 274.8", 256, 90, 1); set_row_cells(11, 32, 39, 0x8)
    text("MAG +0.02", 256, 98, 1); set_row_cells(12, 32, 39, 0xA)
    text("TMP 312K", 256, 106, 1); set_row_cells(13, 32, 39, 0x7)

    # 5. Lower-left: numeric telemetry matrix
    rows_data = [
        ("4721 0984 1130", 17, 0x8),
        ("8842 3107 5561", 18, 0xE),
        ("2091 7440 6128", 19, 0xA),
        ("6510 4747 9023", 20, 0x7),
        ("1337 8204 3819", 21, 0x4),
        ("9480 5612 7704", 22, 0x3),
    ]
    for s, r_idx, fg in rows_data:
        text(s, 58, r_idx * 8 + 2, 1)
        set_row_cells(r_idx, 7, 15, fg)
    draw.rectangle((118, 134, 123, 180), fill=1)
    for r_i, fg in zip(range(17, 23), (0x8, 0xE, 0xA, 0x7, 0x4, 0x3)):
        set_row_cells(r_i, 14, 14, fg)

    # 6. Lower-right: dual-channel subspace harmonic scope
    sx0, sy0, sx1, sy1 = 136, 134, 315, 179
    draw.rounded_rectangle((sx0, sy0, sx1, sy1), radius=4, outline=1)
    mid_y = (sy0 + sy1) // 2
    for x in range(sx0 + 6, sx1 - 4, 4):
        draw.point((x, mid_y), fill=1)
    for gy in (sy0 + 11, sy1 - 11):
        for x in range(sx0 + 8, sx1 - 6, 8):
            draw.point((x, gy), fill=1)

    prev1 = prev2 = None
    for x in range(sx0 + 6, sx1 - 6, 2):
        t = (x - sx0) * 0.085
        env = 0.4 + 0.6 * math.sin(t * 0.28)
        y1 = int(round(mid_y + 15.0 * env * math.sin(t * 1.45)))
        y2 = int(round(mid_y + 9.0 * math.cos(t * 0.65)))
        if prev1 is not None:
            draw.line((prev1[0], prev1[1], x, y1), fill=1)
        if prev2 is not None:
            draw.line((prev2[0], prev2[1], x, y2), fill=1)
        prev1, prev2 = (x, y1), (x, y2)

    set_cells(136, 136, 319, 183, 0x8)
    set_cells(144, 144, 311, 175, 0x7)
    text("SUBSPACE HARMONIC", 142, 136, 1)
    set_row_cells(17, 17, 27, 0xE)

    # Convert to C64 hires bitmap (8000 B) + screen attribute table (1000 B)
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

    # 3 animated LED pips: warp core center, radar contact, sidebar 04-ENG active LED
    pips = [
        (cx - 3 + 24, cy + 20 + 50, [3, 14, 1, 14]),
        (rcx + 6 - 3 + 24, rcy - 5 - 2 + 50, [5, 13, 1, 13]),
        (4 + 24, 85 + 50, [7, 8, 7, 1]),
    ]
    return C64BitmapFrame(mode="hires", bitmap=bytes(bitmap), screen=bytes(screen), color_ram=None, bg_color=0), pips


def play_tng_chime(c64: C64Session) -> None:
    """Play the classic crisp 4-note ascending triangle-wave TNG computer chirp."""
    for freq, dur in ((987.8, 0.06), (1318.5, 0.06), (1568.0, 0.08), (1975.5, 0.09)):
        regs = bytearray(build_sid_registers(freq, gate=True, pulse_width=0x0800, ntsc=c64.ntsc))
        regs[4] = 0x11  # triangle wave
        regs[5] = 0x04  # crisp attack/decay
        regs[6] = 0xA4
        c64.send_chunks([chunk_sid_frame(bytes(regs))])
        if not c64.dry_run:
            time.sleep(dur)
    c64.mute_sid()


def run_self_tests() -> None:
    print("[lcars-test] Verifying LCARS Okudagram bitmap & sprite pip packetization...")
    bmp, pips = build_lcars_frame()
    assert bmp.mode == "hires" and len(bmp.bitmap) == 8000 and len(bmp.screen) == 1000
    assert len(pips) == 3
    assert len(build_pip_sprite()) == 64
    pkts, _ = build_bitmap_packets(bmp, bank_idx=0, start_seq=0, clear_overlays=True)
    assert pkts and all(len(p) <= MAX_UCI_PACKET_BYTES for p in pkts)
    print(f"[lcars-test] Built {len(pkts)} packets ({sum(len(p) for p in pkts)} B) + {len(pips)} LED pips: PASSED!")


def main() -> None:
    parser = argparse.ArgumentParser(description="Star Trek: TNG LCARS Console for C64 + Ultimate II+")
    parser.add_argument("--host", default="10.0.0.34", help="Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port")
    parser.add_argument("--ntsc", action="store_true", help="Use NTSC timing (default: PAL)")
    parser.add_argument("--duration", type=float, default=15.0, help="Pulse LED pips for N seconds (0 = until Ctrl+C)")
    parser.add_argument("--hold", action="store_true", help="Leave LCARS displayed on exit (don't restore status screen)")
    parser.add_argument("--no-sound", action="store_true", help="Skip the TNG computer boot chime")
    parser.add_argument("--dry-run", action="store_true", help="Build packets without transmitting UDP")
    parser.add_argument("--test", action="store_true", help="Run automated LCARS self-tests")
    args = parser.parse_args()

    if args.test:
        run_self_tests()
        return

    bmp, pips = build_lcars_frame()
    pkts, seq = build_bitmap_packets(bmp, bank_idx=0, start_seq=0, clear_overlays=True)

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
        c64.send_chunks([chunk_mem_write(LCARS_SPR_ADDR, build_pip_sprite())])
        if not args.dry_run:
            time.sleep(0.03)
        if not args.no_sound:
            play_tng_chime(c64)

        print(f"[lcars] Displayed LCARS 47092.4 ({len(pkts)} pkts) -> {args.host}:{args.port}")
        if args.dry_run:
            return

        start = time.monotonic()
        frame = 0
        try:
            while args.duration <= 0 or (time.monotonic() - start) < args.duration:
                entries = [
                    (sx & 0xFF, sy & 0xFF, LCARS_SPR_PTR, cols[(frame // 3) % len(cols)], 1 if sx >= 256 else 0)
                    for sx, sy, cols in pips
                ]
                entries.sort(key=lambda e: e[1])
                c64.set_sprites(entries)
                frame += 1
                time.sleep(0.10)
        except KeyboardInterrupt:
            print("\n[lcars] Stopped.")


if __name__ == "__main__":
    main()
