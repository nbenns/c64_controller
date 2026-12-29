#!/usr/bin/env python3
"""Standalone combined demoscene demo controller for the C64 Ultimate II+ Remote Demo Engine.

Streams all effects simultaneously over UDP (<= 250 bytes/datagram):
  - Multi-voice SID chiptune (Voice 1 PWM lead, Voice 2 filtered sawtooth bass, Voice 3 drums)
  - Animated sine-wave copper bars (RASTER_LIST with same-line $D020/$D021 coalescing)
  - 16 multiplexed sine-wave sprites (2x hardware limit via SPRITE_LIST + irq_raster)
  - Smooth pixel-scrolled banner text on row 18 (MEM_WRITE + 38-col $D016 fine scroll)

Run on NTSC hardware:
  python3 host/demo.py --host 10.0.0.34 --ntsc

Run self-tests (no hardware needed):
  python3 host/demo.py --test
"""

# ruff: noqa: E402

import argparse
import math
import os
import socket
import struct
import sys
import time

# Allow running both as `python3 host/demo.py` and `python3 -m host.demo`
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from host.streamer import (
    SID_CLOCK_NTSC,
    SID_CLOCK_PAL,
    SPRITE_ORB_PTR,
    SPRITE_SHAPE_ADDR,
    SPR_FLAG_X_MSB,
    build_orb_sprite,
    build_packet,
    chunk_flip,
    chunk_mem_write,
    chunk_ping,
    chunk_raster_list,
    chunk_sid_frame,
    chunk_sprite_list,
    poll_hello,
    to_c64_screen_codes,
)

# Double-buffered screens in VIC Bank 0 ($0000-$3FFF), both using ROM charset ($1000-$1FFF):
#   - Status/idle screen: $0400 ($D018 = $14) — untouched so engine stats reappear on exit
#   - Demo Buffer A:      $3000 ($D018 = $C4)
#   - Demo Buffer B:      $3400 ($D018 = $D4)
# Program code ends around $118E, so $3000-$37FF is completely free.
IDLE_D018 = 0x14
BUF_A_SCREEN, BUF_A_D018 = 0x3000, 0xC4
BUF_B_SCREEN, BUF_B_D018 = 0x3400, 0xD4
BUFFERS = [(BUF_A_SCREEN, BUF_A_D018), (BUF_B_SCREEN, BUF_B_D018)]

SCROLLER_ROW = 18
SCROLLER_ROW_OFF = SCROLLER_ROW * 40
COLOR_ROW18_ADDR = 0xD800 + SCROLLER_ROW_OFF  # $DAD0
COLOR_RAM_BASE = 0xD800
SCROLLER_START_LINE = 193             # just above row 18 (starts line 195)
SCROLLER_END_LINE = 203               # just below row 18 (ends line 202)
MAX_UCI_PACKET_BYTES = 250
DEMO_BANNER = "C64 ULTIMATE II+ REMOTE DEMO"
BANNER_ROW_OFF = 2 * 40 + (40 - len(DEMO_BANNER)) // 2

SPRITE_COUNT = 16
SPRITE_COLORS = [1, 3, 14, 7, 10, 13, 4, 15]

# Color palettes (C64 VIC-II indices 0-15)
COPPER_GRADIENT = [6, 14, 3, 1, 3, 14, 6]
SCROLLER_COLOR_WASH = bytes(
    [6, 6, 14, 14, 3, 3, 13, 1, 1, 1, 1, 1, 1, 1, 1, 1,
     1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1,
     13, 3, 3, 14, 14, 6, 6, 6]
)

# MIDI-like note frequencies (Hz)
NOTE_FREQS = {
    "R": 0.0,
    "A2": 110.00, "C3": 130.81, "D3": 146.83, "E3": 164.81, "F3": 174.61, "G3": 196.00,
    "A3": 220.00, "B3": 246.94, "C4": 261.63, "D4": 293.66, "E4": 329.63, "F4": 349.23,
    "G4": 392.00, "A4": 440.00, "B4": 493.88, "C5": 523.25, "D5": 587.33, "E5": 659.25,
    "F5": 698.46, "G5": 783.99, "A5": 880.00,
}

