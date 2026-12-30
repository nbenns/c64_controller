#!/usr/bin/env python3
"""Possessed C64 BASIC V2 psychological horror sequence for C64 + Ultimate II+.

Displays an innocent-looking fake `COMMODORE 64 BASIC V2` boot screen at $3000 while
silently preloading two full 320x200 hires frames into Bank 1 ($4000/$6000) and
Bank 2 ($8000/$A000):

  Act 1: Types `LOAD "HELLO",8,1` by itself, erases it, darkens screen -> `ARE YOU ALONE?`
  Act 2: Blood-red warnings + whispered SID DIGI_PCM voice ("Look... behind you.")
  Act 3: Pale face with skeletal handprints pressed against the CRT glass -> violent
         Bank 1 <-> Bank 2 `BEHIND YOU` strobe, $D016 tears, and tritone/noise shriek
  Act 4: Sudden silence back to black -> `READY.` / `GOODNIGHT.` + final whisper

Usage:
    python3 -m host.python.haunted_basic --host 10.0.0.34 --ntsc
    python3 -m host.python.haunted_basic --host 10.0.0.34 --ntsc --hold
    python3 -m host.python.haunted_basic --test
"""

import argparse
import contextlib
import math
import os
import random
import subprocess
import sys
import tempfile
import time

# Allow direct script execution (`python3 host/python/haunted_basic.py`).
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
    chunk_digi_pcm,
    chunk_flip,
    chunk_mem_rle,
    chunk_mem_write,
    chunk_raster_list,
    chunk_sid_frame,
    pack_u8_to_digi4,
)
from host.python.streamer import to_c64_screen_codes

FONT_BEHIND = {
    "B": ["110", "101", "110", "101", "110"], "E": ["111", "100", "110", "100", "111"],
    "H": ["101", "101", "111", "101", "101"], "I": ["111", "010", "010", "010", "111"],
    "N": ["101", "111", "111", "111", "101"], "D": ["110", "101", "101", "101", "110"],
    "Y": ["101", "101", "010", "010", "010"], "O": ["010", "101", "101", "101", "010"],
    "U": ["101", "101", "101", "101", "111"], " ": ["000", "000", "000", "000", "000"],
}


