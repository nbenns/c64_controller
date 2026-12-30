#!/usr/bin/env python3
"""Haunted CRT horror animation sequence for C64 + Ultimate II+.

Preloads two stippled 320x200 hires skull frames into VIC Bank 1 ($4000/$6000) and
Bank 2 ($8000/$A000) with matching slit-pupil eye sprite shapes at $7F80/$BF80
(ptr = $FE), then drives a locked 50/60 fps four-act sequence using tiny FLIP,
RASTER_LIST, SPRITE_LIST, and SID_FRAME packets (zero bitmap reload lag):

  Act 1 (0.0-4.5s) : Low tritone drone + red eyes tracking inside hollow sockets
  Act 2 (4.5-7.8s) : Grinding minor second, expanding jittering eyes, subliminal flashes
  Act 3 (7.8-11.2s): Full jump-scare Bank 1 <-> 2 strobe, $D016 tears, tritone shriek
  Act 4 (11.2-16s) : Near-silence, staring skull, single red-eye blink, fade to quiet

Usage:
    python3 -m host.python.horror --host 10.0.0.34 --ntsc
    python3 -m host.python.horror --host 10.0.0.34 --ntsc --hold
    python3 -m host.python.horror --test
"""

import argparse
import math
import os
import random
import sys
import time

# Allow direct script execution (`python3 host/python/horror.py`).
if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from PIL import Image, ImageDraw

from host.python.bitmap import BITMAP_D011, BITMAP_D018, HIRES_D016, build_bitmap_packets
from host.python.client import C64Session
from host.python.palette import C64BitmapFrame
from host.python.protocol import (
    MAX_UCI_PACKET_BYTES,
    SID_CLOCK_NTSC,
    SID_CLOCK_PAL,
    chunk_flip,
    chunk_mem_rle,
    chunk_mem_write,
    chunk_raster_list,
    chunk_sid_frame,
    chunk_sprite_list,
)

# Offset $3F80 inside both VIC Bank 1 ($7F80) and Bank 2 ($BF80) -> ptr $FE on both banks!
EYE_SPR_OFFSET = 0x3F80
EYE_SPR_PTR = EYE_SPR_OFFSET // 64
EYE_LX = 126 - 6 + 24
EYE_RX = 194 - 6 + 24
EYE_Y = 74 - 4 + 50