# 64-step chiptune pattern in A minor (Am - F - C - G)
LEAD_PATTERN = [
    "A4", "R",  "C5", "E5", "A5", "E5", "C5", "E5",
    "A4", "C5", "E5", "G5", "E5", "C5", "E5", "R",
    "F4", "R",  "A4", "C5", "F5", "C5", "A4", "C5",
    "F4", "A4", "C5", "E5", "C5", "A4", "C5", "R",
    "C4", "R",  "E4", "G4", "C5", "G4", "E4", "G4",
    "C4", "E4", "G4", "B4", "G4", "E4", "G4", "R",
    "G4", "R",  "B4", "D5", "G5", "D5", "B4", "D5",
    "G4", "B4", "D5", "F5", "D5", "B4", "D5", "R",
]

BASS_PATTERN = [
    "A2", "A3", "A2", "A3", "A2", "A3", "A2", "G3",
    "A2", "A3", "A2", "A3", "A2", "E3", "G3", "A3",
    "F3", "F3", "F3", "C3", "F3", "F3", "E3", "C3",
    "F3", "F3", "F3", "C3", "F3", "G3", "F3", "E3",
    "C3", "C3", "C3", "G3", "C3", "C3", "E3", "G3",
    "C3", "C3", "C3", "G3", "C3", "G3", "E3", "C3",
    "G3", "G3", "G3", "D3", "G3", "G3", "D3", "G3",
    "G3", "G3", "F3", "E3", "D3", "E3", "G3", "R",
]

# 16-step drum pattern: K=kick, S=snare, H=hihat, .=rest
DRUM_PATTERN = "K.H.S.H.K.K.S.H."

DEFAULT_MESSAGE = (
    "        *** C64 ULTIMATE II+ REMOTE DEMO ENGINE ***   "
    "LIVE 60 FPS ETHERNET UDP STREAM FROM HOST PYTHON   "
    "LOCK-STEP SID RING BUFFER + DOUBLE-BUFFERED RASTER SPLITS + "
    "ATOMIC VBLANK FLIP   "
    "GREETINGS TO ALL SCENERS AND 6502 HACKERS!        "
)


def freq_to_sid(freq_hz: float, clock_hz: float) -> int:
    return int((freq_hz * 16777216.0) / clock_hz) & 0xFFFF