def synth_whisper(text: str, rate_hz: int = 5500, pitch: int = 16, speed: int = 92) -> bytes:
    """Synthesize a creepy slow whisper via espeak-ng (+whisper fallback) and pack to 4-bit digi."""
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
        wav_path = tf.name
    try:
        r = subprocess.run(
            ["espeak-ng", "-v", "en-us+whisper", "-s", str(speed), "-p", str(pitch), "-a", "200", "-w", wav_path, text],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if r.returncode != 0 or os.path.getsize(wav_path) < 100:
            subprocess.run(
                ["espeak-ng", "-v", "en-us", "-s", str(speed), "-p", str(pitch), "-a", "200", "-w", wav_path, text],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        res = subprocess.run(
            [
                "ffmpeg", "-loglevel", "error", "-y", "-i", wav_path,
                "-af", "highpass=f=180,lowpass=f=2400,acompressor=threshold=0.06:ratio=9:attack=2:release=45:makeup=4.0,dynaudnorm=f=70:g=5,alimiter=limit=0.96",
                "-ac", "1", "-ar", str(rate_hz), "-f", "u8", "-",
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        pcm = res.stdout
        mean = sum(pcm) / max(1, len(pcm))
        centered = bytes(max(0, min(255, int(round((b - mean) * 1.9 + 128)))) for b in pcm)
        return pack_u8_to_digi4(centered, gain=1.0)
    finally:
        with contextlib.suppress(OSError):
            os.remove(wav_path)


def stream_digi(c64: C64Session, packed: bytes, rate_hz: int = 5500) -> None:
    """Stream 4-bit packed PCM to DIGI_PCM (starting NMI BEFORE writing $DD04/$DD05!)."""
    if not packed or c64.dry_run:
        return
    pos = 0
    prime = packed[: min(180, len(packed))]
    c64.send_chunks([chunk_digi_pcm(prime)])
    pos += len(prime)
    c64.set_digi_rate(rate_hz)
    time.sleep(0.012)
    if pos < len(packed):
        p2 = packed[pos : pos + 180]
        c64.send_chunks([chunk_digi_pcm(p2)])
        pos += len(p2)
        time.sleep(0.012)
    t0 = time.monotonic()
    sent = 0
    while pos < len(packed):
        seg = packed[pos : pos + 160]
        c64.send_chunks([chunk_digi_pcm(seg)])
        pos += len(seg)
        sent += len(seg)
        rem = (t0 + (sent * 2) / rate_hz) - time.monotonic()
        if rem > 0:
            time.sleep(rem)
    time.sleep(0.45)
    c64.stop_digi()


def build_glass_entity(scream: bool = False) -> C64BitmapFrame:
    """Render pale uncanny face + skeletal handprints pressed against the CRT glass."""
    rng = random.Random(1337 if not scream else 9999)
    w, h = 320, 200
    img = Image.new("1", (w, h), 0)
    draw = ImageDraw.Draw(img)

    def soft_oval(ox: int, oy: int, rx: int, ry: int, bright: float) -> None:
        for y in range(max(0, oy - ry), min(h, oy + ry + 1)):
            for x in range(max(0, ox - rx), min(w, ox + rx + 1)):
                d = ((x - ox) / rx) ** 2 + ((y - oy) / ry) ** 2
                if d <= 1.0 and ((1.0 - d) ** 0.55) * bright + rng.random() * 0.38 > 0.56:
                    draw.point((x, y), fill=1)

    cx, cy = 160, 92
    if not scream:
        soft_oval(cx, cy, 78, 86, 0.88)
        for sgn in (-1, 1):
            px = cx + sgn * 108
            soft_oval(px, 128, 22, 34, 0.72)
            for fx, fy in ((-14, -46), (-5, -58), (5, -60), (14, -50), (22 * -sgn, -22)):
                x0, y0 = px + sgn * (fx // 2), 112
                x1, y1 = px + sgn * fx, 112 + fy
                draw.line((x0, y0, x1, y1), fill=1, width=6)
                draw.ellipse((x1 - 4, y1 - 5, x1 + 4, y1 + 5), fill=1)
        draw.ellipse((cx - 50, cy - 28, cx - 16, cy + 4), fill=0)
        draw.ellipse((cx + 16, cy - 28, cx + 50, cy + 4), fill=0)
        draw.rectangle((cx - 34, cy - 13, cx - 32, cy - 11), fill=1)
        draw.rectangle((cx + 32, cy - 13, cx + 34, cy - 11), fill=1)
        draw.arc((cx - 54, cy + 16, cx + 54, cy + 66), 5, 175, fill=0, width=5)
        draw.arc((cx - 50, cy + 20, cx + 50, cy + 62), 12, 168, fill=0, width=4)
        draw.ellipse((cx - 9, cy - 2, cx + 9, cy + 14), fill=1)
        draw.ellipse((cx - 7, cy + 10, cx - 2, cy + 15), fill=0)
        draw.ellipse((cx + 2, cy + 10, cx + 7, cy + 15), fill=0)
    else:
        soft_oval(cx, cy, 118, 98, 1.05)
        for gy in range(0, h, 11):
            if rng.random() < 0.65:
                draw.rectangle((0, gy, w - 1, gy + rng.randint(1, 3)), fill=0)
        draw.polygon([(cx - 64, cy - 36), (cx - 14, cy - 28), (cx - 22, cy + 24), (cx - 58, cy + 16)], fill=0)
        draw.polygon([(cx + 14, cy - 28), (cx + 64, cy - 36), (cx + 58, cy + 16), (cx + 22, cy + 24)], fill=0)
        draw.ellipse((cx - 48, cy + 18, cx + 48, cy + 96), fill=0)
        for _ in range(18):
            x0, y0 = rng.randint(0, w - 1), rng.randint(0, h - 1)
            draw.line((x0, y0, x0 + rng.randint(-18, 18), y0 + rng.randint(25, 70)), fill=0, width=2)
        draw.rectangle((48, 4, 272, 24), fill=0)
        tx = 64
        for ch in "BEHIND YOU":
            for ry, row in enumerate(FONT_BEHIND[ch]):
                for rx, bit in enumerate(row):
                    if bit == "1":
                        draw.rectangle((tx + rx * 4, 6 + ry * 3, tx + rx * 4 + 3, 6 + ry * 3 + 2), fill=1)
            tx += 20

    pix = img.load()
    bitmap = bytearray(8000)
    screen = bytearray(1000)
    for r in range(25):
        for c in range(40):
            cell = r * 40 + c
            if scream:
                screen[cell] = 0x20 if (r < 3 or r > 20 or c < 8 or c > 31 or rng.random() < 0.35) else 0x10
            elif c < 9 or c > 30:
                screen[cell] = 0xB0
            elif 7 <= r <= 12 and 12 <= c <= 27:
                screen[cell] = 0x10
            else:
                screen[cell] = 0xC0
            for py in range(8):
                b = 0
                for px in range(8):
                    if pix[c * 8 + px, r * 8 + py]:
                        b |= 0x80 >> px
                bitmap[cell * 8 + py] = b
    return C64BitmapFrame(mode="hires", bitmap=bytes(bitmap), screen=bytes(screen), color_ram=None, bg_color=0)


def build_drone_sid(f1: float, f2: float, noise_hz: int = 0, vol: int = 14, cutoff: int = 300, ntsc: bool = True) -> bytes:
    regs = bytearray(25)
    clk = SID_CLOCK_NTSC if ntsc else SID_CLOCK_PAL
    for off, fq in ((0, f1), (7, f2)):
        sv = int(fq * 16_777_216.0 / clk) & 0xFFFF
        regs[off], regs[off + 1] = sv & 0xFF, sv >> 8
        regs[off + 4], regs[off + 5], regs[off + 6] = 0x21, 0x09, 0xF9
    if noise_hz > 0:
        sn = int(noise_hz * 16_777_216.0 / clk) & 0xFFFF
        regs[14], regs[15], regs[18], regs[19], regs[20] = sn & 0xFF, sn >> 8, 0x81, 0x04, 0xF6
    co = max(0, min(0x7FF, cutoff))
    regs[21], regs[22], regs[23], regs[24] = co & 7, co >> 3, 0x77, 0x10 | (vol & 0x0F)
    return bytes(regs)


def _keyclick(c64: C64Session, enabled: bool) -> None:
    if not enabled or c64.dry_run:
        return
    r = bytearray(25)
    r[14], r[15], r[18], r[19], r[20], r[24] = 0x80, 0x22, 0x81, 0x00, 0x01, 0x0A
    c64.send_chunks([chunk_sid_frame(bytes(r))])
    time.sleep(0.018)
    c64.mute_sid()


def _send_flip_reliable(c64: C64Session, vic_bank: int, d018: int, d016: int, d011: int, extra_chunks: list[bytes] | None = None) -> None:
    """Send an atomic FLIP (with optional register writes) 3x when live so mode switches never drop."""
    chunks = list(extra_chunks or [])
    chunks.append(chunk_flip(vic_bank, d018, d016=d016, d011=d011))
    repeats = 1 if c64.dry_run else 3
    for i in range(repeats):
        c64.send_chunks(chunks)
        if i + 1 < repeats:
            time.sleep(0.035)


def _write_line(c64: C64Session, row: int, text: str, color: int = 14, delay: float = 0.0, sound: bool = True) -> None:
    codes = to_c64_screen_codes(text)
    if delay <= 0 or c64.dry_run:
        c64.send_chunks([
            chunk_mem_write(0x3000 + row * 40, codes.ljust(40, b" ")),
            chunk_mem_write(0xD800 + row * 40, bytes([color]) * 40),
        ])
        return
    for i in range(len(text)):
        c64.send_chunks([
            chunk_mem_write(0x3000 + row * 40 + i, codes[i : i + 1]),
            chunk_mem_write(0xD800 + row * 40 + i, bytes([color])),
        ])
        _keyclick(c64, sound)
        time.sleep(delay)


def run_self_tests() -> None:
    print("[haunted-test] Verifying glass-entity & BEHIND YOU bitmaps + SID drone...")
    calm = build_glass_entity(scream=False)
    scream = build_glass_entity(scream=True)
    assert calm.mode == "hires" and len(calm.bitmap) == 8000 and len(calm.screen) == 1000
    assert scream.mode == "hires" and len(scream.bitmap) == 8000 and len(scream.screen) == 1000
    assert len(build_drone_sid(46.2, 65.4, noise_hz=160, ntsc=True)) == 25
    pkts_c, _ = build_bitmap_packets(calm, bank_idx=0, start_seq=0, clear_overlays=False)
    pkts_s, _ = build_bitmap_packets(scream, bank_idx=1, start_seq=0, clear_overlays=False)
    assert all(len(p) <= MAX_UCI_PACKET_BYTES for p in pkts_c + pkts_s)
    print(f"[haunted-test] Glass={len(pkts_c)} pkts, BehindYou={len(pkts_s)} pkts: PASSED!")


def main() -> None:
    parser = argparse.ArgumentParser(description="Possessed C64 BASIC V2 Horror Sequence")
    parser.add_argument("--host", default="10.0.0.34", help="Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port")
    parser.add_argument("--ntsc", action="store_true", help="Use NTSC 60 Hz timing (default: PAL 50 Hz)")
    parser.add_argument("--no-sound", action="store_true", help="Disable SID audio & whispers")
    parser.add_argument("--no-voice", action="store_true", help="Skip espeak-ng whispered DIGI_PCM voice")
    parser.add_argument("--hold", action="store_true", help="Leave GOODNIGHT. screen visible on exit")
    parser.add_argument("--dry-run", action="store_true", help="Build packets without transmitting UDP")
    parser.add_argument("--test", action="store_true", help="Run automated self-tests")
    args = parser.parse_args()

    if args.test:
        run_self_tests()
        return

    sound = not args.no_sound
    use_voice = sound and not args.no_voice and not args.dry_run
    w1 = synth_whisper("Look... behind you.") if use_voice else b""
    w2 = synth_whisper("I am right here... sleep well.") if use_voice else b""
    glass_bmp = build_glass_entity(scream=False)
    scream_bmp = build_glass_entity(scream=True)
    hz = 60 if args.ntsc else 50
    rng = random.Random(42)

    with C64Session(args.host, port=args.port, ntsc=args.ntsc, dry_run=args.dry_run, auto_restore=not args.hold) as c64:
        c64.clear_raster()
        c64.clear_sprites()
        c64.mute_sid()
        c64.send_chunks([
            chunk_mem_rle(0x3000, b" " * 1000),
            chunk_mem_rle(0xD800, b"\x0E" * 1000),
        ])
        if not args.dry_run:
            time.sleep(0.04)
        _send_flip_reliable(
            c64, 0, 0xC4, 0x08, 0x1B,
            extra_chunks=[chunk_mem_write(0xD021, b"\x06"), chunk_mem_write(0xD020, b"\x0E")],
        )
        if not args.dry_run:
            time.sleep(0.15)
        _write_line(c64, 1, "    **** COMMODORE 64 BASIC V2 ****", 14, sound=sound)
        _write_line(c64, 3, " 64K RAM SYSTEM  38911 BASIC BYTES FREE", 14, sound=sound)
        _write_line(c64, 5, "READY.", 14, sound=sound)

        # Silently preload both horror bitmap banks behind the comforting blue screen!
        # Drop the trailing FLIP packet from build_bitmap_packets() so neither image flashes early.
        for bmp, bidx in ((glass_bmp, 0), (scream_bmp, 1)):
            pkts, seq = build_bitmap_packets(bmp, bank_idx=bidx, start_seq=c64.seq, clear_overlays=False)
            for p in pkts[:-1]:
                c64._emit(p)
                if not args.dry_run:
                    time.sleep(max(0.020, len(p) * 0.00012))
            c64.seq = (seq - 1) & 0xFF

        # Act 1: Hold innocent BASIC V2 screen, then type by itself
        if not args.dry_run:
            time.sleep(4.0)
        _write_line(c64, 6, 'LOAD "HELLO",8,1', 14, delay=0.14, sound=sound)
        if not args.dry_run:
            time.sleep(2.0)
            for i in range(15, -1, -1):
                c64.send_chunks([chunk_mem_write(0x3000 + 6 * 40 + i, b" ")])
                time.sleep(0.06)
            time.sleep(1.0)

        # Act 2: Cut to pure BLACK screen with crisp white/red text (re-assert text FLIP!)
        _send_flip_reliable(
            c64, 0, 0xC4, 0x08, 0x1B,
            extra_chunks=[chunk_mem_write(0xD020, b"\x00"), chunk_mem_write(0xD021, b"\x00")],
        )
        c64.send_chunks([
            chunk_mem_rle(0x3000, b" " * 1000),
            chunk_mem_rle(0xD800, b"\x01" * 1000),
        ])
        if not args.dry_run:
            time.sleep(1.5)
        _write_line(c64, 8, "ARE YOU ALONE?", 1, delay=0.20, sound=sound)
        if not args.dry_run:
            time.sleep(2.8)
        _write_line(c64, 11, "I CAN HEAR YOU BREATHING.", 2, delay=0.13, sound=sound)
        if not args.dry_run:
            time.sleep(2.2)
        _write_line(c64, 14, "DON'T TURN AROUND.", 2, delay=0.14, sound=sound)
        if not args.dry_run:
            time.sleep(1.5)
        stream_digi(c64, w1, rate_hz=5500)
        if not args.dry_run:
            time.sleep(1.5)

        # Act 3: Reveal pale face & skeletal handprints pressed against the CRT glass
        _send_flip_reliable(
            c64, 1, BITMAP_D018, HIRES_D016, BITMAP_D011,
            extra_chunks=[chunk_mem_write(0xD020, b"\x00")],
        )
        if sound:
            c64.send_chunks([chunk_sid_frame(build_drone_sid(46.2, 65.4, noise_hz=160, vol=13, cutoff=280, ntsc=args.ntsc))])
        if not args.dry_run:
            time.sleep(3.0)

        scare_frames = int(4.0 * hz)
        for f in range(scare_frames):
            bank = 2 if (f % 3 < 2) else 1
            sf1 = 880.0 - 420.0 * (f / scare_frames) + 160.0 * math.sin(f * 1.1)
            splits = []
            for gy in (58, 92, 126, 162, 196, 228):
                col = 2 if (f + gy) % 2 == 0 else (1 if rng.random() < 0.3 else 0)
                splits.extend([(gy, 0x20, col), (gy, 0x16, 0x08 + rng.randint(0, 7))])
            splits.extend([(242, 0x16, 0x08), (242, 0x20, 0)])
            chunks = [
                chunk_flip(bank, BITMAP_D018, d016=0x08 + rng.randint(0, 7), d011=BITMAP_D011),
                chunk_raster_list(splits),
            ]
            if sound:
                chunks.append(chunk_sid_frame(build_drone_sid(sf1, sf1 * 1.414, noise_hz=4200, vol=15, cutoff=2047, ntsc=args.ntsc)))
            c64.send_chunks(chunks)
            if not args.dry_run:
                time.sleep(1.0 / hz)

        # Act 4: Sudden dead silence back to black text screen
        c64.mute_sid()
        c64.clear_raster()
        c64.send_chunks([
            chunk_mem_rle(0x3000, b" " * 1000),
            chunk_mem_rle(0xD800, b"\x02" * 1000),
        ])
        if not args.dry_run:
            time.sleep(0.05)
        _send_flip_reliable(
            c64, 0, 0xC4, 0x08, 0x1B,
            extra_chunks=[chunk_mem_write(0xD021, b"\x00"), chunk_mem_write(0xD020, b"\x00")],
        )
        if not args.dry_run:
            time.sleep(2.0)
        _write_line(c64, 11, "             READY.", 14, sound=sound)
        if not args.dry_run:
            time.sleep(2.2)
        _write_line(c64, 13, "           GOODNIGHT.", 2, delay=0.18, sound=sound)
        stream_digi(c64, w2, rate_hz=5500)
        if not args.dry_run:
            time.sleep(1.5)
        c64.mute_sid()
        c64.stop_digi()
        print("[haunted] Done. Sleep well.")


if __name__ == "__main__":
    main()