def build_skull_face(scream: bool = False, seed: int = 666) -> C64BitmapFrame:
    """Render a stippled 320x200 hires skull (calm staring or distorted screaming)."""
    rng = random.Random(seed + (1 if scream else 0))
    w, h = 320, 200
    img = Image.new("1", (w, h), 0)
    draw = ImageDraw.Draw(img)
    attrs = [[0xC0 for _ in range(40)] for _ in range(25)]
    cx, cy = 160, 96

    # Ragged dark vignette / dripping shadow streaks along top & bottom edges
    for x in range(0, w, 3):
        if rng.random() < 0.35:
            ln = rng.randint(8, 38)
            for y in range(0, ln, 2):
                if rng.random() < 0.7:
                    draw.point((x, y), fill=1)
        if rng.random() < 0.25:
            ln = rng.randint(6, 26)
            for y in range(h - ln, h, 2):
                if rng.random() < 0.65:
                    draw.point((x, y), fill=1)

    def shade_ellipse(box: tuple[int, int, int, int], density: float = 0.65) -> None:
        x0, y0, x1, y1 = box
        mx, my = (x0 + x1) * 0.5, (y0 + y1) * 0.5
        rx, ry = max(1.0, (x1 - x0) * 0.5), max(1.0, (y1 - y0) * 0.5)
        for y in range(max(0, y0), min(h, y1 + 1)):
            for x in range(max(0, x0), min(w, x1 + 1)):
                d = ((x - mx) / rx) ** 2 + ((y - my) / ry) ** 2
                if d <= 1.0:
                    edge = max(0.0, 1.0 - d)
                    jitter = 0.15 if (scream and (y // 3) % 2 == 0) else 0.0
                    if (edge ** 0.7) * density + rng.random() * 0.42 + jitter > 0.52:
                        draw.point((x, y), fill=1)

    if not scream:
        shade_ellipse((cx - 64, cy - 82, cx + 64, cy + 44), density=0.82)
        shade_ellipse((cx - 46, cy + 20, cx + 46, cy + 84), density=0.72)
        draw.ellipse((cx - 62, cy - 28, cx - 42, cy + 16), fill=0)
        draw.ellipse((cx + 42, cy - 28, cx + 62, cy + 16), fill=0)
    else:
        shade_ellipse((cx - 86, cy - 92, cx + 86, cy + 56), density=0.95)
        shade_ellipse((cx - 60, cy + 22, cx + 60, cy + 98), density=0.88)
        for gy in (44, 68, 112, 148):
            draw.rectangle((0, gy, w - 1, gy + 3), fill=0)
            for gx in range(20, 300, 3):
                if rng.random() < 0.7:
                    draw.point((gx, gy + 1), fill=1)

    # Cavernous eye sockets
    ey = cy - 22
    erx = 24 if not scream else 31
    ery = 20 if not scream else 29
    draw.ellipse((cx - 34 - erx // 2 - 4, ey - ery // 2 - 2, cx - 34 + erx // 2 + 4, ey + ery // 2 + 4), fill=0)
    draw.ellipse((cx + 34 - erx // 2 - 4, ey - ery // 2 - 2, cx + 34 + erx // 2 + 4, ey + ery // 2 + 4), fill=0)

    # Hollow nasal cavity
    ny = cy + (6 if not scream else 10)
    draw.polygon([(cx, ny - 10), (cx - 10, ny + 12), (cx - 2, ny + 10)], fill=0)
    draw.polygon([(cx, ny - 10), (cx + 10, ny + 12), (cx + 2, ny + 10)], fill=0)

    # Cracked bone fissures
    for path in (
        [(cx - 22, cy - 68), (cx - 16, cy - 50), (cx - 24, cy - 36)],
        [(cx + 14, cy - 72), (cx + 20, cy - 58), (cx + 12, cy - 42), (cx + 18, cy - 30)],
        [(cx - 48, cy + 16), (cx - 36, cy + 28), (cx - 40, cy + 46)],
    ):
        draw.line(path, fill=0, width=2)

    if not scream:
        my = cy + 44
        draw.ellipse((cx - 36, my - 10, cx + 36, my + 12), fill=0)
        for tx in range(cx - 28, cx + 29, 7):
            draw.rectangle((tx - 2, my - 7, tx + 2, my + 2), fill=1)
            draw.line((tx - 2, my + 4, tx + 2, my + 4), fill=1)
    else:
        my = cy + 52
        draw.ellipse((cx - 44, my - 26, cx + 44, my + 40), fill=0)
        for tx in range(cx - 34, cx + 35, 8):
            th = rng.randint(10, 17)
            draw.polygon([(tx - 3, my - 22), (tx + 3, my - 22), (tx, my - 22 + th)], fill=1)
        for tx in range(cx - 30, cx + 31, 8):
            th = rng.randint(8, 15)
            draw.polygon([(tx - 3, my + 34), (tx + 3, my + 34), (tx, my + 34 - th)], fill=1)
        for rx_c in (cx - 38, cx - 28, cx + 28, cx + 38, cx - 12, cx + 16):
            dy0 = ey + ery // 2 + 4 if abs(rx_c - cx) > 20 else my + 30
            draw.line((rx_c, dy0, rx_c, min(h - 1, dy0 + rng.randint(18, 48))), fill=1, width=2)

    for r in range(25):
        for c in range(40):
            if scream:
                attrs[r][c] = 0x20 if (r >= 12 or c < 11 or c > 28 or r in (5, 8, 14)) else 0x10
            elif r < 4 or r > 20 or c < 11 or c > 28:
                attrs[r][c] = 0xB0
            elif 12 <= r <= 19 and 15 <= c <= 24:
                attrs[r][c] = 0xF0
            else:
                attrs[r][c] = 0xC0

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


def build_eye_sprite() -> bytes:
    """Build a 12x8 glowing slit-pupil iris sprite shape (64 bytes)."""
    art = (
        "...######...",
        ".##########.",
        "#####..#####",
        "#####..#####",
        "#####..#####",
        "#####..#####",
        ".##########.",
        "...######...",
    )
    out = bytearray(64)
    for r, row in enumerate(art):
        for c, ch in enumerate(row):
            if ch == "#":
                out[r * 3 + (c // 8)] |= 0x80 >> (c % 8)
    return bytes(out)


def build_horror_sid(freq1: float, freq2: float, noise_hz: int = 0, vol: int = 15, cutoff: int = 380, ntsc: bool = True) -> bytes:
    """Build a dissonant detuned sawtooth drone + optional noise shriek SID frame."""
    regs = bytearray(25)
    clk = SID_CLOCK_NTSC if ntsc else SID_CLOCK_PAL
    f1 = int(freq1 * 16_777_216.0 / clk) & 0xFFFF
    f2 = int(freq2 * 16_777_216.0 / clk) & 0xFFFF
    regs[0], regs[1] = f1 & 0xFF, f1 >> 8
    regs[4], regs[5], regs[6] = 0x21, 0x09, 0xF9
    regs[7], regs[8] = f2 & 0xFF, f2 >> 8
    regs[11], regs[12], regs[13] = 0x21, 0x09, 0xF9
    if noise_hz > 0:
        fn = int(noise_hz * 16_777_216.0 / clk) & 0xFFFF
        regs[14], regs[15] = fn & 0xFF, fn >> 8
        regs[18], regs[19], regs[20] = 0x81, 0x04, 0xF6
    co = max(0, min(0x7FF, cutoff))
    regs[21], regs[22] = co & 7, co >> 3
    regs[23] = 0x77
    regs[24] = 0x10 | (vol & 0x0F)
    return bytes(regs)


def _upload_bank(c64: C64Session, bmp: C64BitmapFrame, eye_shape: bytes, bank_idx: int) -> None:
    # Drop the trailing FLIP packet so preloading stays invisible until the reveal.
    pkts, seq = build_bitmap_packets(bmp, bank_idx=bank_idx, start_seq=c64.seq, clear_overlays=False)
    for pkt in pkts[:-1]:
        c64._emit(pkt)
        if not c64.dry_run:
            time.sleep(max(0.015, len(pkt) * 0.00010))
    c64.seq = (seq - 1) & 0xFF
    base = 0x4000 if bank_idx == 0 else 0x8000
    c64.send_chunks([chunk_mem_write(base + EYE_SPR_OFFSET, eye_shape)])
    if not c64.dry_run:
        time.sleep(0.02)


def run_self_tests() -> None:
    print("[horror-test] Verifying calm & screaming skull bitmaps, eye sprite & SID frames...")
    calm = build_skull_face(scream=False)
    scream = build_skull_face(scream=True)
    assert calm.mode == "hires" and len(calm.bitmap) == 8000 and len(calm.screen) == 1000
    assert scream.mode == "hires" and len(scream.bitmap) == 8000 and len(scream.screen) == 1000
    assert len(build_eye_sprite()) == 64
    assert len(build_horror_sid(55.0, 77.78, noise_hz=200, ntsc=True)) == 25
    pkts_c, _ = build_bitmap_packets(calm, bank_idx=0, start_seq=0, clear_overlays=False)
    pkts_s, _ = build_bitmap_packets(scream, bank_idx=1, start_seq=0, clear_overlays=False)
    assert all(len(p) <= MAX_UCI_PACKET_BYTES for p in pkts_c + pkts_s)
    print(f"[horror-test] Calm={len(pkts_c)} pkts, Scream={len(pkts_s)} pkts, Eye ptr=0x{EYE_SPR_PTR:02X}: PASSED!")


def main() -> None:
    parser = argparse.ArgumentParser(description="Haunted CRT Horror Animation for C64 + Ultimate II+")
    parser.add_argument("--host", default="10.0.0.34", help="Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port")
    parser.add_argument("--ntsc", action="store_true", help="Use NTSC 60 Hz timing (default: PAL 50 Hz)")
    parser.add_argument("--no-sound", action="store_true", help="Run silently without SID drone/shriek")
    parser.add_argument("--hold", action="store_true", help="Leave final skull on screen instead of restoring status UI")
    parser.add_argument("--dry-run", action="store_true", help="Build packets without transmitting UDP")
    parser.add_argument("--test", action="store_true", help="Run automated self-tests")
    args = parser.parse_args()

    if args.test:
        run_self_tests()
        return

    rng = random.Random(666)
    calm_bmp = build_skull_face(scream=False)
    scream_bmp = build_skull_face(scream=True)
    eye_shape = build_eye_sprite()
    hz = 60 if args.ntsc else 50
    dt = 1.0 / hz
    total_frames = int(16.0 * hz)

    with C64Session(args.host, port=args.port, ntsc=args.ntsc, dry_run=args.dry_run, auto_restore=not args.hold) as c64:
        c64.clear_raster()
        c64.clear_sprites()
        c64.mute_sid()
        c64.send_chunks([
            chunk_mem_write(0xD020, b"\x00"),
            chunk_mem_rle(0x4000, b"\x00" * 1000),
        ])
        if not args.dry_run:
            time.sleep(0.03)
        _upload_bank(c64, scream_bmp, eye_shape, bank_idx=1)
        _upload_bank(c64, calm_bmp, eye_shape, bank_idx=0)
        c64.send_chunks([
            chunk_flip(1, BITMAP_D018, d016=HIRES_D016, d011=BITMAP_D011),
            chunk_mem_write(0xD020, b"\x00"),
        ])
        if not args.dry_run:
            time.sleep(0.15)

        t0 = time.monotonic()
        print(f"[horror] Running 16s sequence ({hz} Hz) -> {args.host}:{args.port}...")
        try:
            for f in range(total_frames):
                t = f / hz
                chunks: list[bytes] = []

                if t < 4.5:
                    beat = 0.5 + 0.5 * math.sin(t * 2.2 * math.pi)
                    if not args.no_sound:
                        co = int(180 + 220 * (t / 4.5) + 90 * beat)
                        chunks.append(chunk_sid_frame(build_horror_sid(55.0, 77.78, noise_hz=int(180 + 80 * beat), vol=12, cutoff=co, ntsc=args.ntsc)))
                    ox = int(6 * math.sin(t * 1.1))
                    oy = int(2 * math.cos(t * 0.7))
                    ecol = 2 if beat < 0.7 else 10
                    chunks.append(chunk_sprite_list([
                        ((EYE_LX + ox) & 0xFF, EYE_Y + oy, EYE_SPR_PTR, ecol, 0),
                        ((EYE_RX + ox) & 0xFF, EYE_Y + oy, EYE_SPR_PTR, ecol, 0),
                    ]))
                    if f % 47 in (0, 1):
                        gy = rng.randint(60, 210)
                        chunks.append(chunk_raster_list([
                            (gy, 0x16, 0x08 + rng.randint(1, 5)),
                            (gy, 0x20, 2),
                            (gy + 3, 0x16, 0x08),
                            (gy + 3, 0x20, 0),
                        ]))
                    elif f % 47 == 2:
                        chunks.append(chunk_raster_list([]))

                elif t < 7.8:
                    p = (t - 4.5) / 3.3
                    if not args.no_sound:
                        f1 = 55.0 + 38.0 * p
                        chunks.append(chunk_sid_frame(build_horror_sid(f1, f1 * 1.05946, noise_hz=int(420 + 1200 * p), vol=14, cutoff=int(350 + 1200 * p), ntsc=args.ntsc)))
                    jx = rng.randint(-2, 2) if p > 0.4 else 0
                    jy = rng.randint(-1, 1) if p > 0.4 else 0
                    big = p > 0.55
                    flags = 0x0C if big else 0x00
                    dx_off, dy_off = (-6, -4) if big else (0, 0)
                    ecol = 2 if f % 6 < 4 else 1
                    chunks.append(chunk_sprite_list([
                        ((EYE_LX + jx + dx_off) & 0xFF, EYE_Y + jy + dy_off, EYE_SPR_PTR, ecol, flags),
                        ((EYE_RX + jx + dx_off) & 0xFF, EYE_Y + jy + dy_off, EYE_SPR_PTR, ecol, flags),
                    ]))
                    splits = []
                    if f % max(2, int(9 - 7 * p)) == 0:
                        for _ in range(3):
                            gy = rng.randint(56, 225)
                            splits.extend([(gy, 0x16, 0x08 + rng.randint(2, 7)), (gy, 0x20, 2 if rng.random() < 0.7 else 1)])
                        splits.sort(key=lambda e: e[0])
                        splits.extend([(238, 0x16, 0x08), (238, 0x20, 0)])
                    chunks.append(chunk_raster_list(splits))
                    # Subliminal screaming-skull flashes right before the climax
                    if any(abs(t - ft) < (1.5 / hz) for ft in (4.85, 5.92, 6.88, 7.46)):
                        chunks.append(chunk_flip(2, BITMAP_D018, d016=HIRES_D016, d011=BITMAP_D011))
                    elif any(abs(t - (ft + 0.04)) < (0.8 / hz) for ft in (4.85, 5.92, 6.88, 7.46)):
                        chunks.append(chunk_flip(1, BITMAP_D018, d016=HIRES_D016, d011=BITMAP_D011))

                elif t < 11.2:
                    bank = 2 if (f % 4 < 3) else 1
                    chunks.append(chunk_flip(bank, BITMAP_D018, d016=0x08 + rng.randint(0, 7), d011=BITMAP_D011))
                    if not args.no_sound:
                        sf1 = 932.0 + 420.0 * math.sin(f * 0.9)
                        chunks.append(chunk_sid_frame(build_horror_sid(sf1, sf1 * 1.414, noise_hz=3800 + rng.randint(0, 2000), vol=15, cutoff=2047, ntsc=args.ntsc)))
                    splits = []
                    for gy in (64, 96, 128, 160, 192, 224):
                        col = 2 if (f + gy) % 3 == 0 else (1 if rng.random() < 0.35 else 0)
                        splits.extend([(gy, 0x20, col), (gy, 0x16, 0x08 + rng.randint(0, 7))])
                    splits.extend([(240, 0x16, 0x08), (240, 0x20, 0)])
                    chunks.append(chunk_raster_list(splits))
                    chunks.append(chunk_sprite_list([
                        ((EYE_LX - 6 + rng.randint(-5, 5)) & 0xFF, EYE_Y - 4 + rng.randint(-4, 4), EYE_SPR_PTR, 1 if f % 2 else 2, 0x0C),
                        ((EYE_RX - 6 + rng.randint(-5, 5)) & 0xFF, EYE_Y - 4 + rng.randint(-4, 4), EYE_SPR_PTR, 1 if f % 2 else 2, 0x0C),
                    ]))

                else:
                    if f == int(11.2 * hz):
                        chunks.append(chunk_raster_list([]))
                        chunks.append(chunk_mem_write(0xD020, b"\x00"))
                        chunks.append(chunk_flip(1, BITMAP_D018, d016=HIRES_D016, d011=BITMAP_D011))
                        if not args.no_sound:
                            chunks.append(chunk_sid_frame(build_horror_sid(41.2, 41.2 * 1.059, noise_hz=0, vol=6, cutoff=120, ntsc=args.ntsc)))
                    if t < 14.8:
                        if 13.0 <= t < 13.16:
                            chunks.append(chunk_sprite_list([]))
                        else:
                            chunks.append(chunk_sprite_list([
                                (EYE_LX & 0xFF, EYE_Y, EYE_SPR_PTR, 2, 0),
                                (EYE_RX & 0xFF, EYE_Y, EYE_SPR_PTR, 2, 0),
                            ]))
                    else:
                        chunks.append(chunk_sprite_list([]))
                        if not args.no_sound:
                            chunks.append(chunk_sid_frame(bytes(25)))

                if chunks:
                    c64.send_chunks(chunks)
                if not args.dry_run:
                    rem = (t0 + (f + 1) * dt) - time.monotonic()
                    if rem > 0:
                        time.sleep(rem)
        except KeyboardInterrupt:
            print("\n[horror] Stopped.")

        c64.mute_sid()
        c64.clear_raster()
        c64.send_chunks([chunk_mem_write(0xD020, b"\x00")])
        print(f"[horror] Finished ({total_frames} frames).")


if __name__ == "__main__":
    main()