def build_music_frame(frame: int, ntsc: bool = False, ticks_per_step: int = 7) -> bytes:
    """Synthesize one 25-byte SID register frame (3 voices + LP filter)."""
    clock_hz = SID_CLOCK_NTSC if ntsc else SID_CLOCK_PAL
    step = (frame // ticks_per_step) % len(LEAD_PATTERN)
    sub = frame % ticks_per_step
    regs = bytearray(25)

    # Voice 1: Pulse-width modulated lead
    lead_note = LEAD_PATTERN[step]
    if lead_note != "R":
        f1 = freq_to_sid(NOTE_FREQS[lead_note], clock_hz)
        regs[0] = f1 & 0xFF
        regs[1] = (f1 >> 8) & 0xFF
        pw = int(0x0800 + 0x0500 * math.sin(frame * 0.09))
        regs[2] = pw & 0xFF
        regs[3] = (pw >> 8) & 0xFF
        regs[4] = 0x41 if sub < ticks_per_step - 2 else 0x40  # pulse + gate
        regs[5] = 0x08  # A=0, D=8
        regs[6] = 0xA6  # S=10, R=6

    # Voice 2: Filtered sawtooth bass
    bass_note = BASS_PATTERN[step]
    if bass_note != "R":
        f2 = freq_to_sid(NOTE_FREQS[bass_note], clock_hz)
        regs[7] = f2 & 0xFF
        regs[8] = (f2 >> 8) & 0xFF
        regs[11] = 0x21 if sub < ticks_per_step - 1 else 0x20  # sawtooth + gate
        regs[12] = 0x06  # A=0, D=6
        regs[13] = 0xC4  # S=12, R=4

    # Voice 3: Simple drums (kick / snare / hihat)
    drum = DRUM_PATTERN[step % len(DRUM_PATTERN)]
    if drum == "K":
        # Pitch-dropping triangle kick
        kick_hz = 160.0 * max(0.3, 1.0 - sub * 0.22)
        f3 = freq_to_sid(kick_hz, clock_hz)
        regs[14] = f3 & 0xFF
        regs[15] = (f3 >> 8) & 0xFF
        regs[18] = 0x11 if sub < 3 else 0x10  # triangle
        regs[19] = 0x04  # A=0, D=4
        regs[20] = 0x02  # S=0, R=2
    elif drum == "S":
        f3 = freq_to_sid(1800.0, clock_hz)
        regs[14] = f3 & 0xFF
        regs[15] = (f3 >> 8) & 0xFF
        regs[18] = 0x81 if sub < 3 else 0x80  # noise
        regs[19] = 0x05  # A=0, D=5
        regs[20] = 0x03  # S=0, R=3
    elif drum == "H":
        f3 = freq_to_sid(7500.0, clock_hz)
        regs[14] = f3 & 0xFF
        regs[15] = (f3 >> 8) & 0xFF
        regs[18] = 0x81 if sub < 1 else 0x80  # short noise tick
        regs[19] = 0x01  # A=0, D=1
        regs[20] = 0x01  # S=0, R=1

    # Low-pass filter sweep on Voice 2 (bass) + max master volume
    cutoff = int(700 + 500 * math.sin(frame * 0.04)) & 0x7FF
    regs[21] = cutoff & 0x07        # $D415 FC_LO
    regs[22] = (cutoff >> 3) & 0xFF # $D416 FC_HI
    regs[23] = 0x62                 # $D417 resonance=6, route Voice 2
    regs[24] = 0x1F                 # $D418 low-pass + volume 15

    return bytes(regs)


def build_raster_splits(frame: int, fine_x: int) -> list[tuple[int, int, int]]:
    """Build sorted raster splits: waving copper bar (96..170) + row-18 scroller (193..203)."""
    entries: list[tuple[int, int, int]] = []

    # Waving copper bar strictly between row 4 status (ends line 90) and scroller (line 193)
    base_line = int(122 + 26 * math.sin(frame * 0.07))
    for i, col in enumerate(COPPER_GRADIENT):
        line = base_line + i * 3
        entries.append((line, 0x20, col))
        entries.append((line, 0x21, col))
    restore_bar = base_line + len(COPPER_GRADIENT) * 3
    entries.append((restore_bar, 0x20, 0x00))
    entries.append((restore_bar, 0x21, 0x00))

    # Row 18 scroller: 38-column mode (bit 3 = 0) + fine X scroll (0..7) + blue backdrop
    entries.append((SCROLLER_START_LINE, 0x16, fine_x & 0x07))
    entries.append((SCROLLER_START_LINE, 0x20, 0x00))
    entries.append((SCROLLER_START_LINE, 0x21, 0x06))

    # Below row 18: restore 40-column mode ($D016 = 0x08) and black border/bg0
    entries.append((SCROLLER_END_LINE, 0x16, 0x08))
    entries.append((SCROLLER_END_LINE, 0x20, 0x00))
    entries.append((SCROLLER_END_LINE, 0x21, 0x00))

    return entries


def build_sprites(frame: int) -> list[tuple[int, int, int, int, int]]:
    """Build 16 Y-sorted multiplexed sprites (2x hardware limit).

    - Band 0 (0..7): loaded free in vblank, upper wave at y=76..88 (below row-2 banner).
    - Band 1 (8..15): multiplexed round-robin by irq_raster, staggered y=118..167
      with >=5 scanline spacing (badline + coalesced copper split safe) and ending
      above the row-18 scroller (line 193).
    """
    sprites: list[tuple[int, int, int, int, int]] = []

    # Band 0: 8 sprites spanning full screen width (X MSB used on rightmost)
    band0_y_base = 82 + int(5 * math.sin(frame * 0.08))
    band0 = []
    for i in range(8):
        x = int(52 + i * 32 + 12 * math.sin(frame * 0.06 + i * 0.5))
        y = band0_y_base + int(3 * math.cos(frame * 0.10 + i * 0.8))
        color = SPRITE_COLORS[(i + (frame // 8)) % len(SPRITE_COLORS)]
        flags = SPR_FLAG_X_MSB if x >= 256 else 0
        band0.append((x & 0xFF, y, SPRITE_ORB_PTR, color, flags))
    band0.sort(key=lambda s: s[1])
    sprites.extend(band0)

    # Band 1: 8 multiplexed sine-helix sprites reusing HW slots 0..7
    for i in range(8):
        idx = 8 + i
        x = int(172 + 118 * math.sin(frame * 0.055 + i * 0.55))
        y = 118 + i * 7  # 118, 125, 132, 139, 146, 153, 160, 167 (ends at 188 < 193)
        color = SPRITE_COLORS[(idx + (frame // 6)) % len(SPRITE_COLORS)]
        flags = SPR_FLAG_X_MSB if x >= 256 else 0
        sprites.append((x & 0xFF, y, SPRITE_ORB_PTR, color, flags))

    return sprites


def build_screen_init_packets(start_seq: int = 0) -> list[bytes]:
    """Build packets to clear both $3000/$3400 screens, draw the banner, paint color RAM, and upload sprite shape."""
    pkts: list[bytes] = []
    seq = start_seq
    blank_200 = bytes([0x20] * 200)

    # Clear both 1000-byte screens in 200-byte MEM_WRITE chunks (<= 209B/packet)
    for base, _d018 in BUFFERS:
        for offset in range(0, 1000, 200):
            pkts.append(build_packet(seq, [chunk_mem_write(base + offset, blank_200)]))
            seq = (seq + 1) & 0xFF

    # Draw static title banner on both buffers + white color for banner + rainbow for row 18
    banner_codes = to_c64_screen_codes(DEMO_BANNER)
    for base, _d018 in BUFFERS:
        pkts.append(build_packet(seq, [chunk_mem_write(base + BANNER_ROW_OFF, banner_codes)]))
        seq = (seq + 1) & 0xFF

    # Paint color RAM for banner (white) and row 18 (rainbow wash)
    pkts.append(build_packet(seq, [
        chunk_mem_write(COLOR_RAM_BASE + BANNER_ROW_OFF, bytes([1] * len(banner_codes))),
        chunk_mem_write(COLOR_ROW18_ADDR, SCROLLER_COLOR_WASH),
    ]))
    seq = (seq + 1) & 0xFF

    # Upload 64-byte orb sprite shape at $3800 (Bank 0 ptr $E0)
    pkts.append(build_packet(seq, [chunk_mem_write(SPRITE_SHAPE_ADDR, build_orb_sprite())]))
    return pkts


def build_demo_frame(
    frame: int,
    seq: int,
    scroll_codes: bytes,
    ntsc: bool = False,
    speed_px: int = 2,
    init_first_buf: bool = False,
) -> bytes:
    """Build one complete double-buffered demo datagram guaranteed <= MAX_UCI_PACKET_BYTES.

    Uses pre-staged ping-pong flipping between $3000 ($C4) and $3400 ($D4):
      - Between coarse shifts, the NEXT window is written into the hidden back buffer.
      - On the wrap frame (fine_x resets 0->7), only FLIP + RASTER_LIST run atomically
        inside irq_vblank, so $D018 and $D016 switch on the exact same vblank!
    """
    doubled = scroll_codes + scroll_codes[:40]
    total_px = frame * speed_px
    char_pos = (total_px // 8) % len(scroll_codes)
    fine_x = 7 - (total_px % 8)
    buf_idx = (total_px // 8) & 1
    front_base, front_d018 = BUFFERS[buf_idx]
    back_base, _back_d018 = BUFFERS[buf_idx ^ 1]

    chunks = [chunk_sid_frame(build_music_frame(frame, ntsc=ntsc))]

    if init_first_buf:
        window = doubled[char_pos : char_pos + 40]
        chunks.append(chunk_mem_write(front_base + SCROLLER_ROW_OFF, window))
        chunks.append(chunk_flip(0, front_d018, d016=0x08, d011=0x1B))
    elif (total_px % 8) < speed_px:
        # Wrap frame: back buffer was already pre-staged on an earlier frame — flip atomically!
        chunks.append(chunk_flip(0, front_d018, d016=0x08, d011=0x1B))
    elif (total_px % 8) == speed_px:
        # Pre-stage the NEXT character window into the hidden back buffer (zero tearing!)
        next_pos = (char_pos + 1) % len(scroll_codes)
        next_window = doubled[next_pos : next_pos + 40]
        chunks.append(chunk_mem_write(back_base + SCROLLER_ROW_OFF, next_window))

    chunks.append(chunk_raster_list(build_raster_splits(frame, fine_x)))
    chunks.append(chunk_sprite_list(build_sprites(frame)))
    return build_packet(seq, chunks)


def build_cleanup_packet(seq: int) -> bytes:
    """Mute SID, clear RASTER_LIST & sprites, restore idle status screen ($0400, $D018=$14), $D016=0x08, green border."""
    return build_packet(seq, [
        chunk_sid_frame(bytes(25)),
        chunk_flip(0, IDLE_D018, d016=0x08, d011=0x1B),
        chunk_raster_list([]),
        chunk_sprite_list([]),
        chunk_ping(0x05),
    ])


def run_self_tests() -> None:
    print("[demo-test] Verifying combined demo packets...")
    scroll_codes = to_c64_screen_codes(DEFAULT_MESSAGE)
    assert len(scroll_codes) >= 40

    # Verify screen init packets fit cleanly under UCI limit
    init_pkts = build_screen_init_packets(0)
    for p in init_pkts:
        assert len(p) <= MAX_UCI_PACKET_BYTES, f"init packet too large: {len(p)}"

    max_len = 0
    for ntsc in (False, True):
        for frame in range(160):
            pkt = build_demo_frame(frame, frame & 0xFF, scroll_codes, ntsc=ntsc, init_first_buf=(frame == 0))
            max_len = max(max_len, len(pkt))
            assert len(pkt) <= MAX_UCI_PACKET_BYTES, f"frame {frame} exceeded {MAX_UCI_PACKET_BYTES}B: {len(pkt)}"
            assert pkt[0] == 0xC6 and pkt[1] == 0x01

            # Verify RASTER_LIST lines are strictly non-decreasing and < 250 (vblank line)
            fine_x = 7 - ((frame * 2) % 8)
            splits = build_raster_splits(frame, fine_x)
            assert len(splits) <= 80
            prev = 0
            for line, reg_lo, val in splits:
                assert 90 < line < 250, f"split line {line} out of safe range (91..249)"
                assert line >= prev, f"split lines out of order: {prev} -> {line}"
                assert 0 <= reg_lo <= 0x2E, f"reg_lo ${reg_lo:02X} outside VIC-II"
                assert 0 <= val <= 0xFF
                prev = line

            # Verify multiplexed sprites are Y-sorted, reuse slots cleanly, and leave mux headroom
            sprites = build_sprites(frame)
            assert len(sprites) == SPRITE_COUNT
            for i in range(1, len(sprites)):
                assert sprites[i][1] >= sprites[i - 1][1], f"sprites out of Y order at {i}"
            for i in range(8, len(sprites)):
                assert sprites[i][1] >= sprites[i - 8][1] + 24, f"sprite {i} overlaps slot {i - 8}"
                assert sprites[i][1] + 21 <= SCROLLER_START_LINE, f"sprite {i} hits scroller"
                if i >= 9:
                    assert sprites[i][1] - sprites[i - 1][1] >= 5, f"sprite {i} too close to {i - 1}"

    # Verify every step in the 64-step chiptune pattern resolves cleanly
    for step in range(len(LEAD_PATTERN)):
        for ntsc in (False, True):
            m = build_music_frame(step * 7, ntsc=ntsc)
            assert len(m) == 25

    # Verify PAL vs NTSC music frames differ in pitch for active note
    f_pal = build_music_frame(0, ntsc=False)
    f_ntsc = build_music_frame(0, ntsc=True)
    assert len(f_pal) == 25 and len(f_ntsc) == 25
    assert struct.unpack("<H", f_ntsc[0:2])[0] < struct.unpack("<H", f_pal[0:2])[0]

    # Verify cleanup packet fits cleanly under UCI limit
    cleanup = build_cleanup_packet(0)
    assert len(cleanup) <= MAX_UCI_PACKET_BYTES, f"cleanup packet too large: {len(cleanup)}"

    print(f"[demo-test] Max datagram size: {max_len}B (limit {MAX_UCI_PACKET_BYTES}B), cleanup: {len(cleanup)}B")
    print("[demo-test] All combined demo self-tests PASSED!")


def main() -> None:
    parser = argparse.ArgumentParser(description="Combined C64 Ultimate II+ Remote Demo")
    parser.add_argument("--host", default="192.168.1.64", help="C64 Ultimate II+ IP address")
    parser.add_argument("--port", type=int, default=6400, help="Target UDP port on C64")
    parser.add_argument("--source-port", type=int, default=6400,
                        help="Local UDP source port (Ultimate II+ UCI filters by source port)")
    parser.add_argument("--ntsc", action="store_true",
                        help="Use NTSC timing (60 fps, 1,022,727 Hz SID clock); default is PAL (50 fps)")
    parser.add_argument("--duration", type=float, default=30.0,
                        help="Demo duration in seconds (0 = run until Ctrl+C)")
    parser.add_argument("--message", default=DEFAULT_MESSAGE, help="Scroller text")
    parser.add_argument("--dry-run", action="store_true", help="Print frame stats instead of sending")
    parser.add_argument("--test", action="store_true", help="Run automated demo packet self-tests")
    args = parser.parse_args()

    if args.test:
        run_self_tests()
        return

    frame_hz = 60 if args.ntsc else 50
    frame_dt = 1.0 / frame_hz
    region = "NTSC" if args.ntsc else "PAL"
    scroll_text = args.message
    if len(scroll_text) < 40:
        scroll_text = scroll_text.ljust(40)
    scroll_codes = to_c64_screen_codes(scroll_text)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("0.0.0.0", args.source_port))
    except OSError as exc:
        print(f"[demo] WARNING: could not bind local source port {args.source_port}: {exc}", file=sys.stderr)
    sock.setblocking(False)

    expected_host = args.host if all(c.isdigit() or c == "." for c in args.host) else None
    target = (args.host, args.port)
    print(f"[demo] Starting combined demo -> {target[0]}:{target[1]} ({frame_hz} fps {region}, "
          f"duration={'forever' if args.duration <= 0 else f'{args.duration:.0f}s'})")

    seq = 0
    # Prepare both $3000/$3400 double-buffer screens while idle $0400 status screen is shown
    init_pkts = build_screen_init_packets(seq)
    for init_pkt in init_pkts:
        if not args.dry_run:
            sock.sendto(init_pkt, target)
            time.sleep(0.015)
        seq = (seq + 1) & 0xFF

    frame = 0
    max_frames = None if args.duration <= 0 else int(args.duration * frame_hz)
    start_time = time.monotonic()
    next_tick = start_time

    try:
        while max_frames is None or frame < max_frames:
            peer = poll_hello(sock, expected_host)
            if peer is not None and peer[1] != target[1]:
                target = (target[0], peer[1])
                print(f"[demo] C64U-HELLO: switched destination port to {target[1]}", file=sys.stderr)

            pkt = build_demo_frame(
                frame,
                seq,
                scroll_codes,
                ntsc=args.ntsc,
                init_first_buf=(frame == 0),
            )
            if args.dry_run:
                if frame < 10:
                    print(f"[dry-run] frame={frame:03d} len={len(pkt):3d} chunks={pkt[3]}")
            else:
                sock.sendto(pkt, target)

            seq = (seq + 1) & 0xFF
            frame += 1

            next_tick += frame_dt
            remaining = next_tick - time.monotonic()
            if remaining > 0:
                time.sleep(remaining)
            elif remaining < -0.1:
                next_tick = time.monotonic()
    except KeyboardInterrupt:
        print("\n[demo] Stopped by user.")
    finally:
        if not args.dry_run:
            # Send cleanup packet twice in case one UDP packet is dropped
            cleanup = build_cleanup_packet(seq)
            sock.sendto(cleanup, target)
            time.sleep(0.03)
            sock.sendto(cleanup, target)
        sock.close()
        print("[demo] Cleanly muted SID, cleared scroller & copper bars.")


if __name__ == "__main__":
    main()
